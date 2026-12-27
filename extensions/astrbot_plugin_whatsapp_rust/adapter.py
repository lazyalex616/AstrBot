"""WhatsApp linked device adapter. The local Rust client owns all session material."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path

import qrcode

from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import At, File, Image, Plain, Record, Reply, Video
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
    register_platform_adapter,
)
from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

TYPE = "astrweave_whatsapp"
MEDIA = {"image": Image, "video": Video, "audio": Record, "sticker": Image}
BINARY = "astrweave-whatsapp"


class WhatsAppEvent(AstrMessageEvent):
    def __init__(self, obj, adapter):
        super().__init__(obj.message_str, obj, adapter.meta(), obj.session_id)
        self.platform = adapter

    async def send(self, message: MessageChain):
        await self.platform.deliver(self.message_obj.raw_message["chat"], message)
        await super().send(message)


@register_platform_adapter(
    TYPE,
    "WhatsApp · linked device",
    support_streaming_message=False,
    default_config_tmpl={"id": "aw_whatsapp", "type": TYPE, "enable": False},
    adapter_display_name="WhatsApp",
)
class WhatsAppAdapter(Platform):
    def __init__(self, config, settings, event_queue):
        super().__init__(config, event_queue)
        self.directory = (
            Path(get_astrbot_data_path())
            / "astrweave"
            / "whatsapp"
            / hashlib.sha256(config["id"].encode()).hexdigest()[:32]
        )
        self.connection = {"state": "connecting"}
        self.pending = {}
        self.process = None
        self.inboxes = {}
        self.workers = set()
        self.waiting = 0
        self.download_slots = asyncio.Semaphore(4)
        self.seen = OrderedDict()
        self.stopping = False
        self.write_lock = asyncio.Lock()

    def meta(self):
        return PlatformMetadata(
            TYPE, "WhatsApp", self.config["id"], support_streaming_message=False
        )

    def get_client(self):
        return self

    def pairing_state(self):
        """Render the latest ephemeral QR for authenticated owner views."""
        info = self.connection.copy()
        if info.get("qr"):
            buffer = io.BytesIO()
            qrcode.make(info["qr"]).save(buffer, format="PNG")
            info["qr"] = (
                "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
            )
        return info

    async def request(self, op, **fields):
        """Submit once. A lost response never authorizes a second send."""
        proc = self.process
        if not proc or proc.returncode is not None or not proc.stdin:
            raise ConnectionError("WhatsApp client is offline")
        uid = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[uid] = future
        try:
            async with self.write_lock:
                proc.stdin.write(
                    (json.dumps({"op": op, "id": uid, **fields}) + "\n").encode()
                )
                await proc.stdin.drain()
            return await asyncio.wait_for(future, timeout=180)
        finally:
            self.pending.pop(uid, None)

    async def deliver(self, chat, chain):
        """Send text and attachments in order with an optional native quotation."""
        reply = next((str(p.id) for p in chain.chain if isinstance(p, Reply)), None)
        parts = []
        text = ""
        mentions = []
        for p in chain.chain:
            if isinstance(p, Plain):
                text += p.text
            elif isinstance(p, At):
                jid = str(p.qq)
                if jid.endswith(("@s.whatsapp.net", "@lid")):
                    mentions.append(jid)
                text += "@" + (p.name or jid.split("@")[0]) + " "
            elif isinstance(p, (Image, Video, Record, File)):
                path = (
                    await p.get_file()
                    if isinstance(p, File)
                    else await p.convert_to_file_path()
                )
                local = Path(path).resolve(strict=True)
                if (
                    not local.is_file()
                    or local.is_relative_to(self.directory.resolve())
                    and local.parent != self.directory.resolve() / "media"
                ):
                    raise ValueError("Invalid attachment")
                kind = next(
                    (k for k, c in MEDIA.items() if isinstance(p, c)), "document"
                )
                if kind == "audio" and text.strip():
                    parts.append({"text": text, "mentions": mentions})
                    mentions = []
                    text = ""
                parts.append(
                    {
                        "kind": kind,
                        "path": str(local),
                        "text": text,
                        "mentions": mentions,
                    }
                )
                mentions = []
                text = ""
            elif not isinstance(p, Reply):
                raise ValueError("Unsupported WhatsApp message component")
        if text.strip():
            parts.append({"text": text, "mentions": mentions})
        if not parts:
            raise ValueError("Nothing to send")
        for part in parts:
            if not part["mentions"]:
                part.pop("mentions")
            if reply:
                part["reply_to"] = reply
                reply = None
            result = await self.request("send", chat=chat, **part)
            if not result.get("message_id"):
                raise RuntimeError("Missing delivery ID. Check chat before retrying.")

    async def send_by_session(self, session, message_chain):
        await self.deliver(session.session_id, message_chain)
        await super().send_by_session(session, message_chain)

    async def incoming(self, m):
        """Project live Rust events onto AstrBot's native message chain."""
        if m.get("from_me") or m.get("historical") or m.get("is_history"):
            return
        chat = m.get("chat")
        key = m.get("message_id")
        me = self.connection.get("me")
        if not (chat and key and me) or chat.endswith(("@newsletter", "@broadcast")):
            return
        identity = (me, chat, key, m.get("kind") in {"revoke", "recalled"})
        if identity in self.seen:
            return
        obj = AstrBotMessage()
        group = m.get("is_group", chat.endswith("@g.us"))
        obj.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        obj.self_id = me
        obj.session_id = chat
        obj.group_id = chat if group else None
        obj.message_id = key
        obj.sender = MessageMember(m.get("sender") or chat, m.get("name") or "")
        obj.timestamp = int(m.get("timestamp") or time.time())
        obj.raw_message = m
        obj.message_str = m.get("text") or ""
        obj.message = []
        if m.get("reply_to"):
            obj.message.append(
                Reply(
                    id=m["reply_to"],
                    sender_id=m.get("reply_sender") or "",
                    message_str=m.get("quote")
                    or m.get("reply_text")
                    or m.get("quoted_text")
                    or "",
                )
            )
        mentions = list(m.get("mentions") or [])
        if m.get("mentioned_me") and me not in mentions:
            mentions.append(me)
        obj.message.extend(At(qq=i) for i in mentions)
        if obj.message_str:
            obj.message.append(Plain(obj.message_str))
        kind = m.get("kind", "text")
        if kind in MEDIA or kind == "document":
            try:
                async with self.download_slots:
                    result = await self.request("download", chat=chat, message_id=key)
                path = Path(result["path"]).resolve(strict=True)
                if (
                    path.parent != self.directory.resolve() / "media"
                    or not path.is_file()
                ):
                    raise ValueError("Download escaped profile")
                if kind == "document":
                    obj.message.append(
                        File(
                            name=Path(m.get("filename") or path.name).name,
                            file=str(path),
                        )
                    )
                else:
                    obj.message.append(MEDIA[kind].fromFileSystem(str(path)))
            except (OSError, ValueError, RuntimeError, KeyError):
                obj.message.append(Plain(f"[{kind} unavailable]"))
        if not obj.message and kind not in {"revoke", "recalled"}:
            return
        event = WhatsAppEvent(obj, self)
        if self.config.get("astrweave_managed"):
            event.set_extra("astrweave_managed", True)
            # The built-in ProcessStage checks 'not event.call_llm' before replying.
            event.should_call_llm(True)
        if kind in {"revoke", "recalled"}:
            event.set_extra("astrweave_recall_id", m.get("reply_to") or key)
        if me in mentions:
            event.set_extra("astrweave_mentioned", True)
        self.commit_event(event)
        self.seen[identity] = True
        if len(self.seen) > 4096:
            self.seen.popitem(last=False)

    def enqueue(self, row):
        """Keep chat order without blocking text in other chats behind media."""
        chat = row.get("chat")
        if not chat:
            return
        if self.waiting >= 512:
            logger.error("WhatsApp event queue full. Review client history.")
            return
        self.waiting += 1
        if chat in self.inboxes:
            self.inboxes[chat].append(row)
            return
        self.inboxes[chat] = deque([row])
        task = asyncio.create_task(self.consume(chat))
        self.workers.add(task)
        task.add_done_callback(self.workers.discard)

    async def consume(self, chat):
        items = self.inboxes[chat]
        try:
            while items:
                try:
                    await self.incoming(items[0])
                except Exception as exc:
                    logger.warning(
                        "WhatsApp event unavailable (%s)", type(exc).__name__
                    )
                finally:
                    items.popleft()
                    self.waiting -= 1
        finally:
            self.waiting -= len(items)
            self.inboxes.pop(chat, None)

    async def run(self):
        binary = shutil.which(BINARY)
        if not binary:
            self.connection = {"state": "unavailable"}
            raise RuntimeError("Install astrweave-whatsapp or use the bundled image")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Keep secrets for other integrations out of the child environment.
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "SYSTEMROOT",
                "PATH",
                "HOME",
                "USERPROFILE",
                "TMPDIR",
                "TEMP",
                "TMP",
                "LANG",
                "HTTPS_PROXY",
                "HTTP_PROXY",
                "NO_PROXY",
                "SSL_CERT_FILE",
                "SSL_CERT_DIR",
            }
        }
        proc = await asyncio.create_subprocess_exec(
            binary,
            "--headless",
            "--data-dir",
            str(self.directory),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=4 * 1024 * 1024,
            env=env,
        )
        self.process = proc
        self.stopping = False
        try:
            async for line in proc.stdout:
                row = json.loads(line)
                if row.get("event") == "status":
                    self.connection = {
                        k: row[k] for k in ("state", "me", "qr") if row.get(k)
                    }
                elif row.get("event") == "message":
                    # Never block the pipe reader behind a download's own response.
                    self.enqueue(row)
                elif (f := self.pending.get(row.get("id"))) and not f.done():
                    if row.get("ok"):
                        f.set_result(row.get("data") or {})
                    else:
                        f.set_exception(RuntimeError("WhatsApp operation failed"))
            if not self.stopping:
                raise ConnectionError("WhatsApp client exited")
        finally:
            for task in self.workers:
                task.cancel()
            await asyncio.gather(*self.workers, return_exceptions=True)
            self.inboxes.clear()
            self.waiting = 0
            await self.terminate()

    async def terminate(self):
        self.stopping = True
        self.connection = {"state": "offline"}
        for f in list(self.pending.values()):
            if not f.done():
                f.set_exception(ConnectionError("WhatsApp client stopped"))
        proc, self.process = self.process, None
        if proc and proc.returncode is None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(b'{"id":"shutdown","op":"stop"}\n')
                await proc.stdin.drain()
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=6)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()

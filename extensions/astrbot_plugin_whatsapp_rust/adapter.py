"""WhatsApp linked device adapter. The local Rust client owns all session material."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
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
    Group,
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
INACTIVE = {"error", "offline", "logged_out", "unavailable"}
RECALL = {"revoke", "recalled"}
ACCOUNT_OPS = {"send", "download", "reaction", "read", "members", "typing", "groups"}
CLIENT_ENV = frozenset(
    "SYSTEMROOT PATH HOME USERPROFILE TMPDIR TEMP TMP LANG HTTPS_PROXY HTTP_PROXY "
    "NO_PROXY SSL_CERT_FILE SSL_CERT_DIR".split()
)


def _text_parts(text, mentions, me, lid):
    """Preserve inline positions and normalize the owner's two aliases."""
    labels = {jid.split("@")[0]: me if jid == lid else jid for jid in mentions}
    remaining = dict.fromkeys(labels.values())
    start = 0
    for match in re.finditer(r"@(\d+)", text):
        if jid := labels.get(match[1]):
            if match.start() > start:
                yield Plain(text[start : match.start()])
            yield At(qq=jid, name=match[1])
            remaining.pop(jid, None)
            start = match.end()
    for jid in remaining:
        yield At(qq=jid)
    if text[start:]:
        yield Plain(text[start:])


class WhatsAppEvent(AstrMessageEvent):
    def __init__(self, obj, adapter):
        super().__init__(obj.message_str, obj, adapter.meta(), obj.session_id)
        self.platform = adapter
        self.generation = adapter.generation
        self._media_lock = asyncio.Lock()
        self._media_loaded = False

    async def load_media(self) -> None:
        """Resolve an admitted managed event at most once."""
        async with self._media_lock:
            raw = self.message_obj.raw_message
            if self._media_loaded or raw.get("kind") not in (*MEDIA, "document"):
                return
            part = await self.platform.attachment(raw, self.generation)
            parts = self.message_obj.message
            if len(parts) == 1 and isinstance(parts[0], Plain) and not parts[0].text:
                parts.clear()
            parts.append(part)
            self._media_loaded = True

    async def react(self, emoji: str) -> None:
        if self.get_extra("astrweave_recall_id"):
            return
        self.platform._check_generation(self.generation)
        await self.platform.request(
            "reaction",
            chat=self.message_obj.raw_message["chat"],
            message_id=self.message_obj.message_id,
            text=emoji,
        )

    async def get_group(self, group_id=None, **kwargs):
        chat = group_id or self.get_group_id()
        if not chat:
            return None
        self.platform._check_generation(self.generation)
        result = await self.platform.request("members", chat=chat)
        self.platform._check_generation(self.generation)
        members = result["members"]
        return Group(
            group_id=chat,
            group_name=result.get("name"),
            member_count=len(members),
            members=[MessageMember(m["jid"], m.get("name")) for m in members],
            group_admins=[m["jid"] for m in members if m.get("admin")],
        )

    async def send(self, message: MessageChain):
        if self.get_extra("astrweave_recall_id"):
            return
        await self.platform.deliver(
            self.message_obj.raw_message["chat"],
            message,
            self.generation,
            self.get_extra("_aw_deadline"),
            self.get_extra("_aw_origins", ()),
        )
        await super().send(message)


@register_platform_adapter(
    TYPE,
    "WhatsApp · linked device",
    support_streaming_message=False,
    default_config_tmpl={"id": "whatsapp", "type": TYPE, "enable": False},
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
        self.generation = 0
        self.pending = {}
        self.process = None
        self.inboxes = {}
        self.workers = set()
        self.waiting = 0
        self.dropped = 0
        self.owner = None
        self.seen = OrderedDict()
        self.stopping = False
        self.write_lock = asyncio.Lock()
        self.reconnect_lock = asyncio.Lock()
        self.recovery_lock = asyncio.Lock()

    def meta(self):
        return PlatformMetadata(
            TYPE, "WhatsApp", self.config["id"], support_streaming_message=False
        )

    def get_client(self):
        return self

    def pairing_state(self):
        """Render the latest ephemeral QR for authenticated owner views."""
        info = {
            k: self.connection[k]
            for k in ("state", "qr", "expires_at", "reason")
            if self.connection.get(k)
        }
        if info.get("qr"):
            if info.get("expires_at", 0) <= time.time():
                return {"state": "error", "reason": "expired"}
            buffer = io.BytesIO()
            qrcode.make(info["qr"]).save(buffer, format="PNG")
            info["qr"] = (
                "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
            )
        return info

    def _set_connection(self, row):
        if row.get("state") == "online" and row.get("me"):
            self.owner = row["me"]
        if self.connection.get("state") == "online" and (
            row.get("state") != "online"
            or row.get("me") != self.connection.get("me")
            or row.get("generation") != self.connection.get("generation")
            or row.get("epoch") != self.connection.get("epoch")
        ):
            self.generation += 1
        self.connection = {
            k: row[k]
            for k in ("state", "me", "lid", "generation", "epoch")
            if row.get(k) is not None
        }
        if row.get("state") == "qr":
            self.connection.update(
                qr=row.get("qr", ""), expires_at=row.get("expires_at", 0)
            )
        if row.get("state") == "error":
            reason = str(row.get("error", "")).lower()
            for token, code in (
                ("expired", "expired"),
                ("account changed", "account_changed"),
                ("update required", "outdated"),
                ("login refused", "refused"),
            ):
                if token in reason:
                    self.connection["reason"] = code
                    break

    def _check_generation(self, generation):
        if self.connection.get("state") != "online" or generation != self.generation:
            raise ConnectionError("WhatsApp session changed. Message was not replayed.")

    async def request(self, op, *, deadline=None, **fields):
        """Submit once. A lost response never authorizes a second send."""
        proc = self.process
        if not proc or proc.returncode is not None or not proc.stdin:
            raise ConnectionError("WhatsApp client is offline")
        generation = self.generation
        bound = op in ACCOUNT_OPS
        if bound and "generation" in self.connection:
            fields.update(
                expected_me=self.connection.get("me"),
                generation=self.connection["generation"],
                epoch=self.connection.get("epoch"),
            )
        if op == "reconnect":
            fields["generation"] = self.connection.get("generation")
        now = asyncio.get_running_loop().time()
        end = now + (12 if op == "reconnect" else 180)
        if deadline is not None:
            end = min(end, deadline)
        if end <= now:
            raise TimeoutError("Request deadline elapsed")
        fields["deadline_ms"] = int((time.time() + end - now) * 1000)
        uid = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        # The Rust actor runs one command at a time. Keep waiting sends cancellable
        # here instead of filling the child pipe after an assistant rule is paused.
        async with asyncio.timeout_at(end), self.write_lock:
            if bound:
                self._check_generation(generation)
            if proc is not self.process:
                raise ConnectionError("WhatsApp client restarted")
            payload = (
                json.dumps({**fields, "op": op, "id": uid}, ensure_ascii=False) + "\n"
            ).encode()
            if len(payload) > 1024 * 1024:
                raise ValueError("WhatsApp operation exceeds 1 MiB")
            self.pending[uid] = future
            try:
                proc.stdin.write(payload)
                await proc.stdin.drain()
                return await future
            finally:
                self.pending.pop(uid, None)

    async def reconnect(self):
        """Restart transport only on an explicit request for an inactive session."""
        async with self.reconnect_lock:
            if self.pairing_state()["state"] not in INACTIVE:
                return
            previous = self.connection
            await self.request("reconnect")
            if self.connection is previous:
                self._set_connection({"state": "connecting"})

    async def recover(self, manager) -> bool:
        """Share recovery between the assistant and standalone owner pages."""
        async with self.recovery_lock:
            state = self.pairing_state()["state"]
            if (
                not self.process
                and state == "connecting"
                and self.status.value in {"pending", "running"}
            ):
                return False
            if self.process and self.process.returncode is None:
                if state not in INACTIVE:
                    return False
                try:
                    async with asyncio.timeout(12):
                        await self.reconnect()
                    return False
                except (OSError, RuntimeError, TimeoutError):
                    if self.pairing_state()["state"] not in INACTIVE:
                        return False
            if self not in manager.get_insts():
                return False
            await manager.reload(self.config)
            return True

    async def deliver(self, chat, chain, generation=None, deadline=None, origins=()):
        """Send text and attachments in order with an optional native quotation."""
        generation = self.generation if generation is None else generation
        self._check_generation(generation)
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
                else:
                    raise ValueError("WhatsApp mentions require an individual JID")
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
                if kind == "audio":
                    if text.strip():
                        parts.append({"text": text, "mentions": mentions})
                    mentions = []
                    text = ""
                part = {
                    "kind": kind,
                    "path": str(local),
                    "text": text,
                    "mentions": mentions,
                }
                if isinstance(p, File) and p.name:
                    part["filename"] = Path(p.name).name
                parts.append(part)
                mentions = []
                text = ""
            elif not isinstance(p, Reply):
                raise ValueError("Unsupported WhatsApp message component")
        if text.strip():
            parts.append({"text": text, "mentions": mentions})
        if not parts:
            raise ValueError("Nothing to send")
        for part in parts:
            self._check_generation(generation)
            if not part["mentions"]:
                part.pop("mentions")
            if reply:
                part["reply_to"] = reply
                reply = None
            if deadline is not None:
                part["deadline"] = deadline
            if origins:
                part["origins"] = origins
            result = await self.request("send", chat=chat, **part)
            if result.get("warning"):
                logger.warning(
                    "WhatsApp sent a message but could not update local history"
                )
            if not result.get("message_id"):
                raise RuntimeError("Missing delivery ID. Check chat before retrying.")

    async def send_by_session(self, session, message_chain):
        await self.deliver(session.session_id, message_chain)
        await super().send_by_session(session, message_chain)

    async def attachment(self, m, generation):
        kind, chat, key = m["kind"], m["chat"], m["message_id"]
        target = (self.connection.get("me"), chat, key)
        try:
            self._check_generation(generation)
            if self.seen.get(target):
                raise ConnectionError("Attachment recalled")
            result = await self.request("download", chat=chat, message_id=key)
            self._check_generation(generation)
            path = Path(result["path"]).resolve(strict=True)
            if path.parent != self.directory.resolve() / "media" or not path.is_file():
                raise ValueError("Download escaped profile")
            if self.seen.get(target):
                raise ConnectionError("Attachment recalled")
            if kind == "document":
                return File(
                    name=Path(m.get("filename") or path.name).name, file=str(path)
                )
            return MEDIA[kind].fromFileSystem(str(path))
        except (OSError, ValueError, RuntimeError, KeyError):
            return Plain(f"[{kind} unavailable]")

    async def incoming(self, m):
        """Project live Rust events onto AstrBot's native message chain."""
        generation = self.generation
        cleanup = m.get("event") == "recall"
        me = self.connection.get("me")
        if cleanup:
            # The Rust store verifies the owner and author even during history
            # transfer. Never project historical text as user input.
            if not self.config.get("astrweave_managed") or not m.get("reply_to"):
                return
            if m.get("kind") != "revoke" or m.get("generation") is None:
                return
            me = me or self.owner or m.get("me")
            m = {**m, "text": "", "mentions": [], "mentioned_me": False}
        elif self.connection.get("state") != "online":
            return
        if m.get("from_me") or m.get("historical") or m.get("is_history"):
            return
        chat = m.get("chat")
        key = m.get("message_id")
        if m.get("me", me) != me or any(
            m.get(k) != self.connection.get(k) for k in ("generation", "epoch")
        ):
            return
        if not (chat and key and me) or chat.endswith(("@newsletter", "@broadcast")):
            return
        kind = m.get("kind", "text")
        recall = kind in RECALL
        # A recall upgrades the existing receipt and prevents a later replay.
        target = (m.get("reply_to") or key) if recall else key
        identity = (me, chat, target)
        if identity in self.seen and (not recall or self.seen[identity]):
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
        if (
            m.get("reply_to")
            and not recall
            and not self.seen.get((me, chat, m["reply_to"]))
        ):
            author = m.get("reply_sender") or ""
            if m.get("reply_to_me") or (
                author and author == self.connection.get("lid")
            ):
                author = me
            obj.message.append(
                Reply(
                    id=m["reply_to"],
                    sender_id=author,
                    message_str=m.get("quote")
                    or m.get("reply_text")
                    or m.get("quoted_text")
                    or "",
                )
            )
        mentions = list(m.get("mentions") or [])
        if (
            m.get("mentioned_me") or self.connection.get("lid") in mentions
        ) and me not in mentions:
            mentions.append(me)
        obj.message.extend(
            _text_parts(obj.message_str, mentions, me, self.connection.get("lid"))
        )
        media = kind in MEDIA or kind == "document"
        if not obj.message:
            if not (media or recall):
                return
            obj.message.append(Plain(""))
        event = WhatsAppEvent(obj, self)
        if self.config.get("astrweave_managed"):
            event.set_extra("astrweave_managed", True)
            # The built-in ProcessStage checks 'not event.call_llm' before replying.
            event.should_call_llm(True)
        elif media:
            await event.load_media()
            if generation != self.generation or self.seen.get(identity):
                return
        if recall:
            event.should_call_llm(True)
            event.set_extra("astrweave_recall_id", target)
        if me in mentions:
            event.set_extra("astrweave_mentioned", True)
        self.commit_event(event)
        self.seen[identity] = recall
        self.seen.move_to_end(identity)
        if len(self.seen) > 4096:
            self.seen.popitem(last=False)

    def enqueue(self, row):
        """Keep chat order without blocking text in other chats behind media."""
        chat = row.get("chat")
        if not chat or self.connection.get("state") != "online":
            return
        if self.waiting >= 512:
            self.dropped += 1
            if self.dropped == 1:
                logger.error("WhatsApp event queue full. Review client history.")
            return
        self.waiting += 1
        if chat in self.inboxes:
            self.inboxes[chat].append((self.generation, row))
            return
        self.inboxes[chat] = deque([(self.generation, row)])
        task = asyncio.create_task(self.consume(chat))
        self.workers.add(task)
        task.add_done_callback(self.workers.discard)

    async def consume(self, chat):
        items = self.inboxes[chat]
        try:
            while items:
                try:
                    generation, row = items[0]
                    if generation == self.generation:
                        await self.incoming(row)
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
            if self.dropped and self.waiting < 512:
                logger.warning(
                    "WhatsApp backlog recovered after %d skipped events", self.dropped
                )
                self.dropped = 0

    async def run(self):
        binary = shutil.which(BINARY)
        if not binary:
            self.connection = {"state": "unavailable"}
            raise RuntimeError("Install astrweave-whatsapp or use the bundled image")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Keep secrets for other integrations out of the child environment.
        env = {k: v for k, v in os.environ.items() if k.upper() in CLIENT_ENV}
        try:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "--headless",
                "--data-dir",
                str(self.directory),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=16 * 1024 * 1024,
                env=env,
            )
        except OSError:
            self._set_connection({"state": "error"})
            raise
        self.process = proc
        self.stopping = False
        try:
            async for line in proc.stdout:
                row = json.loads(line)
                if row.get("event") == "status":
                    self._set_connection(row)
                elif row.get("event") in {"message", "recall"}:
                    # Never block the pipe reader behind a download's own response.
                    if row.get("kind") in RECALL or self.config.get(
                        "astrweave_managed"
                    ):
                        try:
                            await self.incoming(row)
                        except Exception as exc:
                            logger.error(
                                "WhatsApp event failed (%s)", type(exc).__name__
                            )
                    else:
                        self.enqueue(row)
                elif row.get("event") == "warning":
                    logger.warning("WhatsApp local history or receipt update failed")
                elif (f := self.pending.get(row.get("id"))) and not f.done():
                    if row.get("ok"):
                        f.set_result(row.get("data") or {})
                    else:
                        message = row.get("error", "")
                        if (
                            "timed out" in message
                            or "expired before execution" in message
                        ):
                            error = TimeoutError(
                                "Verify WhatsApp delivery before retrying"
                            )
                        elif "revoked" in message or "Quoted message" in message:
                            error = RuntimeError("Original message unavailable")
                        else:
                            error = RuntimeError("WhatsApp operation failed")
                        f.set_exception(error)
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
        self._set_connection({"state": "offline"})
        for f in list(self.pending.values()):
            if not f.done():
                f.set_exception(ConnectionError("WhatsApp client stopped"))
        proc, self.process = self.process, None
        if proc and proc.returncode is None:
            if os.name == "posix":
                # Rust handles SIGTERM even during an in-flight media request.
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
            else:
                with contextlib.suppress(
                    BrokenPipeError, ConnectionResetError, TimeoutError
                ):
                    proc.stdin.write(b'{"id":"shutdown","op":"stop"}\n')
                    await asyncio.wait_for(proc.stdin.drain(), timeout=2)
                    proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=18)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()

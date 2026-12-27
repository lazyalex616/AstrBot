"""Isolated contract tests. No Web sessions, credentials or internet required."""

import asyncio
from types import SimpleNamespace

import pytest

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Plain, Reply
from extensions.astrbot_plugin_whatsapp_rust.adapter import WhatsAppAdapter


@pytest.fixture()
def platform(tmp_path):
    platform = WhatsAppAdapter({"id": "fixture"}, {}, asyncio.Queue())
    platform.directory = tmp_path
    platform.connection = {"me": "self@s.whatsapp.net", "state": "online"}
    return platform


@pytest.mark.asyncio
async def test_room_quote_mention_recall_and_dedup(platform):
    m = {
        "chat": "room@g.us",
        "message_id": "id",
        "sender": "other@lid",
        "name": "Alice",
        "reply_to": "orig",
        "reply_sender": "self@s.whatsapp.net",
        "quote": "quoted",
        "mentioned_me": True,
        "text": "hello",
    }
    for field in ("historical", "from_me", "is_history"):
        await platform.incoming({**m, field: True})
    await platform.incoming(m)
    await platform.incoming(m)
    assert platform._event_queue.qsize() == 1
    event = platform._event_queue.get_nowait()
    assert event.get_extra("astrweave_mentioned")
    assert event.get_group_id() == m["chat"] and event.get_sender_id() == m["sender"]
    assert event.get_message_str() == "hello"
    quote, mention, text = event.get_messages()
    assert isinstance(quote, Reply) and quote.message_str == "quoted"
    assert isinstance(mention, At) and mention.qq == event.get_self_id()
    assert isinstance(text, Plain)
    await platform.incoming({**m, "kind": "revoke", "reply_to": "id", "text": ""})
    assert platform._event_queue.get_nowait().get_extra("astrweave_recall_id") == "id"


@pytest.mark.asyncio
async def test_no_retry_uncertain_and_no_mixed_destinations(platform):
    calls = []

    async def request(op, **fields):
        calls.append((op, fields))
        return {}

    platform.request = request
    with pytest.raises(RuntimeError, match="Missing delivery"):
        await platform.send_by_session(
            SimpleNamespace(session_id="test@g.us"),
            MessageChain(chain=[Reply(id="old"), Plain("a"), Plain("b")]),
        )
    assert calls == [("send", {"chat": "test@g.us", "text": "ab", "reply_to": "old"})]


@pytest.mark.asyncio
async def test_untrusted_download_cannot_leave_profile(platform, tmp_path):
    file = tmp_path / "a.txt"
    file.write_text("attachment")

    async def request(op, **fields):
        return {"path": str(file)}

    platform.request = request
    platform.directory = tmp_path / "other"
    await platform.incoming(
        {
            "chat": "person@lid",
            "sender": "person@lid",
            "message_id": "1",
            "kind": "document",
            "filename": "a.txt",
        }
    )
    event = platform._event_queue.get_nowait()
    assert event.get_messages()[0].text == "[document unavailable]"


@pytest.mark.asyncio
async def test_media_keeps_chat_order_without_blocking_another_chat(platform, tmp_path):
    ready = asyncio.Event()

    async def download(op, **fields):
        await ready.wait()
        return {"path": str(tmp_path / "device.sqlite3")}

    (tmp_path / "device.sqlite3").write_bytes(b"fixture")
    platform.request = download
    platform.enqueue({"chat": "a@lid", "message_id": "1", "kind": "image"})
    platform.enqueue({"chat": "a@lid", "message_id": "2", "text": "second"})
    platform.enqueue({"chat": "b@lid", "message_id": "3", "text": "third"})
    first = await asyncio.wait_for(platform._event_queue.get(), timeout=2)
    assert first.message_obj.message_id == "3"
    ready.set()
    await asyncio.gather(*platform.workers)
    assert (
        platform._event_queue.get_nowait().get_messages()[0].text
        == "[image unavailable]"
    )
    assert platform._event_queue.get_nowait().message_obj.message_id == "2"
    assert not platform.inboxes and platform.waiting == 0


@pytest.mark.asyncio
async def test_managed_media_waits_for_admission_and_recall_prevents_download(
    platform, tmp_path
):
    from unittest.mock import AsyncMock

    from astrbot.api.message_components import File

    media = tmp_path / "media"
    media.mkdir()
    document = media / "attachment-1.txt"
    document.write_text("fixture")
    platform.request = AsyncMock(return_value={"path": str(document)})
    platform.config["astrweave_managed"] = True
    row = {
        "chat": "123@lid",
        "message_id": "a",
        "kind": "document",
        "filename": "hello.txt",
    }
    await platform.incoming(row)
    accepted = platform._event_queue.get_nowait()
    assert accepted.call_llm
    platform.request.assert_not_awaited()
    await asyncio.gather(accepted.load_media(), accepted.load_media())
    platform.request.assert_awaited_once()
    assert len(accepted.get_messages()) == 1
    assert isinstance(accepted.get_messages()[0], File)
    assert accepted.get_messages()[0].name == "hello.txt"
    await platform.incoming({**row, "message_id": "b"})
    denied = platform._event_queue.get_nowait()
    await platform.incoming(
        {**row, "message_id": "withdraw", "kind": "revoke", "reply_to": "b"}
    )
    await denied.load_media()
    platform.request.assert_awaited_once()
    assert not any(isinstance(p, File) for p in denied.get_messages())


@pytest.mark.asyncio
async def test_mentions_stay_inline_and_native_operations_target_original_chat(
    platform,
):
    from unittest.mock import AsyncMock

    platform.connection.update(me="123@s.whatsapp.net", lid="456@lid")
    await platform.incoming(
        {
            "chat": "101@g.us",
            "message_id": "x",
            "sender": "789@lid",
            "mentions": ["456@lid"],
            "text": "hi @456 there",
        }
    )
    event = platform._event_queue.get_nowait()
    before, mention, after = event.get_messages()
    assert before.text == "hi " and after.text == " there"
    assert isinstance(mention, At) and mention.qq == event.get_self_id()
    platform.request = AsyncMock(
        return_value={"name": "Room", "members": [{"jid": "789@lid", "admin": True}]}
    )
    await event.react("👍")
    platform.request.assert_awaited_once_with(
        "reaction", chat="101@g.us", message_id="x", text="👍"
    )
    group = await event.get_group()
    assert group.group_name == "Room" and group.group_admins == ["789@lid"]
    await platform.incoming(
        {"chat": "101@g.us", "message_id": "r", "kind": "revoke", "reply_to": "x"}
    )
    recall = platform._event_queue.get_nowait()
    assert recall.call_llm and not any(
        isinstance(p, Reply) for p in recall.get_messages()
    )


@pytest.mark.asyncio
async def test_request_timeout_covers_write_lock_and_binds_online_epoch(platform):
    import json
    import time
    from unittest.mock import AsyncMock

    sent = []

    def write(data):
        row = json.loads(data)
        sent.append(row)
        platform.pending[row["id"]].set_result({})

    platform.process = SimpleNamespace(
        returncode=None, stdin=SimpleNamespace(write=write, drain=AsyncMock())
    )
    platform.connection.update(generation=4, epoch=9)
    async with platform.write_lock:
        with pytest.raises(TimeoutError):
            await platform.request(
                "send", deadline=asyncio.get_running_loop().time() + 0.01
            )
    assert not sent and not platform.pending
    await platform.request("read", chat="123@lid")
    assert sent[0]["epoch"] == 9 and sent[0]["deadline_ms"] > time.time() * 1000
    await platform.incoming(
        {
            "chat": "123@lid",
            "generation": 4,
            "epoch": 8,
            "text": "stale",
            "message_id": "x",
        }
    )
    assert platform._event_queue.empty()


def test_pairing_code_freshness_and_no_account_fields(platform, monkeypatch):
    import time

    monkeypatch.setattr(time, "time", lambda: 100)
    platform._set_connection(
        {"state": "qr", "qr": "fixture", "expires_at": 101, "me": "self@lid"}
    )
    view = platform.pairing_state()
    assert view["qr"].startswith("data:image/png;base64,") and view["expires_at"] == 101
    assert "me" not in view
    monkeypatch.setattr(time, "time", lambda: 101)
    assert platform.pairing_state() == {"state": "error", "reason": "expired"}
    platform._set_connection({"state": "online", "me": "self@lid", "qr": "stale"})
    assert platform.pairing_state() == {"state": "online"}


@pytest.mark.asyncio
async def test_lid_reply_and_inflight_account_change(platform):
    platform.connection["lid"] = "self@lid"
    await platform.incoming(
        {
            "chat": "a@g.us",
            "message_id": "1",
            "sender": "other@lid",
            "reply_to": "origin",
            "reply_sender": "self@lid",
            "text": "hello",
        }
    )
    event = platform._event_queue.get_nowait()
    assert event.get_messages()[0].sender_id == event.get_self_id()
    platform.enqueue({"chat": "a@g.us", "message_id": "2", "text": "old"})
    old = platform.connection.copy()
    platform._set_connection({"state": "logged_out"})
    platform._set_connection(old)
    await asyncio.gather(*platform.workers)
    assert platform._event_queue.empty()
    with pytest.raises(ConnectionError, match="session changed"):
        await event.send(MessageChain(chain=[Plain("do not send")]))


@pytest.mark.asyncio
async def test_wire_binding_and_duplicate_reconnect(platform):
    import json
    from unittest.mock import AsyncMock

    lines = []

    def write(data):
        row = json.loads(data)
        lines.append(row)
        platform.pending[row["id"]].set_result({})

    platform.process = SimpleNamespace(
        returncode=None, stdin=SimpleNamespace(write=write, drain=AsyncMock())
    )
    platform._set_connection({"state": "online", "me": "self@lid", "generation": 4})
    await platform.incoming(
        {
            "chat": "test@lid",
            "me": "self@lid",
            "generation": 3,
            "text": "old",
            "message_id": "one",
        }
    )
    assert platform._event_queue.empty()
    await platform.request("read", chat="test@lid")
    assert lines[0]["expected_me"] == "self@lid" and lines[0]["generation"] == 4
    platform._set_connection({"state": "logged_out"})
    await asyncio.gather(platform.reconnect(), platform.reconnect())
    assert [r["op"] for r in lines] == ["read", "reconnect"]
    assert platform.pairing_state() == {"state": "connecting"}


@pytest.mark.asyncio
async def test_verified_offline_recall_is_cleanup_only(platform):
    from unittest.mock import AsyncMock

    platform.config["astrweave_managed"] = True
    platform._set_connection(
        {"state": "online", "generation": 4, "epoch": 1, "me": "123@lid"}
    )
    platform._set_connection({"state": "offline", "generation": 4, "epoch": 1})
    recall = {
        "event": "recall",
        "kind": "revoke",
        "message_id": "r",
        "reply_to": "x",
        "me": "123@lid",
        "chat": "456@lid",
        "sender": "456@lid",
        "generation": 4,
        "epoch": 1,
        "text": "hidden",
    }
    for mismatch in (
        {"me": "other@lid"},
        {"generation": 3},
        {"epoch": 2},
        {"kind": "text"},
    ):
        await platform.incoming({**recall, **mismatch})
    assert platform._event_queue.empty()
    await platform.incoming(recall)
    await platform.incoming(recall)
    event = platform._event_queue.get_nowait()
    assert event.get_extra("astrweave_recall_id") == "x" and event.call_llm
    assert not event.get_message_str() and platform._event_queue.empty()
    platform.request = AsyncMock()
    await event.send(MessageChain(chain=[Plain("forbidden")]))
    await event.react("👍")
    platform.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_each_send_part_preserves_all_origins(platform, tmp_path):
    from unittest.mock import AsyncMock

    from astrbot.api.message_components import File

    platform.request = AsyncMock(return_value={"message_id": "ok"})
    path = tmp_path / "media" / "attachment-99.txt"
    path.parent.mkdir()
    path.write_text("test")
    chain = MessageChain(chain=[File(name="name.txt", file=str(path)), Plain("next")])
    await platform.deliver("123@lid", chain, origins=("first", "second"))
    assert platform.request.await_count == 2
    assert all(
        call.kwargs["origins"] == ("first", "second")
        for call in platform.request.await_args_list
    )
    assert platform.request.await_args_list[0].kwargs["filename"] == "name.txt"


@pytest.mark.asyncio
async def test_exited_client_is_recoverable(platform, monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("shutil.which", lambda name: "offline-binary")
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("unavailable"))
    )
    with pytest.raises(OSError):
        await platform.run()
    assert platform.pairing_state() == {"state": "error"}

    async def eof():
        yield b'{"event":"status","state":"connecting"}\n'

    proc = SimpleNamespace(stdout=eof(), returncode=1)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(ConnectionError):
        await platform.run()
    assert platform.process is None and platform.pairing_state() == {"state": "offline"}

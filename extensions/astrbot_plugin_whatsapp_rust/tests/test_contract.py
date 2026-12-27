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
    platform.config["astrweave_managed"] = True
    platform.enqueue({"chat": "a@lid", "message_id": "1", "kind": "image"})
    platform.enqueue({"chat": "a@lid", "message_id": "2", "text": "second"})
    platform.enqueue({"chat": "b@lid", "message_id": "3", "text": "third"})
    first = await asyncio.wait_for(platform._event_queue.get(), timeout=2)
    assert first.message_obj.message_id == "3" and first.call_llm
    ready.set()
    await asyncio.gather(*platform.workers)
    assert (
        platform._event_queue.get_nowait().get_messages()[0].text
        == "[image unavailable]"
    )
    assert platform._event_queue.get_nowait().message_obj.message_id == "2"
    assert not platform.inboxes and platform.waiting == 0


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

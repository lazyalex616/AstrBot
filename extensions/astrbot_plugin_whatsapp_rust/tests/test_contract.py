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

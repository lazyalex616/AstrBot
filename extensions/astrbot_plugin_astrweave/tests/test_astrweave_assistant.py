"""Use the actual plugin, agent loop and ASGI router without a network or account."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from astrbot_plugin_astrweave import main
from astrbot_plugin_astrweave.astrweave import Assistant, Rule, Settings, Target
from astrbot_plugin_astrweave.astrweave import web as astrweave
from astrbot_plugin_astrweave.astrweave.turn import handle_event, room_for
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from astrbot.core.message.components import At, Image, Plain, Reply
from astrbot.core.platform import (
    AstrBotMessage,
    AstrMessageEvent,
    Group,
    MessageMember,
    MessageType,
    PlatformMetadata,
)
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.provider import Provider
from astrbot.core.star.context import Context
from astrbot.dashboard.api import plugins
from astrbot.dashboard.responses import ApiError, error


class OfflineProvider(Provider):
    def __init__(self):
        super().__init__({"key": ["must-stay-private"]}, {})
        self.calls = []
        self.draws = []
        self.responses = []

    def meta(self):
        return SimpleNamespace(id="offline")

    def get_current_key(self):
        return ""

    def set_key(self, key):
        raise AssertionError("No credentials are needed")

    async def get_models(self):
        return ["offline"]

    async def text_chat(self, **kwargs):
        self.calls.append(kwargs)
        return (
            self.responses.pop(0)
            if self.responses
            else LLMResponse("assistant", "reply")
        )

    async def generate_image(self, prompt, image_urls):
        self.draws.append(prompt)
        return "base64://AA=="


@pytest.fixture
def assistant(tmp_path, monkeypatch):
    monkeypatch.setattr("astrbot_plugin_astrweave.astrweave.turn.JOIN_SECONDS", 0)
    state = Assistant(tmp_path / "assistant.db")
    provider = OfflineProvider()
    context = Context.__new__(Context)
    context._config = {"dashboard": {"username": "test"}}
    context.registered_web_apis = []
    context.provider_manager = SimpleNamespace(
        llm_tools=FunctionToolManager(),
        provider_insts=[provider],
        get_provider_by_id=AsyncMock(return_value=provider),
    )
    context.astrbot_config_mgr = SimpleNamespace(get_conf=lambda _: {})
    persona = {"name": "editor", "prompt": "Summarize in plain language."}
    context.persona_manager = SimpleNamespace(
        get_default_persona_v3=AsyncMock(return_value=persona),
        personas_v3=[persona],
        get_persona_v3_by_id=lambda name: persona if name == "editor" else None,
    )
    adapter = SimpleNamespace(
        meta=lambda: PlatformMetadata("offline", "Test", "aw_wechat")
    )
    context.platform_manager = SimpleNamespace(
        platform_insts=[adapter],
        get_insts=lambda: [adapter],
        astrbot_config=context._config,
    )
    monkeypatch.setattr(main, "get_assistant", lambda: state)
    monkeypatch.setattr(astrweave, "get_assistant", lambda: state)
    return state, provider, context


def incoming(
    message="1",
    text="question",
    *,
    sender="reader",
    account="bot",
    session="room",
    parts=None,
):
    msg = AstrBotMessage()
    msg.self_id = account
    msg.message_id = message
    msg.type = MessageType.GROUP_MESSAGE
    msg.group = Group(session)
    msg.sender = MessageMember(sender, sender)
    msg.message_str = text
    msg.message = parts if parts is not None else [At(qq=account), Plain(text)]
    event = AstrMessageEvent(
        text, msg, PlatformMetadata("offline", "Test", "aw_wechat"), session
    )
    event.send = AsyncMock()
    return event


def configure(state, **options):
    rule = Rule(
        platform_id="aw_wechat", session_id="*", provider_id="offline", **options
    )
    state.save(Settings(revision=state.settings.revision, enabled=True, rules=[rule]))


@pytest.mark.asyncio
async def test_default_and_denied_rules_suppress_native_fallback(assistant):
    state, provider, context = assistant
    plugin = main.Main(context)
    managed = main.ManagedConversation()
    event = incoming()
    plain = incoming()
    assert not managed.filter(plain, {"platform": [{"id":"aw_wechat","type":"other"}]})
    assert not plain.call_llm
    assert managed.filter(event, {}) and event.call_llm
    await plugin.route(event)
    assert event.is_stopped()
    assert not provider.calls
    configure(state, allow_users=["reader", "denied"], deny_users=["denied"])
    state.save(
        Settings(
            revision=1,
            enabled=True,
            rules=[
                *state.settings.rules,
                Rule(platform_id="aw_wechat", session_id="closed", enabled=False),
            ],
        )
    )
    for blocked in (
        incoming(sender="denied"),
        incoming(sender="guest"),
        incoming(session="closed"),
        incoming(sender="bot"),
    ):
        await plugin.route(blocked)
        assert blocked.is_stopped()
        blocked.send.assert_not_awaited()
    assert not provider.calls
    unrelated = incoming()
    unrelated.platform_meta.id = "unmanaged"
    assert not managed.filter(unrelated, {}) and not unrelated.call_llm


@pytest.mark.asyncio
async def test_native_agent_quoting_context_and_scope(assistant):
    state, provider, context = assistant
    configure(state, persona_id="editor", memory=True, keywords=["assistant"])
    first = incoming("1", "earlier context", parts=[Plain("earlier context")])
    await handle_event(context, state, first)
    assert not provider.calls
    second = incoming(
        "2", parts=[Reply(id="old", sender_id="bot", message_str="quoted text")]
    )
    await handle_event(context, state, second)
    second.send.assert_awaited_once()
    chain = second.send.await_args.args[0].chain
    assert isinstance(chain[0], Reply) and chain[0].id == "2"
    assert chain[1].text == "reply"
    assert "earlier context" in str(provider.calls[0])
    assert "quoted text" in str(provider.calls[0])
    assert "Summarize in plain language" in str(provider.calls[0])
    restarted = Assistant(state.path)
    await handle_event(context, restarted, second)
    second.send.assert_awaited_once()
    await handle_event(context, restarted, incoming("2", account="different"))
    assert "earlier context" not in str(provider.calls[-1])
    restarted.recall(room_for(first), "1")
    await handle_event(
        context, restarted, incoming("3", "Assistant!", parts=[Plain("Assistant!")])
    )
    assert "earlier context" not in str(provider.calls[-1])
    assert "question" in str(provider.calls[-1])
    restarted.clear(Target(platform_id="aw_wechat", session_id="*"))
    await handle_event(context, restarted, incoming("4", text="new"))
    assert "Assistant!" not in str(provider.calls[-1])


@pytest.mark.asyncio
async def test_image_request_uses_selected_provider_once(assistant):
    state, provider, context = assistant
    configure(state, drawing=True)
    provider.responses.append(
        LLMResponse(
            "assistant",
            "",
            tools_call_name=["astrweave_draw"],
            tools_call_args=[{"prompt": "a blue cube"}],
            tools_call_ids=["draw1"],
        )
    )
    event = incoming(text="Draw a blue cube")
    await handle_event(context, state, event)
    assert provider.draws == ["a blue cube"]
    assert isinstance(event.send.await_args.args[0].chain[-1], Image)
    assert len(provider.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["recall", "disable", "clear", "cancel"])
async def test_late_provider_completion_cannot_send(assistant, action):
    state, provider, context = assistant
    configure(state)
    started = asyncio.Event()

    async def slow_provider(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return LLMResponse("assistant", "stale result")

    provider.text_chat = slow_provider
    event = incoming()
    pending = asyncio.create_task(handle_event(context, state, event))
    await asyncio.wait_for(started.wait(), 3)
    job = next(iter(state.jobs.values()))
    if action == "recall":
        state.recall(room_for(event), "1")
    elif action == "clear":
        state.clear(Target(platform_id="aw_wechat", session_id="room"))
    elif action == "disable":
        state.save(Settings(revision=1, enabled=False, rules=[]))
    else:
        assert state.cancel(job.id)
    await asyncio.wait_for(pending, 3)
    event.send.assert_not_awaited()
    assert job.state == "cancelled"
    assert not state.tasks


@pytest.mark.asyncio
async def test_uncertain_send_is_not_repeated(assistant):
    state, _, context = assistant
    configure(state)
    event = incoming()
    event.send.side_effect = TimeoutError
    await handle_event(context, state, event)
    assert next(iter(state.jobs.values())).state == "uncertain"
    await handle_event(context, Assistant(state.path), event)
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_authenticated_settings_reject_stale_writers_and_hide_credentials(
    assistant,
):
    state, provider, context = assistant
    from astrbot.dashboard.asgi_runtime import FastAPIAppAdapter
    from astrbot.dashboard.services.plugin_page_service import PluginPageService

    app = FastAPI()
    FastAPIAppAdapter(app)
    app.state.jwt_secret = "offline" * 8
    app.state.core_lifecycle = SimpleNamespace(star_context=context)
    from astrbot.core.star import PluginManager

    metadata = PluginManager._load_plugin_metadata(str(Path(main.__file__).parent))
    assert metadata.name == "astrbot_plugin_astrweave"
    root = Path(main.__file__).parent
    metadata.root_dir_name = root.name
    page_service = PluginPageService(
        SimpleNamespace(plugin_store_path=str(root.parent))
    )
    assert (
        await page_service.get_plugin_page(metadata, "assistant")
    ).entry_file == "index.html"
    assert metadata.views[0].name == "assistant"
    assert (
        metadata.i18n["en-US"]["views"]["assistant"]["title"] == "AstrWeave Assistant"
    )
    assert metadata.i18n["zh-CN"]["views"]["assistant"]["title"] == "星织助手"
    plugin = main.Main(context)
    app.include_router(plugins.router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        return JSONResponse(error(exc.message), status_code=exc.status_code)

    url = "/api/v1/plugins/extensions/astrbot_plugin_astrweave/assistant"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://offline.invalid"
    ) as client:
        assert (await client.get(url)).status_code == 401
        assert (
            await client.post(url, json=state.settings.model_dump())
        ).status_code == 401
        token = jwt.encode(
            {"username": "test"}, app.state.jwt_secret, algorithm="HS256"
        )
        client.headers["Authorization"] = "Bearer " + token
        rejected = jwt.encode(
            {"username": "former-owner"}, app.state.jwt_secret, algorithm="HS256"
        )
        assert (
            await client.get(url, headers={"Authorization": "Bearer " + rejected})
        ).status_code == 403
        key = SimpleNamespace(key_id="test", scopes=["chat"])
        app.state.db = SimpleNamespace(
            get_active_api_key_by_hash=AsyncMock(return_value=key),
            touch_api_key=AsyncMock(),
        )
        agent = {"Authorization": "ApiKey offline-example"}
        assert (await client.get(url, headers=agent)).status_code == 403
        key.scopes = ["plugin"]
        assert (await client.get(url, headers=agent)).status_code == 200
        for method in ("GET", "POST"):
            assert (
                await client.request(method, url + "/recent", headers=agent, json={})
            ).status_code == 403
        assert (await client.post(url + "/recent", json={})).status_code == 409
        result = await client.get(url)
        assert result.json()["data"]["providers"] == ["offline"]
        assert "must-stay-private" not in result.text
        assert result.json()["data"]["provider_details"][0]["drawing"] is True
        payload = state.settings.model_dump()
        payload["enabled"] = True
        assert (await client.post(url, json=payload)).json()["data"]["revision"] == 1
        assert (await client.post(url, json=payload)).status_code == 409
        edit = {
            "platform_id": "aw_wechat",
            "session_id": "*",
            "revision": 1,
            "instructions": "Keep replies short.",
        }
        assert (await client.post(url + "/tune", json=edit, headers=agent)).json()[
            "data"
        ]["revision"] == 2
        assert state.settings.rules[0].instructions == "Keep replies short."
        assert not state.settings.rules[0].enabled
        assert (
            await client.post(
                url + "/tune", json={**edit, "revision": 2, "session_id": "missing"}
            )
        ).status_code == 404
        payload["revision"] = 2
        payload["rules"] *= 2
        assert (await client.post(url, json=payload)).status_code == 422
        assert (
            await client.post(
                url + "/memory/clear",
                json={"platform_id": "aw_wechat", "session_id": "*", "revision": 2},
            )
        ).status_code == 200
        target = {"platform_id": "aw_wechat", "session_id": "*", "revision": 2}
        assert (
            await client.post(url + "/memory/clear", json=target, headers=agent)
        ).status_code == 403
        assert (
            await client.post(url + "/memory/clear", json=dict(target, revision=1))
        ).status_code == 409
        assert (await client.get(url + "/jobs", headers=agent)).json()["data"] == {
            "jobs": []
        }
        incomplete = dict(
            state.settings.model_dump(), rules=[{"platform_id": "p", "session_id": "*"}]
        )
        assert (await client.post(url, json=incomplete)).status_code == 422
        incomplete["rules"][0].update(enabled=True,tools=["missing"])
        assert (await client.post(url, json=incomplete)).status_code == 422
        sample = {
            "rule": {
                "platform_id": "offline",
                "session_id": "*",
                "provider_id": "offline",
                "keywords": ["name"],
                "instructions": "Brief.",
            },
            "text": "Hello Name",
        }
        assert (await client.post(url + "/preview", json=sample)).json()["data"] == {
            "reason": "keyword",
            "direct": True,
        }
        assert (await client.post(url + "/test", json=sample)).json()["data"] == {
            "text": "reply"
        }
        sample.update(text="别回了", mentioned=True)
        assert (await client.post(url + "/preview", json=sample)).json()["data"] == {
            "reason": "stop",
            "direct": False,
        }
        del sample["mentioned"]
        provider.responses.append(LLMResponse("assistant", " "))
        assert (await client.post(url + "/test", json=sample)).status_code == 502
        before = state.settings.model_dump()
        context.get_all_providers = lambda: (_ for _ in ()).throw(
            ValueError("catalog unavailable")
        )
        assert (
            await client.post(url, json=dict(before, enabled=False))
        ).status_code == 500
        assert state.settings.model_dump() == before
        assert not state.jobs
        await plugin.terminate()
        assert not context.registered_web_apis


@pytest.mark.asyncio
async def test_aware_requires_both_votes_and_no_action_tools(assistant, monkeypatch):
    from astrbot_plugin_astrweave.astrweave import turn

    state, provider, context = assistant
    configure(state, mode="aware", drawing=True, memory=True)
    monkeypatch.setattr(
        turn, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": AsyncMock()})
    )
    provider.responses.extend(
        LLMResponse("assistant", answer) for answer in ["YES", "NO", "YES", "YES"]
    )
    silent = incoming("1", parts=[Plain("question")])
    await handle_event(context, state, silent)
    silent.send.assert_not_awaited()
    addressed = incoming("2", parts=[Plain("question")])
    await handle_event(context, state, addressed)
    addressed.send.assert_awaited_once()
    assert len(provider.calls) == 5
    assert not provider.calls[-1].get("func_tool")
    assert all(not call.get("func_tool") for call in provider.calls[:4])


@pytest.mark.asyncio
async def test_plugin_skills_and_tools_respect_persona_and_permissions(
    assistant, monkeypatch, tmp_path
):
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.skills.skill_manager import SkillManager

    state, provider, context = assistant
    configure(
        state,
        persona_id="editor",
        skills=["selected", "excluded"],
        tools=["lookup", "other"],
    )
    context.persona_manager.personas_v3[0].update(
        {"skills": ["selected"], "tools": ["lookup"]}
    )
    root = tmp_path / "skills"
    for name in ("selected", "excluded"):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("Use skill " + name, encoding="utf-8")
    monkeypatch.setattr(
        "astrbot_plugin_astrweave.astrweave.turn.SkillManager",
        lambda: SkillManager(skills_root=str(root)),
    )
    manager = context.get_llm_tool_manager()
    checked = AsyncMock(return_value="Permission denied")
    monkeypatch.setattr(manager, "_check_tool_permission", checked)
    handler = AsyncMock(return_value="protected")
    for name in ("lookup", "other"):
        manager.func_list.append(
            FunctionTool(
                name=name,
                description="test",
                parameters={"type": "object", "properties": {}},
                handler=handler,
            )
        )
    provider.responses.append(
        LLMResponse(
            "assistant",
            "",
            tools_call_name=["lookup"],
            tools_call_args=[{}],
            tools_call_ids=["test"],
        )
    )
    event = incoming()
    await handle_event(context, state, event)
    event.send.assert_awaited_once()
    assert "Use skill selected" in str(provider.calls[0])
    assert "Use skill excluded" not in str(provider.calls[0])
    assert [t.name for t in provider.calls[0]["func_tool"].tools] == ["lookup"]
    checked.assert_awaited_once()
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_account_replaced_before_delivery(assistant):
    state, provider, context = assistant
    configure(state)
    adapter = context.platform_manager.platform_insts[0]
    adapter.connection = {"me": "bot", "state": "online"}
    event = incoming()
    event.platform_meta.name = "astrweave_whatsapp"

    async def switch(**kwargs):
        adapter.connection["me"] = "replacement"
        return LLMResponse("assistant", "private")

    provider.text_chat = switch
    await handle_event(context, state, event)
    event.send.assert_not_awaited()
    assert next(iter(state.jobs.values())).state == "cancelled"


@pytest.mark.asyncio
async def test_whatsapp_challenge_matches_once_without_invoking_agent(
    assistant, monkeypatch
):
    from extensions.astrbot_plugin_whatsapp_rust.adapter import WhatsAppAdapter

    state, provider, context = assistant
    adapter = WhatsAppAdapter(
        {"id": "aw_whatsapp", "astrweave_managed": True}, {}, asyncio.Queue()
    )
    context.platform_manager.platform_insts.append(adapter)
    adapter.connection = {
        "state": "online",
        "me": "123@s.whatsapp.net",
        "lid": "222@lid",
    }
    plugin = main.Main(context)
    req = SimpleNamespace(username="test", method="POST")
    monkeypatch.setattr(astrweave, "request", req)
    monkeypatch.setattr(astrweave, "_ok", lambda item: item)
    first = await plugin.api.recent({})
    match = await plugin.api.recent({})
    assert match["code"] and not match["sessions"]
    for i, text in enumerate(
        ["unrelated", first["code"], match["code"], match["code"]]
    ):
        await adapter.incoming(
            {
                "chat": f"{100 + i}@g.us",
                "sender": "333@lid",
                "message_id": str(i + 1),
                "text": text,
            }
        )
        event = adapter._event_queue.get_nowait()
        assert main.ManagedConversation().filter(event, {})
        await plugin.route(event)
        assert event.is_stopped()
    req.method = "GET"
    result = await plugin.api.recent()
    assert [s["session_id"] for s in result["sessions"]] == ["102@g.us"]
    assert "333@lid" not in str(result) and "unrelated" not in str(result)
    assert not state.jobs and not provider.calls
    req.method = "POST"
    adapter.request = AsyncMock(
        return_value={
            "chats": [
                {"chat": "101@g.us", "name": "Weekend", "preview": "private text"},
                {"chat": "222@lid"},
                {"chat": "123@s.whatsapp.net"},
                {"chat": "*"},
                {"chat": "333@lid"},
            ]
        }
    )
    chats = await plugin.api.recent({"source": "chats"})
    assert [c["session_id"] for c in chats["sessions"]] == ["101@g.us", "333@lid"]
    assert "private text" not in str(chats) and chats["sessions"][1]["private"]
    req.method = "GET"
    adapter.connection["me"] = "444@lid"
    assert not (await plugin.api.recent())["sessions"]
    req.method = "POST"
    result = await plugin.api.recent({})
    req.method = "GET"
    monkeypatch.setattr(astrweave.time, "time", lambda: result["expires_at"] + 1)
    assert not (await plugin.api.recent())["code"]
    await plugin.terminate()


@pytest.mark.asyncio
async def test_deleted_and_old_memory_cannot_return_via_search(assistant):
    state, provider, context = assistant
    configure(state, memory=True, context_limit=1)
    await handle_event(
        context, state, incoming("1", "blue marker", parts=[Plain("blue marker")])
    )
    await handle_event(
        context, state, incoming("2", "red marker", parts=[Plain("red marker")])
    )
    await handle_event(
        context,
        state,
        incoming(
            "3", "green marker", session="elsewhere", parts=[Plain("green marker")]
        ),
    )
    await handle_event(
        context, state, incoming("4", "yellow marker", parts=[Plain("yellow marker")])
    )
    state.recall(room_for(incoming()), "2")
    provider.responses.append(
        LLMResponse(
            "assistant",
            "",
            tools_call_name=["astrweave_memory"],
            tools_call_args=[{"query": "marker"}],
            tools_call_ids=["history"],
        )
    )
    await handle_event(context, state, incoming("5"))
    assert "blue marker" in str(provider.calls[-1])
    assert "red marker" not in str(provider.calls[-1])
    assert "green marker" not in str(provider.calls[-1])


@pytest.mark.asyncio
async def test_role_changes_isolate_context_and_abort_pending_delivery(assistant):
    state, provider, context = assistant
    configure(state, memory=True)
    admin = incoming("1", "admin note")
    admin.role = "admin"
    await handle_event(context, state, admin)
    await handle_event(context, state, incoming("2", "member question"))
    assert "admin note" not in str(provider.calls[-1])
    current = incoming("3")
    current.role = "admin"

    async def revoke(**kwargs):
        current.set_extra("_api_key_allow_admin_role", False)
        return LLMResponse("assistant", "stale")

    provider.text_chat = revoke
    await handle_event(context, state, current)
    current.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_throttles_but_direct_mentions_still_work(assistant, monkeypatch):
    from astrbot_plugin_astrweave.astrweave import turn

    state, provider, context = assistant
    configure(state, mode="chat")
    monkeypatch.setattr(
        turn, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": AsyncMock()})
    )
    for index in range(6):
        provider.responses.append(LLMResponse("assistant", "YES"))
        message = incoming(str(index), parts=[Plain("any suggestions?")])
        await handle_event(context, state, message)
        message.send.assert_awaited_once()
    ignored = incoming("7", parts=[Plain("another question")])
    await handle_event(context, state, ignored)
    ignored.send.assert_not_awaited()
    direct = incoming("8")
    await handle_event(context, state, direct)
    direct.send.assert_awaited_once()
    assert len(provider.calls) == 13


@pytest.mark.asyncio
async def test_timeout_rejects_provider_ignoring_cancellation(assistant):
    state, provider, context = assistant
    configure(state)
    # Compress only the test deadline to keep the production minimum intact.
    state.settings.rules[0].timeout_seconds = 0.1

    async def slow(**kwargs):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return LLMResponse("assistant", "expired")

    provider.text_chat = slow
    event = incoming()
    await asyncio.wait_for(handle_event(context, state, event), 2)
    event.send.assert_awaited_once()
    assert "expired" not in str(event.send.await_args)
    assert next(iter(state.jobs.values())).state == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["persona", "mention", "revoked", "again"])
async def test_refresh_only_explicit_requests_once(assistant, change):
    state, provider, context = assistant
    configure(state, mode="chat")
    started = asyncio.Event()
    calls = []

    async def slow(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1 or change == "again":
            started.set()
            await asyncio.Event().wait()
        return LLMResponse("assistant", "current answer")

    provider.text_chat = slow
    event = incoming()
    pending = asyncio.create_task(handle_event(context, state, event))
    await asyncio.wait_for(started.wait(), 2)
    started.clear()
    configure(
        state,
        mode="mention",
        persona_id="" if change == "mention" else "editor",
        deny_users=["reader"] if change == "revoked" else [],
    )
    if change == "again":
        await asyncio.wait_for(started.wait(), 2)
        configure(state, mode="chat", persona_id="")
    await asyncio.wait_for(pending, 2)
    if change in {"again", "revoked"}:
        event.send.assert_not_awaited()
    else:
        event.send.assert_awaited_once()
        assert "current answer" in str(event.send.await_args)
    assert len(calls) == (1 if change == "revoked" else 2)


@pytest.mark.asyncio
async def test_drawing_cannot_be_restarted_after_rule_change(assistant):
    state, provider, context = assistant
    configure(state, drawing=True)
    started = asyncio.Event()

    async def draw(*args):
        started.set()
        await asyncio.Event().wait()

    provider.generate_image = AsyncMock(side_effect=draw)
    event = incoming(text="/draw a cube")
    task = asyncio.create_task(handle_event(context, state, event))
    await asyncio.wait_for(started.wait(), 2)
    configure(state, drawing=True, persona_id="editor")
    await asyncio.wait_for(task, 2)
    provider.generate_image.assert_awaited_once()
    event.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_failure_is_explained_without_leaking_or_repeating(assistant):
    state, provider, context = assistant
    configure(state)
    provider.text_chat = AsyncMock(side_effect=RuntimeError("private detail"))
    event = incoming()
    await handle_event(context, state, event)
    await handle_event(context, state, event)
    event.send.assert_awaited_once()
    assert "private detail" not in str(event.send.await_args)
    assert "try again" in str(event.send.await_args)


@pytest.mark.asyncio
async def test_fragmented_input_includes_only_prior_eligible_room_context(
    assistant, monkeypatch, tmp_path
):
    import time

    from astrbot_plugin_astrweave.astrweave import turn

    state, provider, context = assistant
    configure(state, memory=True)
    for i, word in enumerate(["history", "removed", "future"]):
        previous = incoming(str(i), text=word, sender="other", parts=[Plain(word)])
        previous.message_obj.timestamp = int(time.time()) - ([90, 80, 2][i])
        await handle_event(context, state, previous)
        if i == 1:
            state.recall(room_for(previous), "1")
    monkeypatch.setattr(turn, "JOIN_SECONDS", 0.04)
    first = incoming("a", text="What is")
    file = tmp_path / "image.png"
    import base64

    file.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
    )
    second = incoming(
        "b", text="in this?", parts=[Image.fromFileSystem(file), Plain("in this?")]
    )
    first.message_obj.timestamp = second.message_obj.timestamp = int(time.time()) - 10
    await asyncio.gather(
        handle_event(context, state, first), handle_event(context, state, second)
    )
    assert len(provider.calls) == 1
    assert "What is" in str(provider.calls) and "in this?" in str(provider.calls)
    assert "history" in str(provider.calls)
    assert "data:image/png;base64," in str(provider.calls)
    assert "removed" not in str(provider.calls) and "future" not in str(provider.calls)
    first.send.assert_awaited_once()
    second.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_selected_quote_wins_over_unrelated_image(assistant, tmp_path):
    state, provider, context = assistant
    configure(state, drawing=True)
    selected = tmp_path / "quoted.png"
    incidental = tmp_path / "other.png"
    selected.write_bytes(b"quoted")
    incidental.write_bytes(b"unrelated")
    event = incoming(
        text="/draw edit",
        parts=[
            Reply(
                id="previous", sender_id="bot", chain=[Image.fromFileSystem(selected)]
            ),
            Image.fromFileSystem(incidental),
        ],
    )
    provider.generate_image = AsyncMock(return_value="base64://AA==")
    await handle_event(context, state, event)
    provider.generate_image.assert_awaited_once_with("edit", [str(selected)])
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_after_native_tool_no_retry_on_persona_change(assistant):
    from astrbot.core.agent.tool import FunctionTool

    state, provider, context = assistant
    configure(state, tools=["lookup"])
    manager = context.get_llm_tool_manager()
    started = asyncio.Event()

    async def lookup(event):
        started.set()
        await asyncio.Event().wait()

    handler = AsyncMock(side_effect=lookup)
    manager._check_tool_permission = AsyncMock(return_value=None)
    manager.func_list.append(
        FunctionTool(
            name="lookup",
            description="test",
            parameters={"type": "object", "properties": {}},
            handler=handler,
        )
    )
    provider.responses.append(
        LLMResponse(
            "assistant",
            "",
            tools_call_name=["lookup"],
            tools_call_args=[{}],
            tools_call_ids=["test"],
        )
    )
    event = incoming()
    task = asyncio.create_task(handle_event(context, state, event))
    await asyncio.wait_for(started.wait(), 2)
    configure(state, tools=["lookup"], persona_id="editor")
    await asyncio.wait_for(task, 2)
    handler.assert_awaited_once()
    assert len(provider.calls) == 1
    event.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_regeneration_during_ambiguous_delivery(assistant):
    state, provider, context = assistant
    configure(state)
    started = asyncio.Event()

    async def send(chain):
        started.set()
        await asyncio.Event().wait()

    event = incoming()
    event.send = AsyncMock(side_effect=send)
    task = asyncio.create_task(handle_event(context, state, event))
    await asyncio.wait_for(started.wait(), 2)
    configure(state, persona_id="editor")
    await asyncio.wait_for(task, 2)
    assert len(provider.calls) == 1
    event.send.assert_awaited_once()
    assert next(iter(state.jobs.values())).state == "uncertain"


@pytest.mark.asyncio
async def test_unrelated_edits_recalls_and_stop_do_not_cancel(assistant):
    state, provider, context = assistant
    configure(state)
    start, finish = asyncio.Event(), asyncio.Event()

    async def wait(**kwargs):
        start.set()
        await finish.wait()
        return LLMResponse("assistant", "done")

    provider.text_chat = wait
    message = incoming("q")
    task = asyncio.create_task(handle_event(context, state, message))
    await asyncio.wait_for(start.wait(), 2)
    state.save(state.settings.model_copy(deep=True))
    other = state.settings.model_copy(deep=True)
    other.rules.append(Rule(platform_id="aw_wechat", session_id="other"))
    state.save(other)
    state.recall(room_for(message), "never-used")
    await handle_event(context, state, incoming("stop", "别回了", sender="different"))
    finish.set()
    await asyncio.wait_for(task, 2)
    message.send.assert_awaited_once()
    assert state.buffer and not state.tasks


@pytest.mark.parametrize("persist", [False, True])
def test_message_order_and_derived_recall(assistant, persist):
    import time

    state, _, _ = assistant
    room = room_for(incoming())
    stamp = time.time()
    for mid in ("z", "a"):
        state.append(room, "scope", mid, "user", mid, persist=persist, created=stamp)
    state.append(
        room,
        "scope",
        "z",
        "assistant",
        "answer",
        persist=persist,
        created=stamp,
        inputs=("z", "a"),
    )

    def history():
        return [
            row["content"]
            for row in state.recent(
                room, "scope", 10, persist=persist, before=stamp + 1, inputs=set()
            )
        ]

    assert history() == ["z", "a", "answer"]
    state.recall(room, "a")
    assert history() == ["z"]


@pytest.mark.asyncio
async def test_negative_votes_are_limited(assistant, monkeypatch):
    from astrbot_plugin_astrweave.astrweave import turn

    state, provider, context = assistant
    configure(state, mode="aware")
    monkeypatch.setattr(
        turn, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": AsyncMock()})
    )
    provider.responses.extend(LLMResponse("assistant", "NO") for _ in range(12))
    for i in range(12):
        await handle_event(context, state, incoming(str(i), parts=[Plain("ambient")]))
    assert len(provider.calls) == 6
    assert all(j.state == "skipped" for j in state.jobs.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("withdraw", [False, True])
async def test_fragment_cancel_and_recall(assistant, monkeypatch, withdraw):
    from astrbot_plugin_astrweave.astrweave import turn

    monkeypatch.setattr(turn, "JOIN_SECONDS", 0.15)
    state, provider, context = assistant
    configure(state)
    first, second = incoming("a", "primary"), incoming("b", "must not reach provider")
    first_task = asyncio.create_task(handle_event(context, state, first))
    second_task = asyncio.create_task(handle_event(context, state, second))
    await asyncio.sleep(0)
    room = room_for(first)
    assert len(state.batches[room].events) == 2
    if withdraw:
        state.recall(room, "b")
        await second_task
    else:
        second_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second_task
    await first_task
    assert state.recalled(room, "b") is withdraw
    first.send.assert_awaited_once()
    assert "must not reach provider" not in str(provider.calls)


@pytest.mark.asyncio
async def test_delay_media_until_trigger_and_pass_group_audio(assistant,monkeypatch):
    from astrbot.core.message.components import Record
    from astrbot_plugin_astrweave.astrweave.turn import Turn
    state,_,context=assistant
    configure(state)
    ambient=incoming("ambient",text="chat",parts=[Plain("chat")])
    ambient.load_media=AsyncMock()
    await handle_event(context,state,ambient)
    ambient.load_media.assert_not_awaited()
    event=incoming("record",text="",parts=[At(qq="bot")])
    async def load():
        event.message_obj.message.append(Record(file="sample"))
    event.load_media=load
    monkeypatch.setattr(Record,"convert_to_file_path",AsyncMock(return_value="sample.ogg"))
    answer=AsyncMock(return_value="heard")
    monkeypatch.setattr(Turn,"_answer",answer)
    await handle_event(context,state,event)
    assert answer.await_args.args[-1]==["sample.ogg"]
    assert event.get_extra("_aw_origins")==("record",)
    event.send.assert_awaited_once()

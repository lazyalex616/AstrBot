"""Exercise auth boundaries and transport in isolation."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from astrbot_plugin_astrweave import connections as c
from astrbot_plugin_astrweave import subscription as sub

from extensions.astrbot_plugin_whatsapp_rust.adapter import WhatsAppAdapter


@pytest.mark.asyncio
async def test_begin_and_callback_reject_invalid_identity(tmp_path):
    session = sub.PlanSession(tmp_path)
    first = parse_qs(urlsplit(session.start("owner")["url"]).query)
    second = parse_qs(urlsplit(session.start("owner")["url"]).query)
    assert first["ext_agent_host_id"] == second["ext_agent_host_id"]
    assert first["state"] != second["state"]
    assert second["code_challenge_method"] == ["S256"]
    stale = (
        sub.CALLBACK
        + "?"
        + urlencode({"state": first["state"][0], "code": "fake", "client_id": "local"})
    )
    with pytest.raises(ValueError, match="Invalid state"):
        await session.complete("owner", stale)
    with pytest.raises(ValueError, match="Sign-in expired"):
        await session.complete("other", stale)
    with pytest.raises(ValueError, match="loopback"):
        await session.complete("owner", stale.replace("127.0.0.1", "invalid.test"))
    assert "access_token" not in session.saved()
    rejected = (
        sub.CALLBACK
        + "?"
        + urlencode(
            {
                "state": second["state"][0],
                "code": "ignored",
                "client_id": "local",
                "error": "access_denied",
            }
        )
    )
    with pytest.raises(ValueError, match="denied"):
        await session.complete("owner", rejected)
    assert session.pending is None
    owner_link = session.start("session-A")
    assert session.pending_for("session-B") is None
    assert session.pending_for("session-A") == owner_link


@pytest.mark.asyncio
async def test_verified_plan_requires_token_scope_and_registration(
    tmp_path, monkeypatch
):

    session = sub.PlanSession(tmp_path)
    token = {
        "id_token": "fixture",
        "refresh_token": "next",
        "expires_in": 3600,
        "access_token": "fixture",
    }

    async def exchange(data):
        assert data["client_id"] == "example" and data["code_verifier"]
        return token

    monkeypatch.setattr(session, "exchange", exchange)
    monkeypatch.setattr(
        sub.jwt.PyJWKClient,
        "get_signing_key_from_jwt",
        lambda *args: SimpleNamespace(key=None),
    )
    for granted in [False, True]:
        params = parse_qs(urlsplit(session.start("owner")["url"]).query)
        claims = {"nonce": params["nonce"][0], "sub": "subject"}
        monkeypatch.setattr(
            sub.jwt, "decode", lambda *args, _claims=claims, **kw: _claims
        )
        callback = (
            sub.CALLBACK
            + "?"
            + urlencode(
                {
                    "state": params["state"][0],
                    "client_id": "example",
                    "code": "sample",
                    "scope": sub.SCOPES,
                }
            )
        )
        if granted:
            token["scope"] = sub.SCOPES
            await session.complete("owner", callback)
        else:
            with pytest.raises(ValueError, match="permission"):
                await session.complete("owner", callback)
            assert "access_token" not in session.saved()
    later = parse_qs(urlsplit(session.start("owner")["url"]).query)
    assert later["client_id"] == ["example"] and "agent_name_hint" not in later
    claims["nonce"] = later["nonce"][0]
    callback = (
        sub.CALLBACK + "?" + urlencode({"state": later["state"][0], "code": "sample"})
    )
    monkeypatch.setattr(session, "models", AsyncMock(return_value=["new-model"]))
    before = session.saved()
    token["refresh_token"] = "replacement"
    with pytest.raises(RuntimeError):
        await session.complete(
            "owner", callback, prepare=AsyncMock(side_effect=RuntimeError)
        )
    assert session.saved() == before


@pytest.mark.asyncio
async def test_one_refresh_owner_and_transport(tmp_path, monkeypatch):
    plan = sub.PlanSession(tmp_path)
    plan.persist(
        {"client_id": "local", "expires": time.time(), "refresh_token": "test-refresh"}
    )
    count = 0

    async def refresh(data):
        nonlocal count
        count += 1
        await asyncio.sleep(0)
        return {
            "access_token": "test-only",
            "refresh_token": "next",
            "expires_in": 3600,
        }

    monkeypatch.setattr(plan, "exchange", refresh)
    out = await asyncio.gather(*[plan.access() for _ in range(8)])
    assert count == 1 and out == ["test-only"] * 8
    assert plan.saved()["refresh_token"] == "next"
    monkeypatch.setattr(sub, "plan", plan)
    provider = sub.ChatGPTPlan(
        {
            "id": "trial",
            "model": "fake",
            "type": "astrweave_chatgpt",
            "enable": True,
            "api_base": "https://invalid.test/",
            "modalities": ["text"],
        },
        {},
    )
    assert provider.provider_config["modalities"] == ["text"]
    req = httpx.Request("POST", sub.RESOURCE + "/responses")
    await provider._authorize(req)
    assert req.headers["authorization"] == "Bearer test-only"
    with pytest.raises(RuntimeError):
        await provider._authorize(
            httpx.Request("POST", "https://invalid.test/responses")
        )
    assert provider.get_current_key() != "test-only"
    await provider.client.close()
    before = {**plan.saved(), "expires": 0}
    plan.persist(before)
    monkeypatch.setattr(
        plan, "exchange", AsyncMock(return_value={"scope": "chatgpt.tokens.use.direct"})
    )
    with pytest.raises(ValueError, match="permission"):
        await plan.access()
    assert plan.needs_login and plan.saved() == before


def test_images_require_explicit_capability():
    from astrbot_plugin_astrweave.images import image_generator

    assert image_generator(None) is None
    cfg = {"type": "openai_responses"}
    compatible = SimpleNamespace(
        provider_config=cfg, client=SimpleNamespace(images=object())
    )
    assert image_generator(compatible) is None
    compatible.client.base_url = "https://api.openai.com/v1/"
    assert callable(image_generator(compatible))
    compatible.client.base_url = "https://custom.invalid/v1/"
    cfg["image_model"] = "custom-image"
    assert callable(image_generator(compatible))

    class Provider:
        async def generate_image(self, prompt, image_urls):
            return prompt

    item = Provider()
    assert image_generator(item) == item.generate_image


class SetupFixture:
    """Model the v0.16.0 Onboarding receipts, without starting any process."""

    def __init__(self):
        self.closed = False
        self.notice = {
            "version": 1,
            "acknowledged": False,
            "terms_url": "https://antigravity.google/terms",
        }
        self.report = {"status": "pending"}
        self.providers = []
        self.result = None
        self.action_error = ""
        self.enable_tools = False
        self.owner = None
        self.login = SimpleNamespace(
            state="idle",
            busy=False,
            snapshot=self._login,
            start=self._start,
            submit=self._submit,
        )
        self.job = None
        self.applied = []
        self.usage = {
            "fetched_at": "now",
            "groups": [
                {
                    "name": "Other",
                    "models_shared": ["gemini-flash"],
                    "buckets": [{"remaining_fraction": 0}],
                },
                {
                    "name": "Pro",
                    "models_shared": ["Gemini Pro"],
                    "buckets": [
                        {"remaining_fraction": 0.75},
                        {"remaining_fraction": 0.42, "reset_time": "later"},
                    ],
                },
            ],
        }
        self.quota = SimpleNamespace(snapshot=lambda: self.usage, refresh=AsyncMock())
        self.ack = Mock()

    def _acknowledge_risk(self):
        self.ack()
        self.notice["acknowledged"] = True

    def _login(self, owner):
        own = self.owner == owner
        return {
            "state": self.login.state,
            "busy": self.login.busy,
            "owned": own,
            "ticket": "private-ticket" if own else "",
            "expires_in": 60,
            "url": "https://accounts.google.com/example" if own else "",
        }

    def _start(self, owner):
        self.owner = owner
        self.login.state = "waiting"
        self.login.busy = True
        self.report = {"status": "pending"}

    async def _submit(self, owner, ticket, value):
        assert owner == self.owner and ticket == "private-ticket" and value == "sample"
        self.login.state = "complete"
        self.login.busy = False
        self.report = self.catalog()

    def snapshot(self, owner):
        return {
            "risk_notice": self.notice,
            "login": self._login(owner),
            "report": self.report,
            "providers": self.providers,
            "global_enable_tools": self.enable_tools,
            "busy": self.job is not None and not self.job.done(),
            "csrf": "private-token",
            "result": self.result,
            "action_error": self.action_error,
        }

    def catalog(self):
        return {
            "status": "passed",
            "models": [
                {"id": "unrelated"},
                {"id": "gemini-flash"},
                {"id": "opaque", "name": "Gemini Pro"},
                {
                    "id": "opaque-high",
                    "name": "Gemini Pro (High)",
                    "base_model": "opaque",
                    "effort": "high",
                },
            ],
            "selected_model": "gemini-flash",
            "verified_checks": {"initialize": True, "session_new": True},
        }

    def start_check(self, model):
        async def check():
            self.report = {"status": "blocked", "error_code": "AUTH"}

        self.job = asyncio.create_task(check())

    def start_apply(self, model, effort, use_default, tools_mode):
        assert not use_default and effort == "default"
        self.applied.append((model, tools_mode))

        async def apply():
            self.report = self.catalog()
            self.report["verified_checks"]["model_selection"] = True
            self.report.update(
                selected_model="opaque", resolved_model="opaque", resolved_effort="high"
            )
            self.providers = [
                {
                    "id": "agy_setup_test",
                    "model": "opaque",
                    "thought_level": "high",
                    "effective_tools": tools_mode == "tools",
                    "modalities": ["text", "tool_use"]
                    if tools_mode == "tools"
                    else ["text"],
                    "enabled": True,
                    "runtime_active": True,
                    "config_drifted": False,
                }
            ]
            self.result = {
                "provider_id": "agy_setup_test",
                "model": "opaque",
                "tools_mode": tools_mode,
            }

        self.job = asyncio.create_task(apply())


@pytest.mark.asyncio
async def test_google_login_uses_verified_gemini_catalog(monkeypatch, tmp_path):

    state = SimpleNamespace(
        core_lifecycle=object(), google_path=tmp_path / "selection.json"
    )
    svc = SetupFixture()
    monkeypatch.setattr(c, "_agy", lambda core: svc)
    first = await c.start(c.Start(kind="gemini"), state, "owner")
    assert first["data"]["stage"] == "risk"
    svc.ack.assert_not_called()
    with pytest.raises(c.ApiError):
        await c.start(
            c.Start(kind="gemini", accepted=True, risk_version=2), state, "owner"
        )
    svc.ack.assert_not_called()
    await c.start(c.Start(kind="gemini", accepted=True, risk_version=1), state, "owner")
    await state.google_task
    svc.ack.assert_called_once()
    other = c._google_status(svc, state, "other")
    assert not other["owned"] and "url" not in other
    current = c._google_status(svc, state, "owner")
    assert current["stage"] == "waiting" and "private-" not in str(current)
    payload = c.Finish(kind="gemini", value="sample")
    with pytest.raises(c.ApiError):
        await c.complete(payload, state, "other")
    with pytest.raises(c.ApiError):
        await c.complete(
            payload.model_copy(update={"attempt": "obsolete"}), state, "owner"
        )
    assert svc.login.busy
    payload.attempt = current["attempt"]
    choice = (await c.complete(payload, state, "owner"))["data"]
    assert choice["stage"] == "select" and not svc.applied
    assert [m["id"] for m in choice["models"] if m["pro"]] == ["opaque", "opaque-high"]
    for item in [
        c.Finish(kind="gemini", model="other"),
        c.Finish(kind="gemini", model="opaque-high", tools=True),
        payload,
    ]:
        with pytest.raises(c.ApiError):
            await c.complete(item, state, "owner")
    assert not svc.applied
    svc.enable_tools = True
    await c.complete(
        c.Finish(kind="gemini", model="opaque-high", tools=True), state, "owner"
    )
    await state.google_task
    ready = c._google_status(svc, state, "owner")
    assert ready["state"] == "online" and ready["provider_id"] == "agy_setup_test"
    assert ready["model"] == "opaque-high" and ready["tools"] is True
    assert svc.applied == [("opaque-high", "tools")]
    assert ready["quota"] == {
        "state": "available",
        "remaining_percent": 42,
        "reset_at": "later",
    }
    assert "private-" not in state.google_path.read_text()
    svc.quota.refresh.assert_awaited_once_with(force=False)
    svc.usage["error"] = {"code": "AUTH"}
    assert c._google_status(svc, state, "owner")["stage"] == "expired"
    svc.usage.clear()
    svc.providers[0]["config_drifted"] = True
    assert c._google_status(svc, state, "owner")["state"] != "online"
    svc.report["status"] = "failed"
    with pytest.raises(c.ApiError):
        await c.complete(payload, state, "owner")
    assert len(svc.applied) == 1


@pytest.mark.asyncio
async def test_google_does_not_trust_stale_or_mismatched_provider_receipts():

    svc = SetupFixture()
    svc.notice["acknowledged"] = True
    svc.report = svc.catalog()
    state = SimpleNamespace()
    await c._complete_google(
        c.Finish(kind="gemini", model="gemini-flash"), svc, state, "owner"
    )
    await state.google_task
    assert c._google_status(svc, state, "owner")["stage"] == "failed"
    assert not hasattr(state, "google_selection")
    c._start_google(c.Start(kind="gemini", relogin=True), svc, state, "owner")
    assert c._google_status(svc, state, "owner")["stage"] == "waiting"
    svc.login.busy = False
    svc.login.state = "failed"
    svc.report = {"status": "blocked", "error_code": "TIMEOUT"}
    assert c._google_status(svc, state, "owner")["stage"] == "failed"
    c._start_google(c.Start(kind="gemini"), svc, state, "owner")
    assert not svc.login.busy
    await state.google_task
    assert svc.login.busy  # The new probe explicitly reported AUTH.


@pytest.mark.asyncio
async def test_pairing_reuses_pending_qr_and_reconnects_offline():

    calls = []

    async def reconnect():
        calls.append("reconnect")

    inst = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="aw_whatsapp", name=c.TYPES["whatsapp"]),
        connection={"state": "qr"},
        pairing_state=lambda: inst.connection.copy(),
        reconnect=reconnect,
        process=SimpleNamespace(returncode=None),
    )
    core = SimpleNamespace(
        platform_manager=SimpleNamespace(get_insts=lambda: [inst]),
        astrbot_config={
            "platform": [
                {
                    "id": "aw_whatsapp",
                    "type": c.TYPES["whatsapp"],
                    "enable": True,
                    "astrweave_managed": True,
                }
            ]
        },
    )
    inst.config = core.astrbot_config["platform"][0]
    inst.recovery_lock = asyncio.Lock()
    inst.recover = lambda manager: WhatsAppAdapter.recover(inst, manager)
    state = SimpleNamespace(core_lifecycle=core)
    await c._bot(state, "whatsapp")
    assert not calls
    inst.connection["state"] = "offline"
    await c._bot(state, "whatsapp")
    assert calls == ["reconnect"]


@pytest.mark.asyncio
async def test_google_restart_requires_fresh_exact_probe_and_forbids_cross_session_code(
    tmp_path, monkeypatch
):
    import json

    svc = SetupFixture()
    svc.notice["acknowledged"] = True
    svc.start_apply("opaque-high", "default", False, "chat")
    await svc.job
    selection = {
        "provider_id": "agy_setup_test",
        "catalog_id": "opaque-high",
        "model": "opaque",
        "effort": "high",
        "tools": False,
    }
    (tmp_path / "google-selection.json").write_text(
        json.dumps(selection), encoding="utf-8"
    )
    request = SimpleNamespace(
        username="admin",
        plugin_name="astrbot_plugin_astrweave",
        headers={},
        content_type="application/json",
        session="first",
    )
    svc._login_owner = lambda req: (req.username, req.session)
    monkeypatch.setattr(c, "request", request)
    monkeypatch.setattr(c.StarTools, "get_data_dir", lambda name: tmp_path)
    monkeypatch.setattr(c, "_agy", lambda core: svc)
    monkeypatch.setattr(c, "_wechat", AsyncMock(return_value={"state": "disabled"}))
    routes = {}
    context = SimpleNamespace(
        get_config=lambda: {"dashboard": {"username": "admin"}},
        platform_manager=SimpleNamespace(astrbot_config={}, get_insts=lambda: []),
        provider_manager=SimpleNamespace(
            get_provider_by_id=AsyncMock(return_value=None)
        ),
        register_web_api=lambda path, fn, *_: routes.update(
            {path.rsplit("/", 1)[1]: fn}
        ),
    )
    c.register_connections(context)

    async def read():
        return json.loads((await routes["status"]()).body)["data"]["gemini"]

    status = await read()
    assert status["state"] == "offline" and status["provider_id"] == "agy_setup_test"
    assert status["model"] == "opaque-high"
    checks = []

    def check(model):
        checks.append(model)
        svc.job = asyncio.create_task(asyncio.sleep(0))

    svc.start_check = check
    request.json = AsyncMock(return_value={"kind": "gemini"})
    await routes["start"]()
    for _ in range(10):
        await asyncio.sleep(0)
        if (await read())["state"] == "online":
            break
    assert (await read())["stage"] == "ready" and checks == ["opaque-high"]
    svc.usage["error"] = {"code": "AUTH"}
    assert (await read())["stage"] == "expired"
    request.json = AsyncMock(return_value={"kind": "gemini", "relogin": True})
    await routes["start"]()
    request.session = "second"
    assert (await read())["stage"] == "busy"
    request.json = AsyncMock(return_value={"kind": "gemini", "value": "sample"})
    assert (await routes["complete"]()).status_code == 403
    assert svc.login.state == "waiting"


@pytest.mark.asyncio
async def test_whatsapp_expired_qr_recovery_and_late_receipt():

    rendered = {"state": "error", "reason": "expired"}
    adapter = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="aw_whatsapp", name=c.TYPES["whatsapp"]),
        connection={"state": "qr"},
        pairing_state=lambda: rendered.copy(),
        reconnect=AsyncMock(),
        process=SimpleNamespace(returncode=None),
    )
    config = {
        "id": "aw_whatsapp",
        "type": c.TYPES["whatsapp"],
        "enable": True,
        "astrweave_managed": True,
    }

    adapter.config = config
    adapter.recovery_lock = asyncio.Lock()
    adapter.recover = lambda manager: WhatsAppAdapter.recover(adapter, manager)
    manager = SimpleNamespace(get_insts=lambda: [adapter], reload=AsyncMock())
    state = SimpleNamespace(
        core_lifecycle=SimpleNamespace(
            platform_manager=manager, astrbot_config={"platform": [config]}
        )
    )
    await c._bot(state, "whatsapp")
    adapter.reconnect.assert_awaited_once()
    manager.reload.assert_not_awaited()

    async def late():
        rendered["state"] = "qr"
        raise TimeoutError

    adapter.reconnect.side_effect = late
    await c._bot(state, "whatsapp")
    manager.reload.assert_not_awaited()
    rendered["state"] = "offline"
    adapter.reconnect.side_effect = ConnectionError
    await c._bot(state, "whatsapp")
    manager.reload.assert_awaited_once_with(config)
    adapter.process.returncode = 1
    await c._bot(state, "whatsapp")
    assert manager.reload.await_count == 2
    adapter.process = None
    adapter.status = SimpleNamespace(value="error")
    rendered["state"] = "connecting"
    await c._bot(state, "whatsapp")
    assert manager.reload.await_count == 3


@pytest.mark.asyncio
async def test_other_connectors_remain_independent(monkeypatch):

    instance = Mock(spec=sub.ChatGPTPlan)
    instance.get_model.return_value = "plan-model"
    manager = SimpleNamespace(
        get_provider_by_id=AsyncMock(return_value=instance), providers_config=[]
    )
    state = SimpleNamespace(
        core_lifecycle=SimpleNamespace(
            provider_manager=manager,
            platform_manager=SimpleNamespace(get_insts=lambda: []),
        )
    )
    monkeypatch.setattr(c, "_wechat", AsyncMock(return_value={"state": "online"}))
    monkeypatch.setattr(c, "_agy", lambda core: None)

    async def grant(owner, callback, *, prepare):
        return await prepare(["plan-model"])

    plan = SimpleNamespace(
        needs_login=False,
        pending_for=lambda user: None,
        complete=grant,
        saved=lambda: {
            "access_token": "example",
            "refresh_token": "example",
            "expires": time.time() + 600,
        },
    )
    monkeypatch.setattr(c, "plan", plan)
    register = AsyncMock()
    monkeypatch.setattr(c, "_register", register)
    finish = await c.complete(
        c.Finish(kind="chatgpt", value="callback"), state, "owner"
    )
    assert finish["data"]["model"] == "plan-model"
    register.assert_awaited_once_with(state.core_lifecycle, "chatgpt", "plan-model")
    statuses = (await c.status(state, "owner"))["data"]
    assert statuses["wechat"]["state"] == statuses["chatgpt"]["state"] == "online"
    assert statuses["gemini"]["state"] == "unavailable"
    assert "example" not in str(statuses)
    monkeypatch.setattr(c, "_wechat", AsyncMock(side_effect=TypeError))
    plan.pending_for = lambda user: {"state": "pending", "url": "fixture-link"}
    summary = (await c.status(state, "owner", kind="summary"))["data"]
    assert summary["wechat"]["state"] == "error"
    assert summary["chatgpt"] == {"state": "pending"}
    monkeypatch.setattr(c,"_wechat",AsyncMock(return_value={"state":"error", "reason":"needs_review", "qr":"fixture-qr"}))
    view=(await c.status(state,"owner",kind="summary"))["data"]["wechat"]
    assert view == {"state":"error", "reason":"needs_review"}
    assert (await c.status(state, "owner", kind="chatgpt"))["data"]["chatgpt"][
        "url"
    ] == "fixture-link"


@pytest.mark.asyncio
async def test_retired_model_reopens_catalog_without_switching_account():

    svc = SetupFixture()
    svc.notice["acknowledged"] = True
    state = SimpleNamespace(
        google_selection={
            "provider_id": "saved",
            "model": "retired",
            "catalog_id": "retired",
            "effort": "default",
            "tools": False,
        }
    )
    checked = []

    def check(model=""):
        async def update():
            checked.append(model)
            svc.report = (
                {"status": "blocked", "error_code": "MODEL"} if model else svc.catalog()
            )

        svc.job = asyncio.create_task(update())

    svc.start_check = check
    c._start_google(c.Start(kind="gemini"), svc, state, "owner")
    await state.google_task
    status = c._google_status(svc, state, "owner")
    assert status["stage"] == "select" and status["state"] != "online"
    assert checked == ["retired", ""] and not svc.applied and not svc.login.busy


@pytest.mark.asyncio
async def test_recreate_bot_releases_event_bus(monkeypatch):
    from astrbot.dashboard.services import config_service

    monkeypatch.setattr(config_service, "save_config", Mock())
    core = SimpleNamespace(
        event_bus=SimpleNamespace(stopped_platforms={"aw_whatsapp"}),
        astrbot_config={"platform": []},
        platform_manager=SimpleNamespace(
            get_insts=lambda: [], load_platform=AsyncMock()
        ),
    )
    host = SimpleNamespace(
        services=SimpleNamespace(bots=config_service.BotConfigService(core))
    )
    monkeypatch.setattr(
        c,
        "request",
        SimpleNamespace(_request=SimpleNamespace(app=SimpleNamespace(state=host))),
    )
    await c._bot(SimpleNamespace(core_lifecycle=core), "whatsapp")
    assert not core.event_bus.stopped_platforms
    core.platform_manager.load_platform.assert_awaited_once()


@pytest.mark.asyncio
async def test_detach_reload_chatgpt_and_replace_retired_model(monkeypatch):
    monkeypatch.setattr(sub.registry, "provider_registry", [])
    monkeypatch.setattr(sub.registry, "provider_cls_map", {})
    config = {
        "id": "aw_chatgpt",
        "type": sub.PROVIDER,
        "model": "retired",
        "enable": True,
    }
    inst = Mock(spec=sub.ChatGPTPlan)
    inst.get_model.side_effect = lambda: config["model"]
    manager = SimpleNamespace(
        providers_config=[config],
        reload_lock=asyncio.Lock(),
        inst_map={"aw_chatgpt": inst},
        get_merged_provider_config=lambda cfg: cfg,
        get_provider_by_id=AsyncMock(return_value=inst),
        update_provider=AsyncMock(side_effect=lambda key, cfg: config.update(cfg)),
        load_provider=AsyncMock(),
    )
    manager.terminate_provider = AsyncMock(side_effect=manager.inst_map.pop)
    await sub.attach(manager)
    await c._register(SimpleNamespace(provider_manager=manager), "chatgpt", "active")
    assert config["model"] == "active"
    await sub.detach(manager)
    assert not manager.inst_map and not sub.registry.provider_registry
    await sub.attach(manager)
    manager.load_provider.assert_awaited_once_with(config)
    assert len(sub.registry.provider_registry) == 1


@pytest.mark.asyncio
async def test_native_login_recovery_and_identity(monkeypatch, tmp_path):
    token = tmp_path / "token"
    token.write_text("fixture")
    monkeypatch.setattr(c, "_token_path", lambda: token)
    monkeypatch.setenv("ASTRWEAVE_WECHAT", "1")
    account = {"id": c.ACCOUNT, "authenticated": False, "connection": "offline"}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=account))
    client = httpx.AsyncClient
    monkeypatch.setattr(
        c.httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)
    )
    sessions = SimpleNamespace(
        status=AsyncMock(return_value={"state": "succeeded"}),
        start=AsyncMock(
            return_value={
                "state": "awaiting_scan",
                "qr_available": True,
                "qr_generation": 4,
            }
        ),
        qr=AsyncMock(return_value={"image": "fixture-image"}),
    )
    star = SimpleNamespace(
        activated=True, star_cls=SimpleNamespace(login_sessions=sessions)
    )
    bot = {
        "type": c.TYPES["wechat"],
        "id": "aw_wechat",
        "enable": True,
        "astrweave_managed": True,
        "token_file": str(token),
        "account_id": c.ACCOUNT,
        "server_url": c.WX_URL,
    }
    inst = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="aw_wechat", name=bot["type"])
    )
    state = SimpleNamespace(
        core_lifecycle=SimpleNamespace(
            astrbot_config={"platform": [bot]},
            platform_manager=SimpleNamespace(get_insts=lambda: [inst]),
            star_context=SimpleNamespace(get_registered_star=lambda name: star),
        )
    )
    assert (await c._wechat(state))["state"] == "offline"
    assert (await c._wechat(state, True))["qr"] == "fixture-image"
    sessions.start.assert_awaited_once_with(
        {**bot, "admin_token_file": str(token)}, retry=True
    )
    sessions.status.return_value = {"state": "needs_review"}
    assert (await c._wechat(state, True))["reason"] == "needs_review"
    account["authenticated"] = True
    assert (await c._wechat(state, True))["state"] == "offline"
    sessions.start.assert_awaited_once()
    account["connection"] = "online"
    assert (await c._wechat(state))["state"] == "online"
    bot["account_id"] = "another"
    with pytest.raises(c.ApiError):
        await c._wechat(state, True)


def test_quota_reset_uses_last_blocking_window():
    windows = [
        {"remaining_fraction": 0, "reset_time": stamp}
        for stamp in ("2026-10-01", "2026-10-03")
    ]
    data = {"fetched_at": "now", "groups": [{"name": "gemini", "buckets": windows}]}
    for _ in range(2):
        assert c._quota(data, "gemini", [])["reset_at"] == "2026-10-03"
        windows.reverse()
    windows[0].pop("reset_time")
    assert "reset_at" not in c._quota(data, "gemini", [])


def test_configuration_failure_only_blocks_managed_bots(monkeypatch):
    from astrbot_plugin_astrweave import main

    monkeypatch.setattr(main, "get_assistant", Mock(side_effect=RuntimeError))
    monkeypatch.setattr(main, "room_for", lambda event: event)
    event = SimpleNamespace(platform_id="other", session_id="a", stop_event=Mock())
    handler = main.ManagedConversation()
    assert not handler.filter(event, {})
    event.platform_id = "aw_wechat"
    assert not handler.filter(
        event, {"platform": [{"id": "aw_wechat", "type": "other"}]}
    )
    event.stop_event.assert_not_called()
    assert not handler.filter(event, {})
    event.stop_event.assert_called_once()


def test_failed_grant_replace_removes_temporary_file(monkeypatch, tmp_path):
    session = sub.PlanSession(tmp_path)
    session.persist({"host": "fixture"})
    monkeypatch.setattr(sub.os, "replace", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        session.persist({"host": "other"})
    assert session.saved() == {"host": "fixture"}
    assert list(tmp_path.iterdir()) == [session.path]


@pytest.mark.asyncio
async def test_image_response_uses_verified_format(tmp_path, monkeypatch):
    import base64
    from io import BytesIO
    from pathlib import Path

    from astrbot_plugin_astrweave import images
    from PIL import Image

    monkeypatch.setattr(images, "get_astrbot_temp_path", lambda: tmp_path)
    with pytest.raises(OSError):
        await images.write_image(base64.b64encode(b"invalid image"))
    assert not list(tmp_path.iterdir())
    stream = BytesIO()
    Image.new("RGB", (1, 1)).save(stream, format="JPEG")
    result = Path(await images.write_image(base64.b64encode(stream.getvalue())))
    assert result.suffix == ".jpeg" and result.read_bytes() == stream.getvalue()

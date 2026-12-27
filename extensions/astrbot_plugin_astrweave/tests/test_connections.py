"""Exercise auth boundaries and transport in isolation."""

import asyncio
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from astrbot_plugin_astrweave import subscription as sub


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


@pytest.mark.asyncio
async def test_verified_plan_requires_token_scope_and_registration(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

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
        },
        {},
    )
    req = httpx.Request("POST", sub.RESOURCE + "/responses")
    await provider._authorize(req)
    assert req.headers["authorization"] == "Bearer test-only"
    with pytest.raises(RuntimeError):
        await provider._authorize(
            httpx.Request("POST", "https://invalid.test/responses")
        )
    assert provider.get_current_key() != "test-only"
    await provider.client.close()


def test_images_require_explicit_capability():
    from astrbot_plugin_astrweave.images import image_generator

    assert image_generator(None) is None

    class Provider:
        async def generate_image(self, prompt, image_urls):
            return prompt

    item = Provider()
    assert image_generator(item) == item.generate_image


class SetupFixture:
    """Model the v0.16.0 Onboarding receipts, without starting any process."""

    def __init__(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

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
    from types import SimpleNamespace

    from astrbot_plugin_astrweave import connections as c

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
    from types import SimpleNamespace

    from astrbot_plugin_astrweave import connections as c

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
    assert c._google_status(svc, state, "owner")["stage"] == "expired"
    c._start_google(c.Start(kind="gemini"), svc, state, "owner")
    assert svc.login.busy


@pytest.mark.asyncio
async def test_pairing_reuses_pending_qr_and_reconnects_offline():
    from types import SimpleNamespace

    from astrbot_plugin_astrweave import connections as c

    calls = []

    async def request(op):
        calls.append(op)

    inst = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="aw_whatsapp"),
        connection={"state": "qr"},
        pairing_state=lambda: inst.connection.copy(),
        request=request,
        process=SimpleNamespace(returncode=None),
    )
    core = SimpleNamespace(
        platform_manager=SimpleNamespace(get_insts=lambda: [inst]),
        astrbot_config={
            "platform": [
                {"id": "aw_whatsapp", "type": c.TYPES["whatsapp"], "enable": True}
            ]
        },
    )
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
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from astrbot_plugin_astrweave import connections as c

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
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from astrbot_plugin_astrweave import connections as c

    rendered = {"state": "error", "reason": "expired"}
    adapter = SimpleNamespace(
        meta=lambda: SimpleNamespace(id="aw_whatsapp", name=c.TYPES["whatsapp"]),
        connection={"state": "qr"},
        pairing_state=lambda: rendered.copy(),
        reconnect=AsyncMock(),
        process=SimpleNamespace(returncode=None),
    )
    config = {"id": "aw_whatsapp", "type": c.TYPES["whatsapp"], "enable": True}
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


@pytest.mark.asyncio
async def test_other_connectors_remain_independent(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from astrbot_plugin_astrweave import connections as c

    manager = SimpleNamespace(get_provider_by_id=AsyncMock(return_value=object()))
    state = SimpleNamespace(
        core_lifecycle=SimpleNamespace(
            provider_manager=manager,
            platform_manager=SimpleNamespace(get_insts=lambda: []),
        )
    )
    monkeypatch.setattr(c, "_wechat", AsyncMock(return_value={"state": "online"}))
    monkeypatch.setattr(c, "_agy", lambda core: None)
    plan = SimpleNamespace(
        pending=None,
        complete=AsyncMock(),
        models=AsyncMock(return_value=["plan-model"]),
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


@pytest.mark.asyncio
async def test_retired_model_reopens_catalog_without_switching_account():
    from types import SimpleNamespace

    from astrbot_plugin_astrweave import connections as c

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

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


@pytest.mark.asyncio
async def test_google_login_uses_verified_gemini_catalog(monkeypatch):
    from types import SimpleNamespace

    from astrbot_plugin_astrweave import connections as c

    login = SimpleNamespace(
        state="waiting",
        busy=True,
        task=None,
        snapshot=lambda owner: {"owned": owner == "owner", "ticket": "example"},
    )

    async def submit(owner, ticket, value):
        assert (owner, ticket, value) == ("owner", "example", "sample")
        login.state = "complete"
        login.busy = False

    login.submit = submit
    svc = SimpleNamespace(
        login=login,
        report={
            "status": "passed",
            "models": [{"id": "unrelated"}, {"id": "gemini-fixture"}],
        },
    )
    state = SimpleNamespace(core_lifecycle=object())
    saved = []

    async def register(core, kind, model):
        saved.append((kind, model))

    monkeypatch.setattr(c, "_agy", lambda core: svc)
    monkeypatch.setattr(c, "_register", register)
    payload = c.Finish(kind="gemini", value="sample")
    with pytest.raises(c.ApiError):
        await c.complete(payload, state, "other")
    await c.complete(payload, state, "owner")
    assert saved == [("gemini", "gemini-fixture")]
    svc.report["status"] = "failed"
    with pytest.raises(c.ApiError):
        await c.complete(payload, state, "owner")
    assert len(saved) == 1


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

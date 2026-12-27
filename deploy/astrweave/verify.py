"""In-process registration & authenticated contract checks. Use only in a disposable isolated container."""

import asyncio
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, "/AstrBot")
sys.path.insert(0, "/opt/astrweave")
if (
    os.getenv("ASTRWEAVE_FIXTURE") != "1"
    or Path("/AstrBot/data/cmd_config.json").exists()
):
    raise SystemExit("Requires an empty fixture volume.")


class Loaded(Exception):
    pass


async def stop_before_platforms(self):
    raise Loaded


async def verify():
    import httpx
    import jwt
    from entry import prepare

    # Both first installation and a second boot must leave views discoverable.
    prepare()
    prepare()

    from astrbot.core import LogBroker, astrbot_config, db_helper
    from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
    from astrbot.core.platform.manager import PlatformManager
    from astrbot.dashboard.api.app import create_dashboard_asgi_app

    core = AstrBotCoreLifecycle(LogBroker(), db_helper)
    PlatformManager.initialize = stop_before_platforms
    try:
        await core.initialize()
    except Loaded:
        pass
    names = {star.name for star in core.star_context.get_all_stars() if star.star_cls}
    expected = {
        "astrbot_plugin_" + p
        for p in ("astrweave", "whatsapp_rust", "wechat_native", "antigravity_acp")
    }
    print("active", sorted(names & expected))
    assert expected <= names, sorted(expected - names)
    secret = secrets.token_urlsafe(36)
    astrbot_config["dashboard"]["jwt_secret"] = secret
    app = create_dashboard_asgi_app(
        core_lifecycle=core, db=db_helper, jwt_secret=secret
    )
    base = "/api/v1/plugins/extensions/astrbot_plugin_astrweave/"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://fixture.test"
    ) as client:
        path = base + "assistant"
        assert (await client.get(path)).status_code == 401
        client.headers["Authorization"] = "Bearer " + jwt.encode(
            {"username": astrbot_config["dashboard"]["username"]},
            secret,
            algorithm="HS256",
        )
        result = await client.get(path)
        print("rules", result.status_code, result.json().get("status"))
        view = result.json()["data"]
        assert view["enabled"] is False and all(not r["enabled"] for r in view["rules"])
        saved = await client.post(
            path, json={k: view[k] for k in ("revision", "enabled", "rules")}
        )
        assert saved.status_code == 200, saved.status_code
        tune = {
            "revision": view["revision"] + 1,
            "platform_id": "aw_wechat",
            "session_id": "*",
            "instructions": "Use a concise tone.",
        }
        assert (await client.post(path + "/tune", json=tune)).status_code == 200
        assert (await client.post(path + "/tune", json=tune)).status_code == 409
        rule = {"platform_id": "demo", "session_id": "room", "mode": "mention"}
        preview = await client.post(
            path + "/preview", json={"rule": rule, "text": "Hello", "mentioned": True}
        )
        assert preview.json()["data"]["direct"]
        result = await client.get(base + "connect/status")
        print("connectors", result.status_code, result.json().get("status"))
        assert set(result.json()["data"]) == {"chatgpt", "wechat", "gemini", "whatsapp"}
        google = result.json()["data"]["gemini"]
        assert google.get("stage") == "risk" and google["acknowledged"] is False
        assert not {"ticket", "csrf", "url"}.intersection(google)
        page = await client.get(
            "/api/v1/plugins/astrbot_plugin_astrweave/views/assistant"
        )
        config = page.json()["data"]
        assert "content_path" in config, list(config)
        index = await client.get(config["content_path"])
        assert index.status_code == 200 and "assistant.js" in index.text
        for asset in ("assistant.js", "index.css"):
            result = await client.get(config["content_path"].split("?")[0] + asset)
            assert result.status_code == 200 and len(result.content) > 10000
        print("plugin bridge ok")
        from data.plugins.astrbot_plugin_astrweave import connections

        instances = []

        def capture(name, inst):
            instances.append(inst.meta().name)

        core.platform_manager._start_platform_task = capture
        from types import SimpleNamespace

        state = SimpleNamespace(
            core_lifecycle=core,
            services=SimpleNamespace(bots=connections.BotConfigService(core)),
        )
        await connections._bot(state, "wechat")
        core.event_bus.stopped_platforms.add("aw_whatsapp")
        result = await client.post(base + "connect/start", json={"kind": "whatsapp"})
        assert result.status_code == 200, result.status_code
        assert "aw_whatsapp" not in core.event_bus.stopped_platforms
        assert (await client.get(path + "/jobs")).json()["data"] == {"jobs": []}
        assert {b["id"] for b in core.astrbot_config["platform"]} >= {
            "aw_wechat",
            "aw_whatsapp",
        }
        assert set(instances) == {"wechat_native", "astrweave_whatsapp"}, instances
        device = await client.get(
            "/api/v1/plugins/astrbot_plugin_whatsapp_rust/views/devices"
        )
        device_index = await client.get(device.json()["data"]["content_path"])
        assert device_index.status_code == 200 and "devices.js" in device_index.text
        assert (
            await client.get(
                "/api/v1/plugins/extensions/astrbot_plugin_whatsapp_rust/status"
            )
        ).status_code == 200
        assert (
            await client.post(path + "/jobs/missing/cancel", json={})
        ).status_code == 404
        await connections._register(core, "chatgpt", "chatgpt-fixture")
        # Simulate only the external model catalog and network quota response.
        # Keep the real ACP plugin, provider registration and HTTP flow intact.
        from unittest.mock import AsyncMock, Mock

        svc = connections._agy(core)
        if svc.busy:
            await asyncio.shield(svc.job)
        svc.report = {"status": "pending", "stage": "discovery"}
        svc.action_error = ""
        svc.report_identity = None

        async def model_report(model="", effort="default", **kwargs):
            svc.report = {
                "status": "passed",
                "models": [{"id": "fixture-pro", "name": "Gemini Pro Fixture"}],
                "verified_checks": {
                    "initialize": True,
                    "session_new": True,
                    "model_selection": bool(model),
                },
                "selected_model": model,
                "resolved_model": model,
                "resolved_effort": effort,
            }
            return svc.report

        svc._check = model_report
        svc.login.start = Mock(side_effect=AssertionError("Unexpected external login"))
        svc.quota.refresh = AsyncMock()
        response = await client.post(
            base + "connect/start",
            json={
                "kind": "gemini",
                "accepted": True,
                "risk_version": google["risk_version"],
            },
        )
        assert response.status_code == 200, response.status_code

        async def wait_stage(stage):
            for _ in range(100):
                status = (await client.get(base + "connect/status")).json()["data"][
                    "gemini"
                ]
                if status.get("stage") == stage:
                    return status
                if status.get("stage") == "failed":
                    break
                await asyncio.sleep(0.03)
            raise AssertionError((stage, status.get("stage"), svc.action_error))

        offer = await wait_stage("select")
        assert offer["models"][0]["pro"]
        response = await client.post(
            base + "connect/complete",
            json={"kind": "gemini", "model": "fixture-pro", "tools": False},
        )
        assert response.status_code == 200, response.status_code
        verified = await wait_stage("ready")
        svc.login.start.assert_not_called()
        catalog = (await client.get(path)).json()["data"]["providers"]
        assert set(catalog) >= {"aw_chatgpt", verified["provider_id"]}
        print("provider and bot registrations ok")
        wa = core.star_context.get_platform_inst("aw_whatsapp")
        wa._set_connection({"state": "online", "me": "123@lid", "generation": 1})
        qr = (await client.post(path + "/recent", json={})).json()["data"]
        assert qr["code"].startswith("AW-") and not qr["sessions"]
        await wa.incoming(
            {
                "chat": "774@g.us",
                "sender": "445@lid",
                "message_id": "sample",
                "text": qr["code"],
                "generation": 1,
            }
        )
        event = wa._event_queue.get_nowait()
        assistant = core.star_context.get_registered_star(
            "astrbot_plugin_astrweave"
        ).star_cls
        await assistant.route(event)
        matches = (await client.get(path + "/recent")).json()["data"]["sessions"]
        assert [m["session_id"] for m in matches] == ["774@g.us"]
        assert event.is_stopped()
        from astrbot.dashboard.services.api_key_service import ApiKeyService

        client.headers.clear()
        probe = secrets.token_urlsafe(48)
        await db_helper.create_api_key(
            name="isolated",
            key_hash=ApiKeyService.hash_key(probe),
            key_prefix=probe[:7],
            scopes=["plugin"],
            created_by="fixture",
        )
        client.headers["X-API-Key"] = probe
        assert (await client.get(path)).status_code == 200
        for endpoint in (base + "connect/status", path + "/recent"):
            assert (await client.get(endpoint)).status_code == 403
        assert (await client.post(path + "/recent", json={})).status_code == 403
        assert (await client.post(path + "/memory/clear", json={})).status_code == 403
        print("scope and session match ok")
        previous = await core.provider_manager.get_provider_by_id("aw_chatgpt")
        success, _ = await core.plugin_manager.reload("astrbot_plugin_astrweave")
        assert success
        restored = await core.provider_manager.get_provider_by_id("aw_chatgpt")
        assert (
            restored
            and previous is not restored
            and restored.get_model() == "chatgpt-fixture"
        )
        assert (await client.get(path)).status_code == 200
        print("assistant reload and provider restore ok")
    await db_helper.engine.dispose()


asyncio.run(verify())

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
        assert result.json()["data"]["gemini"]["state"] != "unavailable"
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
        for kind in ("wechat", "whatsapp"):
            await connections._bot(state, kind)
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
        for kind in ("chatgpt", "gemini"):
            await connections._register(core, kind, kind + "-fixture")
        catalog = (await client.get(path)).json()["data"]["providers"]
        assert set(catalog) >= {"aw_chatgpt", "aw_gemini"}
        print("provider and bot registrations ok")
    await db_helper.engine.dispose()


asyncio.run(verify())

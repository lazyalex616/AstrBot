"""Independent linked-device platform for AstrBot."""

import asyncio
import os

from astrbot.api import star
from astrbot.api.web import error_response, json_response, request
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from .adapter import WhatsAppAdapter


class Main(star.Star):
    def __init__(self, context):
        super().__init__(context)
        context.register_web_api(
            "/astrbot_plugin_whatsapp_rust/status",
            self.pairing,
            ["GET", "POST"],
            "Linked device status",
        )

    async def pairing(self):
        user = request.username
        if (
            os.getenv("DEMO_MODE", "").lower() in {"true", "1", "t"}
            or not user
            or request.plugin_name != "astrbot_plugin_whatsapp_rust"
            or request.headers.get("sec-fetch-site") == "cross-site"
            or user.startswith(API_KEY_USERNAME_PREFIX)
            or user != self.context.get_config()["dashboard"]["username"]
        ):
            return error_response("Dashboard sign-in required", status_code=403)
        adapters = {
            inst.meta().id: inst
            for inst in self.context.platform_manager.get_insts()
            if isinstance(inst, WhatsAppAdapter)
        }
        if request.method == "POST":
            if (request.content_type or "").split(";")[
                0
            ].strip().lower() != "application/json":
                return error_response("JSON required", status_code=415)
            body = await request.json()
            device_id = body.get("id") if isinstance(body, dict) else None
            if not isinstance(device_id, str) or device_id not in adapters:
                return error_response("Unknown instance", status_code=404)
            instance = adapters[device_id]
            try:
                async with asyncio.timeout(12):
                    if (
                        not instance.process or instance.process.returncode is not None
                    ) and instance.connection["state"] in {
                        "offline",
                        "error",
                        "unavailable",
                    }:
                        await self.context.platform_manager.reload(instance.config)
                        return json_response(
                            {"status": "ok", "data": {}},
                            headers={"Cache-Control": "no-store"},
                        )
                    await instance.reconnect()
            except (RuntimeError, OSError, TimeoutError):
                return error_response(
                    "Refresh and check the device status.", status_code=503
                )
        states = {name: inst.pairing_state() for name, inst in adapters.items()}
        return json_response(
            {"status": "ok", "data": states}, headers={"Cache-Control": "no-store"}
        )

    async def terminate(self):
        self.context.registered_web_apis[:] = [
            api
            for api in self.context.registered_web_apis
            if api[0] != "/astrbot_plugin_whatsapp_rust/status"
        ]

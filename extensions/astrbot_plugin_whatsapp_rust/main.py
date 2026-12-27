"""Independent linked-device platform for AstrBot."""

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
            ["GET"],
            "Linked device status",
        )

    async def pairing(self):
        user = request.username
        if (
            os.getenv("DEMO_MODE", "").lower() in {"true", "1", "t"}
            or not user
            or request.plugin_name != "astrbot_plugin_whatsapp_rust"
            or user.startswith(API_KEY_USERNAME_PREFIX)
            or user != self.context.get_config()["dashboard"]["username"]
        ):
            return error_response("Dashboard sign-in required", status_code=403)
        states = {
            inst.meta().id: inst.pairing_state()
            for inst in self.context.platform_manager.get_insts()
            if isinstance(inst, WhatsAppAdapter)
        }
        return json_response(
            {"status": "ok", "data": states}, headers={"Cache-Control": "no-store"}
        )

    async def terminate(self):
        self.context.registered_web_apis[:] = [
            api
            for api in self.context.registered_web_apis
            if api[0] != "/astrbot_plugin_whatsapp_rust/status"
        ]

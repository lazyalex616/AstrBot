"""Owner-only pairing flows. Never include grants or raw upstream errors in replies."""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field, SecretStr

from astrbot.api.web import error_response, json_response, request
from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX
from astrbot.dashboard.responses import ApiError, ok
from astrbot.dashboard.services.config_service import BotConfigService

from .subscription import plan

mutex = asyncio.Lock()
WX_URL = "http://127.0.0.1:6174/v1/"
ACCOUNT = "astrweave"
PRE = "/accounts/" + ACCOUNT
TYPES = {"wechat": "wechat_native", "whatsapp": "astrweave_whatsapp"}


class Start(BaseModel):
    kind: Literal["wechat", "whatsapp", "chatgpt", "gemini"]


class Finish(BaseModel):
    kind: Literal["chatgpt", "gemini"]
    value: SecretStr = Field(min_length=1, max_length=16384)


def _png(raw):
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def _wa(core):
    for inst in core.platform_manager.get_insts():
        if inst.meta().id == "aw_whatsapp" and inst.meta().name == TYPES["whatsapp"]:
            info = inst.pairing_state()
            if info.get("state") == "logged_out":
                info = {"state": "offline"}
            return info
    return {
        "state": "disabled" if shutil.which("astrweave-whatsapp") else "unavailable"
    }


def _token_path():
    return Path(get_astrbot_data_path()) / "astrweave" / "private" / "wechat-token"


async def _wechat(state, start=False):
    path = _token_path()
    if not path.is_file():
        return {"state": "unavailable"}
    token = path.read_text().strip()
    async with httpx.AsyncClient(
        base_url=WX_URL,
        headers={"Authorization": "Bearer " + token},
        timeout=8,
        trust_env=False,
        follow_redirects=False,
    ) as http:
        account = await http.get(PRE)
        if account.status_code == 404:
            if not start:
                return {"state": "disabled"}
            account = await http.post("accounts", json={"id": ACCOUNT})
        account.raise_for_status()
        info = account.json()
        if info.get("id") != ACCOUNT:
            raise ValueError("Account mismatch")
        if info.get("authenticated") and info.get("connection") == "online":
            state.wx_op = None
            return {"state": "online"}
        op = getattr(state, "wx_op", None)
        if not op:
            if not start:
                return {"state": "offline"}
            response = await http.post(
                PRE + "/auth/login",
                headers={"Idempotency-Key": uuid.uuid4().hex},
                json={
                    "strategy": "auto",
                    "allowQr": True,
                    "forceQr": False,
                    "timeoutSeconds": 900,
                    "qrRefresh": {"mode": "auto", "maxRefreshes": 3},
                },
            )
        else:
            response = await http.get(PRE + "/operations/" + quote(op, safe=""))
        if response.status_code == 404:
            state.wx_op = None
            return {"state": "offline"}
        response.raise_for_status()
        task = response.json()
        if (
            task.get("accountId") != ACCOUNT
            or task.get("kind") != "login"
            or (op and op != task["id"])
        ):
            raise ValueError("Operation mismatch")
        state.wx_op = task["id"]
        if task["state"] in {
            "failed",
            "rejected",
            "expired",
            "cancelled",
            "needs_review",
            "needs_login",
        }:
            state.wx_op = None
            return {"state": "error"}
        result = task.get("result") or {}
        if result.get("qrAvailable"):
            qr = await http.get(
                PRE + "/operations/" + quote(task["id"], safe="") + "/qr",
                params={"generation": int(result["qrGeneration"])},
            )
            qr.raise_for_status()
            if (
                qr.content.startswith(b"\x89PNG\r\n\x1a\n")
                and len(qr.content) < 1048576
            ):
                return {"state": "qr", "qr": _png(qr.content)}
        return {"state": "connecting"}


def _agy(core):
    star = core.star_context.get_registered_star("astrbot_plugin_antigravity_acp")
    return getattr(getattr(star, "star_cls", None), "setup_service", None)


async def _register(core, kind, model):
    manager = core.provider_manager
    name = "aw_" + kind
    provider = "agy_acp" if kind == "gemini" else "astrweave_chatgpt"
    existing = next((v for v in manager.providers_config if v.get("id") == name), None)
    if existing and existing["type"] != provider:
        raise ApiError("Provider ID already in use", 409)
    config = {
        "id": name,
        "type": provider,
        "provider": provider,
        "model": model,
        "enable": True,
        "provider_type": "chat_completion",
        "key": [""],
        "modalities": ["text", "image"],
    }
    if kind == "gemini":
        config["custom_extra_body"] = {
            "agy_tools_mode": "chat",
            "agy_thought_level": "default",
        }
    if not existing:
        await manager.create_provider(config)
    elif not existing.get("enable"):
        await manager.update_provider(name, {**existing, "enable": True})
    if not await manager.get_provider_by_id(name):
        raise ApiError("Provider not loaded. Check the plugin status.", 503)


async def _bot(state, kind):
    core = state.core_lifecycle
    name = "aw_" + kind
    existing = next(
        (b for b in core.astrbot_config["platform"] if b["id"] == name), None
    )
    if existing and existing["type"] != TYPES[kind]:
        raise ApiError("Bot ID already in use", 409)
    if not existing:
        config = {
            "id": name,
            "type": TYPES[kind],
            "enable": True,
            "astrweave_managed": True,
        }
        if kind == "wechat":
            config.update(
                server_url=WX_URL.rstrip("/"),
                token_file=str(_token_path()),
                admin_token_file="",
                account_id=ACCOUNT,
                group_reply_mode="all",
                group_reply_style="quote",
                unique_session=False,
                enable_media=True,
                enable_attachments=True,
                enable_location=True,
            )
        await state.services.bots.create_bot(config)
    elif not existing.get("enable"):
        await state.services.bots.set_bot_enabled(name, True)
    elif not any(i.meta().id == name for i in core.platform_manager.get_insts()):
        await core.platform_manager.reload(existing)
    elif kind == "whatsapp":
        instance = next(
            i for i in core.platform_manager.get_insts() if i.meta().id == name
        )
        if instance.connection.get("state") in {"offline", "error", "logged_out"}:
            if not instance.process or instance.process.returncode is not None:
                await core.platform_manager.reload(existing)
            else:
                await instance.request("reconnect")


async def status(state, user):
    core = state.core_lifecycle
    out = {"whatsapp": _wa(core)}
    try:
        out["wechat"] = await _wechat(state)
    except (OSError, ValueError, httpx.HTTPError, KeyError):
        out["wechat"] = {"state": "offline"}
    for kind in ("chatgpt", "gemini"):
        inst = await core.provider_manager.get_provider_by_id("aw_" + kind)
        out[kind] = {"state": "online" if inst else "disabled"}
    if out["chatgpt"]["state"] == "online" and not plan.saved().get("refresh_token"):
        out["chatgpt"] = {"state": "offline"}
    if plan.pending and plan.pending[0] == user and plan.pending[1] > time.monotonic():
        out["chatgpt"] = {"state": "pending"}
    svc = _agy(core)
    if not svc or not shutil.which("agy"):
        out["gemini"] = {"state": "unavailable"}
    elif svc.login.busy:
        out["gemini"] = {"state": "pending", "url": svc.login.snapshot(user)["url"]}
    elif svc.login.state in {"failed", "cancelled"}:
        out["gemini"] = {"state": "error"}
    elif svc.login.state == "complete" and out["gemini"]["state"] != "online":
        out["gemini"] = {"state": "pending"}
    return ok(out)


async def start(payload, state, user):
    core = state.core_lifecycle
    kind = payload.kind
    try:
        async with mutex:
            if kind == "chatgpt":
                return ok(plan.start(user))
            if kind == "gemini":
                svc = _agy(core)
                if not svc or not shutil.which("agy"):
                    raise ApiError(
                        "Antigravity ACP plugin or official CLI unavailable", 503
                    )
                if not svc.login.busy:
                    svc.login.start(user)
                for _ in range(40):
                    snap = svc.login.snapshot(user)
                    if snap["url"] or not snap["busy"]:
                        break
                    await asyncio.sleep(0.25)
                if not snap["owned"] or not snap["busy"]:
                    raise ApiError("Unable to start official sign-in", 409)
                return ok({"state": "pending", "url": snap["url"]})
            if kind == "wechat":
                if not core.star_context.get_registered_star(
                    "astrbot_plugin_wechat_native"
                ):
                    raise ApiError("WeChat Native plugin unavailable", 503)
                info = await _wechat(state, True)
                if info["state"] not in {"error", "unavailable"}:
                    await _bot(state, kind)
                return ok(info)
            if not shutil.which("astrweave-whatsapp"):
                raise ApiError("WhatsApp binary missing", 503)
            await _bot(state, kind)
            return ok(_wa(core))
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - third-party runtime diagnostics may contain grants
        logger.warning("Connector %s could not start (%s)", kind, type(exc).__name__)
        raise ApiError("Could not start connector. Check its runtime.", 502) from None


async def complete(payload, state, user):
    core = state.core_lifecycle
    value = payload.value.get_secret_value().strip()
    try:
        async with mutex:
            if payload.kind == "chatgpt":
                await plan.complete(user, value)
                models = await plan.models()
                if not models:
                    raise ApiError("The plan has no eligible models", 403)
                model = models[0]
            else:
                svc = _agy(core)
                if not svc:
                    raise ApiError("Antigravity plugin unavailable", 503)
                login = svc.login
                snap = login.snapshot(user)
                if not snap["owned"]:
                    raise ApiError("Sign-in owned by a different user", 403)
                if login.state == "waiting":
                    await login.submit(user, snap["ticket"], value)
                if login.task and login.busy:
                    await asyncio.wait_for(asyncio.shield(login.task), timeout=80)
                if login.state != "complete" or svc.report.get("status") != "passed":
                    raise ApiError("Google sign-in or ACP verification incomplete", 409)
                models = [
                    row["id"] for row in svc.report.get("models", []) if row.get("id")
                ]
                model = svc.report.get("selected_model")
                if model not in models or "gemini" not in model.lower():
                    model = next((m for m in models if "gemini" in m.lower()), None)
                if not model:
                    raise ApiError(
                        "No Gemini model advertised by the signed-in account", 409
                    )
            await _register(core, payload.kind, model)
            return ok({"state": "online", "model": model})
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - third-party runtime diagnostics may contain grants
        logger.warning("Sign-in did not complete (%s)", type(exc).__name__)
        raise ApiError(
            "Authorization incomplete. Check the callback or restart sign-in.", 400
        ) from None


def register_connections(context):
    """Expose pairing only through the authenticated dashboard bridge."""
    core = SimpleNamespace(
        star_context=context,
        platform_manager=context.platform_manager,
        provider_manager=context.provider_manager,
        astrbot_config=context.platform_manager.astrbot_config,
    )
    state = SimpleNamespace(
        core_lifecycle=core, services=SimpleNamespace(bots=BotConfigService(core))
    )
    headers = {"Cache-Control": "no-store, private"}

    def handle(action, schema):
        async def route():
            user = request.username
            owner = context.get_config().get("dashboard", {}).get("username")
            if (
                os.getenv("DEMO_MODE", "").strip().lower() in {"true", "1", "t"}
                or not user
                or user != owner
                or user.startswith(API_KEY_USERNAME_PREFIX)
                or request.plugin_name != "astrbot_plugin_astrweave"
                or request.headers.get("sec-fetch-site") == "cross-site"
            ):
                return error_response(
                    "Dashboard sign-in required", status_code=403, headers=headers
                )
            try:
                if schema:
                    if (request.content_type or "").split(";")[
                        0
                    ].lower() != "application/json":
                        return error_response(
                            "JSON body required", status_code=415, headers=headers
                        )
                    payload = schema.model_validate(await request.json())
                    result = await action(payload, state, user)
                else:
                    result = await action(state, user)
                return json_response(result, headers=headers)
            except ApiError as error:
                return error_response(
                    error.message, status_code=error.status_code, headers=headers
                )
            except ValueError:
                return error_response(
                    "Invalid request or connector state",
                    status_code=400,
                    headers=headers,
                )

        return route

    for name, action, schema in (
        ("status", status, None),
        ("start", start, Start),
        ("complete", complete, Finish),
    ):
        context.register_web_api(
            "/astrbot_plugin_astrweave/connect/" + name,
            handle(action, schema),
            ["POST" if schema else "GET"],
            "Manage personal connectors",
        )

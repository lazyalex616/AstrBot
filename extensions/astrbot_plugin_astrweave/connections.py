"""Owner-only pairing flows. Never include grants or raw upstream errors in replies."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from astrbot.api.star import StarTools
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
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["wechat", "whatsapp", "chatgpt", "gemini"]
    risk_version: int | None = None
    accepted: bool = False
    relogin: bool = False


class Finish(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["chatgpt", "gemini"]
    value: SecretStr | None = Field(default=None, min_length=1, max_length=16384)
    model: str | None = Field(default=None, min_length=1, max_length=1024)
    tools: bool = False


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
    if kind != "chatgpt":
        raise ApiError("Use the native ACP setup service for Gemini.", 409)
    provider = "astrweave_chatgpt"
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
        if getattr(instance.meta(), "name", TYPES[kind]) != TYPES[kind]:
            raise ApiError("Bot instance type mismatch", 409)
        current = instance.pairing_state()
        if current.get("state") == "connecting" and not instance.process:
            return
        if not instance.process or instance.process.returncode is not None:
            await core.platform_manager.reload(existing)
        elif current.get("state") in {"offline", "error", "logged_out", "unavailable"}:
            try:
                reconnect = getattr(instance, "reconnect", None)
                operation = (
                    reconnect()
                    if callable(reconnect)
                    else instance.request("reconnect")
                )
                await asyncio.wait_for(operation, timeout=12)
            except (OSError, RuntimeError, TimeoutError):
                # A late acknowledgement can race with a fresh QR or a login.
                if instance not in core.platform_manager.get_insts():
                    return
                after = instance.pairing_state()
                if after.get("state") in {
                    "offline",
                    "error",
                    "logged_out",
                    "unavailable",
                }:
                    await core.platform_manager.reload(existing)


def _catalog(report):
    """Keep exact IDs, including opaque IDs whose published name identifies Gemini."""
    rows = []
    for item in report.get("models", []):
        identifier = item.get("id")
        if (
            not isinstance(identifier, str)
            or not identifier
            or len(identifier) > 1024
            or not identifier.isprintable()
        ):
            continue
        label = item.get("name") or identifier
        if not isinstance(label, str) or not label.isprintable():
            continue
        text = (identifier + " " + label).lower()
        if "gemini" not in text:
            continue
        rows.append(
            {
                "id": identifier,
                "label": label[:200],
                "pro": bool(re.search(r"(?<![a-z])pro(?![a-z])", text)),
            }
        )
    return rows


def _quota(data, model, names):
    """Choose only a quota group explicitly covering the selected model."""
    code = (data.get("error") or {}).get("code")
    if code == "AUTH":
        return {"state": "expired"}
    if code or not data.get("fetched_at"):
        return {"state": "unavailable"}
    if data.get("stale"):
        return {"state": "stale"}
    keys = {v.casefold() for v in [model, *names] if v}
    matched = []
    for group in data.get("groups", []):
        shared = [group.get("name", ""), *group.get("models_shared", [])]
        if any(name.casefold() in keys for name in shared):
            matched.extend(group.get("buckets", []))
    if not matched:
        return {"state": "unavailable"}
    window = min(matched, key=lambda b: b["remaining_fraction"])
    fraction = window["remaining_fraction"]
    quota = {
        "state": "exhausted" if fraction == 0 else "available",
        "remaining_percent": round(fraction * 100, 2),
    }
    if window.get("reset_time"):
        quota["reset_at"] = window["reset_time"]
    return quota


def _verified(report, selection, providers):
    """Require a confirmed ACP selection, exact effort and an active host instance."""
    checks = report.get("verified_checks", {})
    if (
        not selection
        or report.get("status") != "passed"
        or not all(
            checks.get(name) is True
            for name in ("initialize", "session_new", "model_selection")
        )
    ):
        return False
    model = selection["model"]
    if report.get("resolved_model") != model or report.get("selected_model") != model:
        return False
    if report.get("resolved_effort", "default") != selection["effort"]:
        return False
    if selection["catalog_id"] not in {row["id"] for row in _catalog(report)}:
        return False
    return any(
        row["id"] == selection["provider_id"]
        and row["model"] == model
        and row.get("thought_level") == selection["effort"]
        and row.get("effective_tools") is selection["tools"]
        and ("tool_use" in row.get("modalities", [])) is selection["tools"]
        and row.get("runtime_active")
        and row.get("enabled")
        and not row.get("config_drifted", True)
        for row in providers
    )


def _google_status(svc, state, owner):
    """Project AGY's redacted snapshot. Never expose its login ticket or CSRF."""
    if not svc or svc.closed:
        return {"state": "unavailable", "stage": "failed", "owned": False}
    snapshot = svc.snapshot(owner)
    notice = snapshot["risk_notice"]
    report = snapshot["report"]
    login = snapshot["login"]
    selection = getattr(state, "google_selection", None)
    result = {
        "owned": True,
        "risk_version": notice["version"],
        "terms_url": notice["terms_url"],
        "acknowledged": notice["acknowledged"],
        "tools_available": snapshot["global_enable_tools"],
        "quota": {"state": "unavailable"},
    }
    if selection:
        result.update(
            provider_id=selection["provider_id"],
            model=selection["catalog_id"],
            tools=selection["tools"],
        )
    if not notice["acknowledged"]:
        return dict(result, state="disabled", stage="risk")
    if login["busy"]:
        if not login["owned"]:
            return dict(result, state="pending", stage="busy", owned=False)
        if login["state"] == "waiting":
            if login["expires_in"] <= 0:
                return dict(result, state="offline", stage="expired")
            if login["url"].startswith("https://accounts.google.com/"):
                return dict(result, state="pending", stage="waiting", url=login["url"])
        return dict(result, state="pending", stage="login")
    operation = getattr(state, "google_task", None)
    if snapshot["busy"] or (operation and not operation.done()):
        if getattr(state, "google_owner", owner) != owner:
            return dict(result, state="pending", stage="busy", owned=False)
        return dict(result, state="pending", stage="checking")
    issue = getattr(state, "google_error", None)
    if issue or snapshot["action_error"]:
        return dict(result, state="error", stage="failed")
    if report.get("status") != "passed":
        code = report.get("error_code") or login.get("error_code")
        if code in {"COMMAND_NOT_FOUND", "NOT_INSTALLED", "UNSUPPORTED"}:
            return dict(result, state="unavailable", stage="failed")
        if (
            code in {"AUTH", "LOGIN_EXPIRED", "TIMEOUT"}
            or login["state"] == "cancelled"
        ):
            return dict(result, state="offline", stage="expired")
        if code or login["state"] == "failed":
            return dict(result, state="error", stage="failed")
        return dict(result, state="offline" if selection else "disabled", stage="login")
    models = _catalog(report)
    if not models:
        return dict(result, state="error", stage="failed")
    result["models"] = models
    if not _verified(report, selection, snapshot["providers"]):
        return dict(result, state="pending", stage="select")
    data = svc.quota.snapshot()
    names = [
        m["label"]
        for m in models
        if m["id"] in {selection["model"], selection["catalog_id"]}
    ]
    result["quota"] = _quota(data, selection["model"], names)
    if result["quota"]["state"] == "expired":
        return dict(result, state="offline", stage="expired")
    if (data.get("error") or {}).get("code") in {
        "POLICY",
        "REGION",
        "ENV_CHANGED",
        "CLI_CHANGED",
    }:
        return dict(result, state="error", stage="failed")
    # Only the provider reference survives a restart. Never upgrade a cached
    # instance or a previous login's report into a fresh verification.
    if (
        getattr(state, "google_verified_report", None) is not svc.report
        or time.monotonic() - getattr(state, "google_verified_at", 0) > 600
    ):
        return dict(result, state="offline", stage="login")
    return dict(result, state="online", stage="ready")


def _remember_selection(state, selection):
    """Persist only the chosen model and provider reference across restarts."""
    path = getattr(state, "google_path", None)
    if path:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(selection), encoding="utf-8")
        temporary.replace(path)
    state.google_selection = selection


def _begin_login(svc, owner):
    svc.result, svc.action_error = None, ""
    svc.login.start(owner)


async def _after_google_job(svc, state, owner, job, *, chosen=None, tools=False):
    """Join the official non-generating check or apply. Do not rerun a write."""
    try:
        await asyncio.shield(job)
        if svc.closed or svc.job is not job or svc.login.busy:
            return
        snapshot = svc.snapshot(owner)
        report = snapshot["report"]
        if report.get("error_code") == "MODEL":
            # A retired model must return the user to the catalog, never
            # silently switch the account, provider, or generation model.
            svc.start_check()
            await asyncio.shield(svc.job)
            return
        if not chosen and report.get("error_code") == "AUTH":
            _begin_login(svc, owner)
            return
        if snapshot["action_error"] or report.get("status") != "passed":
            return
        if chosen:
            receipt = snapshot.get("result") or {}
            selection = {
                "provider_id": receipt.get("provider_id"),
                "catalog_id": chosen["id"],
                "model": chosen.get("base_model", chosen["id"]),
                "effort": chosen.get("effort", "default"),
                "tools": tools,
            }
            if (
                receipt.get("model") != selection["model"]
                or receipt.get("tools_mode") != ("tools" if tools else "chat")
                or not _verified(report, selection, snapshot["providers"])
            ):
                state.google_error = "unverified"
                return
            _remember_selection(state, selection)
        if _verified(
            report, getattr(state, "google_selection", None), snapshot["providers"]
        ):
            verified_report = svc.report
            await svc.quota.refresh(force=True)
            if not svc.closed and svc.report is verified_report and svc.job is job:
                state.google_verified_report = verified_report
                state.google_verified_at = time.monotonic()
    except Exception as exc:
        state.google_error = "failed"
        logger.warning("Google setup did not finish (%s)", type(exc).__name__)


def _start_google(payload, svc, state, owner):
    if not svc or svc.closed:
        raise ApiError("Antigravity ACP plugin unavailable", 503)
    snapshot = svc.snapshot(owner)
    notice = snapshot["risk_notice"]
    if not notice["acknowledged"]:
        if not payload.accepted:
            return _google_status(svc, state, owner)
        if payload.risk_version != notice["version"]:
            raise ApiError("Read the current Google account notice first", 409)
        svc._acknowledge_risk()
    current = _google_status(svc, state, owner)
    if current["stage"] in {"busy", "checking", "waiting"} or snapshot["login"]["busy"]:
        return current
    state.google_error = None
    state.google_owner = owner
    if (
        payload.relogin
        or current["stage"] == "expired"
        or snapshot["login"]["state"] in {"failed", "cancelled"}
    ):
        _begin_login(svc, owner)
    else:
        model = (
            current.get("model", "")
            if current["stage"] not in {"failed", "select"}
            else ""
        )
        svc.start_check(model)
        state.google_task = asyncio.create_task(
            _after_google_job(svc, state, owner, svc.job)
        )
    return _google_status(svc, state, owner)


async def _complete_google(payload, svc, state, owner):
    if not svc or svc.closed:
        raise ApiError("Antigravity ACP plugin unavailable", 503)
    view = _google_status(svc, state, owner)
    if not view["owned"]:
        raise ApiError("Sign-in belongs to a different session", 403)
    if not view["acknowledged"]:
        raise ApiError("Google account notice not acknowledged", 409)
    if payload.value is not None:
        if payload.model or payload.tools or view["stage"] != "waiting":
            raise ApiError("No pending authorization for this session", 409)
        login = svc.login.snapshot(owner)
        await svc.login.submit(
            owner, login["ticket"], payload.value.get_secret_value().strip()
        )
    else:
        if view["stage"] not in {"select", "ready"} or payload.model not in {
            m["id"] for m in view["models"]
        }:
            raise ApiError(
                "Select an exact Gemini model from the verified catalog", 409
            )
        if payload.tools and not view["tools_available"]:
            raise ApiError(
                "Enable the ACP tool bridge in the Antigravity plugin first", 409
            )
        chosen = next(row for row in svc.report["models"] if row["id"] == payload.model)
        state.google_owner = owner
        state.google_error = None
        svc.start_apply(
            payload.model,
            "default",
            False,
            tools_mode="tools" if payload.tools else "chat",
        )
        state.google_task = asyncio.create_task(
            _after_google_job(
                svc, state, owner, svc.job, chosen=chosen, tools=payload.tools
            )
        )
    return _google_status(svc, state, owner)


async def status(state, user, *, google_owner=None):
    core = state.core_lifecycle
    out = {}
    try:
        out["whatsapp"] = _wa(core)
    except Exception:
        out["whatsapp"] = {"state": "error"}
    try:
        out["wechat"] = await _wechat(state)
    except (OSError, ValueError, httpx.HTTPError, KeyError):
        out["wechat"] = {"state": "offline"}
    try:
        inst = await core.provider_manager.get_provider_by_id("aw_chatgpt")
        out["chatgpt"] = {"state": "disabled"}
        if inst:
            saved = plan.saved()
            valid = bool(
                saved.get("refresh_token")
                and saved.get("access_token")
                and saved.get("expires", 0) > time.time()
            )
            out["chatgpt"] = {"state": "online" if valid else "offline"}
        if (
            plan.pending
            and plan.pending[0] == user
            and plan.pending[1] > time.monotonic()
        ):
            out["chatgpt"] = {"state": "pending"}
    except (OSError, TypeError, ValueError, KeyError):
        out["chatgpt"] = {"state": "error"}
    try:
        out["gemini"] = _google_status(_agy(core), state, google_owner or user)
    except Exception as exc:
        logger.warning("Google setup unavailable (%s)", type(exc).__name__)
        out["gemini"] = {"state": "unavailable", "stage": "failed", "owned": False}
    return ok(out)


async def start(payload, state, user, *, google_owner=None):
    core = state.core_lifecycle
    kind = payload.kind
    try:
        async with mutex:
            if kind == "chatgpt":
                return ok(plan.start(user))
            if kind == "gemini":
                return ok(
                    _start_google(payload, _agy(core), state, google_owner or user)
                )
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


async def complete(payload, state, user, *, google_owner=None):
    core = state.core_lifecycle
    try:
        async with mutex:
            if payload.kind == "gemini":
                return ok(
                    await _complete_google(
                        payload, _agy(core), state, google_owner or user
                    )
                )
            if not payload.value or payload.tools or payload.model:
                raise ApiError("A ChatGPT callback is required", 400)
            await plan.complete(user, payload.value.get_secret_value().strip())
            models = await plan.models()
            if not models:
                raise ApiError("The plan has no eligible models", 403)
            model = models[0]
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
    state.google_path = (
        StarTools.get_data_dir("astrbot_plugin_astrweave") / "google-selection.json"
    )
    try:
        saved = json.loads(state.google_path.read_text(encoding="utf-8"))
        if (
            isinstance(saved, dict)
            and set(saved) == {"provider_id", "catalog_id", "model", "effort", "tools"}
            and all(
                isinstance(saved[k], str) and saved[k]
                for k in ("provider_id", "catalog_id", "model", "effort")
            )
            and type(saved["tools"]) is bool
        ):
            state.google_selection = saved
    except (OSError, ValueError):
        pass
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
                    if payload.kind == "gemini":
                        svc = _agy(core)
                        session = svc._login_owner(request) if svc else None
                        result = await action(
                            payload, state, user, google_owner=session
                        )
                    else:
                        result = await action(payload, state, user)
                else:
                    svc = _agy(core)
                    session = svc._login_owner(request) if svc else None
                    result = await action(state, user, google_owner=session)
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

            except Exception as exc:
                logger.warning("Connector unavailable (%s)", type(exc).__name__)
                return error_response(
                    "Connector unavailable", status_code=503, headers=headers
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

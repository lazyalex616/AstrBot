"""Owner-only pairing flows. Never include grants or raw upstream errors in replies."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from astrbot.api.star import StarTools
from astrbot.api.web import json_response, request
from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.dashboard.responses import ApiError, ok
from astrbot.dashboard.services.config_service import (
    BotConfigService as BotConfigService,
)

from .astrweave.web import NO_STORE, protected
from .subscription import PROVIDER, ChatGPTPlan, plan, save_private

locks = {kind: asyncio.Lock() for kind in ("wechat", "whatsapp", "gemini", "chatgpt")}
WX_URL = "http://127.0.0.1:6174/v1/"
ACCOUNT = "astrweave"
PRE = "/accounts/" + ACCOUNT
TYPES = {"wechat": "wechat_native", "whatsapp": "astrweave_whatsapp"}
WX_RETRY = {"succeeded", "failed", "rejected", "expired", "cancelled", "needs_login"}


class ConnectorModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)


class Selection(ConnectorModel):
    provider_id: str
    catalog_id: str
    model: str
    effort: str
    tools: bool


class Start(ConnectorModel):
    kind: Literal["wechat", "whatsapp", "chatgpt", "gemini"]
    risk_version: int | None = None
    accepted: bool = False
    relogin: bool = False


class Finish(ConnectorModel):
    kind: Literal["chatgpt", "gemini"]
    value: SecretStr | None = Field(default=None, min_length=1, max_length=16384)
    model: str | None = Field(default=None, min_length=1, max_length=1024)
    tools: bool = False
    attempt: str | None = Field(default=None, max_length=64)


def _instance(core, kind):
    for inst in core.platform_manager.get_insts():
        if inst.meta().id == "aw_" + kind:
            if inst.meta().name != TYPES[kind]:
                raise ApiError("Bot instance type mismatch", 409)
            return inst


def _failed(instance):
    return getattr(getattr(instance, "status", None), "value", "") in {
        "error",
        "stopped",
    }


def _wa(core):
    if getattr(core, "astrbot_config", None) and not _configured(core, "whatsapp"):
        return {"state": "disabled"}
    inst = _instance(core, "whatsapp")
    if not inst:
        return {
            "state": "disabled" if shutil.which("astrweave-whatsapp") else "unavailable"
        }
    if _failed(inst):
        return {"state": "error"}
    info = inst.pairing_state()
    if info.get("state") == "logged_out":
        return {"state": "offline", "reason": "logged_out"}
    return info


def _token_path():
    return Path(get_astrbot_data_path()) / "astrweave" / "private" / "wechat-token"


def _configured(core, kind):
    existing = next(
        (b for b in core.astrbot_config["platform"] if b.get("id") == "aw_" + kind),
        None,
    )
    if existing and (
        existing.get("type") != TYPES[kind]
        or existing.get("astrweave_managed") is not True
    ):
        raise ApiError("Bot ID already in use", 409)
    if (
        existing
        and kind == "wechat"
        and (
            existing.get("account_id") != ACCOUNT
            or existing.get("server_url", "").rstrip("/") != WX_URL.rstrip("/")
            or existing.get("token_file") != str(_token_path())
        )
    ):
        raise ApiError("WeChat account configuration changed", 409)
    return existing


async def _wechat(state, start=False, *, detail=True):
    core = state.core_lifecycle
    bot = _configured(core, "wechat")
    if not start and (not bot or not bot.get("enable")):
        return {"state": "disabled"}
    star = core.star_context.get_registered_star("astrbot_plugin_wechat_native")
    sessions = getattr(getattr(star, "star_cls", None), "login_sessions", None)
    path = _token_path()
    if (
        not sessions
        or not star.activated
        or not path.is_file()
        or os.getenv("ASTRWEAVE_WECHAT", "1") != "1"
    ):
        return {"state": "unavailable"}

    # Bootstrap the fixed loopback account. The native plugin owns login and QR lifecycle.
    async with httpx.AsyncClient(
        base_url=WX_URL,
        headers={"Authorization": "Bearer " + path.read_text().strip()},
        timeout=5,
        trust_env=False,
    ) as http:
        account = await http.get(PRE)
        if account.status_code == 404 and start:
            (await http.post("accounts", json={"id": ACCOUNT})).raise_for_status()
            account = await http.get(PRE)
        account.raise_for_status()
        info = account.json()
        if info.get("id") != ACCOUNT or type(info.get("authenticated")) is not bool:
            raise ValueError("Invalid WeChat account")

    if start:
        await _bot(state, "wechat")
        bot = _configured(core, "wechat")
    inst = _instance(core, "wechat")
    if not bot or not inst or _failed(inst):
        return {"state": "error"}
    if info["authenticated"]:
        return {"state": "online" if info.get("connection") == "online" else "offline"}

    # Never persist the bundled admin credential in the platform configuration.
    local = {**bot, "admin_token_file": str(path)}
    op = await sessions.status(local)
    if start and op["state"] in WX_RETRY | {"idle", "pending"}:
        op = await sessions.start(local, retry=op["state"] in WX_RETRY)
    if op["state"] == "awaiting_scan" and op.get("qr_available"):
        if not detail:
            return {"state": "qr"}
        qr = await sessions.qr(local, op["qr_generation"])
        return {"state": "qr", "qr": qr["image"]}
    if op["state"] in {"idle", "succeeded"}:
        return {"state": "offline"}
    if op["state"] == "needs_review":
        return {"state": "error", "reason": "needs_review"}
    if op["state"] in WX_RETRY:
        return {"state": "error"}
    return {"state": "connecting"}


def _agy(core):
    star = core.star_context.get_registered_star("astrbot_plugin_antigravity_acp")
    return getattr(getattr(star, "star_cls", None), "setup_service", None)


def _chat_config(manager):
    config = next(
        (v for v in manager.providers_config if v.get("id") == "aw_chatgpt"), None
    )
    if config and manager.get_merged_provider_config(config).get("type") != PROVIDER:
        raise ApiError("Provider ID already in use", 409)
    return config


async def _register(core, kind, model):
    if kind != "chatgpt":
        raise ApiError("Use the native ACP setup service for Gemini.", 409)
    manager = core.provider_manager
    name = "aw_chatgpt"
    existing = _chat_config(manager)
    if not existing:
        await manager.create_provider(
            {
                "id": name,
                "type": PROVIDER,
                "provider": PROVIDER,
                "model": model,
                "enable": True,
                "provider_type": "chat_completion",
                "key": [""],
                "modalities": ["text", "image", "tool_use"],
            }
        )
    else:
        inst = await manager.get_provider_by_id(name)
        if (
            not existing.get("enable")
            or existing.get("model") != model
            or not inst
            or inst.get_model() != model
        ):
            await manager.update_provider(
                name, {**existing, "enable": True, "model": model}
            )
    inst = await manager.get_provider_by_id(name)
    if not isinstance(inst, ChatGPTPlan) or inst.get_model() != model:
        raise ApiError("Provider not loaded. Check the plugin status.", 503)


async def _bot(state, kind):
    core = state.core_lifecycle
    name = "aw_" + kind
    existing = _configured(core, kind)
    instance = _instance(core, kind)
    if existing and existing.get("enable"):
        if not instance or _failed(instance):
            await core.platform_manager.reload(existing)
        elif kind == "whatsapp":
            await instance.recover(core.platform_manager)
        return
    # Reuse the active dashboard service, including the EventBus deletion guard.
    bots = (
        getattr(state, "services", None) or request._request.app.state.services
    ).bots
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
        await bots.create_bot(config)
    else:
        await bots.set_bot_enabled(name, True)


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
    resets = [
        b.get("reset_time") for b in matched if b["remaining_fraction"] == fraction
    ]
    if all(resets):
        quota["reset_at"] = max(resets)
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
                return dict(
                    result,
                    state="pending",
                    stage="waiting",
                    url=login["url"],
                    attempt=hashlib.sha256(login["ticket"].encode()).hexdigest(),
                )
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
        if code in {"AUTH", "LOGIN_EXPIRED"} or login["state"] == "cancelled":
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
        save_private(path, selection)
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
            try:
                await svc.quota.refresh(force=False)
            except Exception as exc:
                logger.warning("Quota check failed (%s)", type(exc).__name__)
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
    if payload.relogin or current["stage"] == "expired":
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
        if payload.attempt is not None and payload.attempt != view.get("attempt"):
            raise ApiError("This login attempt expired. Refresh first.", 409)
        if len(payload.value.get_secret_value().strip()) > 4096:
            raise ApiError("Invalid Google code length", 400)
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


async def status(state, user, *, google_owner=None, kind=None):
    core = state.core_lifecycle
    out = {}
    try:
        detail = kind in (None, "wechat")
        out["wechat"] = await asyncio.wait_for(
            _wechat(state, detail=detail), timeout=6 if detail else 1
        )
    except Exception:
        out["wechat"] = {"state": "error"}
    try:
        out["whatsapp"] = _wa(core)
    except Exception:
        out["whatsapp"] = {"state": "error"}
    try:
        pending = plan.pending_for(user)
        inst = await core.provider_manager.get_provider_by_id("aw_chatgpt")
        out["chatgpt"] = {"state": "disabled"}
        if pending:
            out["chatgpt"] = pending
        elif isinstance(inst, ChatGPTPlan):
            saved = plan.saved()
            valid = (
                saved.get("refresh_token")
                and saved.get("access_token")
                and not plan.needs_login
            )
            out["chatgpt"] = {
                "state": "online" if valid else "offline",
                "model": inst.get_model(),
            }
        elif inst:
            out["chatgpt"] = {"state": "error"}
    except Exception:
        out["chatgpt"] = {"state": "error"}
    try:
        svc = _agy(core)
        view = _google_status(svc, state, google_owner or user)
        if (
            kind == "gemini"
            and view.get("quota", {}).get("state") == "stale"
            and svc.quota.snapshot().get("auto_refresh_supported")
        ):
            try:
                await asyncio.wait_for(svc.quota.refresh(force=False), timeout=3)
                view = _google_status(svc, state, google_owner or user)
            except Exception:
                pass  # Quota is optional. Keep the stale indicator, never fail sign-in.
        out["gemini"] = view
    except Exception as exc:
        logger.warning("Google setup unavailable (%s)", type(exc).__name__)
        out["gemini"] = {"state": "unavailable", "stage": "failed", "owned": False}
    if kind is not None:
        for channel, item in out.items():
            if channel != kind:
                out[channel] = {
                    k: item[k] for k in ("state", "stage", "reason") if k in item
                }
    return ok(out)


async def start(payload, state, user, *, google_owner=None):
    core = state.core_lifecycle
    kind = payload.kind
    try:
        async with locks[payload.kind]:
            if kind == "chatgpt":
                _chat_config(core.provider_manager)
                pending = plan.pending_for(user)
                if plan.pending and not pending:
                    raise ApiError("Sign-in in progress in another session", 409)
                return ok(
                    pending if pending and not payload.relogin else plan.start(user)
                )
            if kind == "gemini":
                return ok(
                    _start_google(payload, _agy(core), state, google_owner or user)
                )
            if kind == "wechat":
                return ok(await _wechat(state, True))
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
        async with locks[payload.kind]:
            if payload.kind == "gemini":
                return ok(
                    await _complete_google(
                        payload, _agy(core), state, google_owner or user
                    )
                )
            if not payload.value or payload.tools or payload.model:
                raise ApiError("A ChatGPT callback is required", 400)

            async def prepare(models):
                if not models:
                    raise ApiError("The plan has no eligible models", 403)
                previous = (_chat_config(core.provider_manager) or {}).get("model")
                chosen = previous if previous in models else models[0]
                await _register(core, payload.kind, chosen)
                return chosen

            chosen = await plan.complete(
                user, payload.value.get_secret_value().strip(), prepare=prepare
            )
            return ok({"state": "online", "model": chosen})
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
    state = SimpleNamespace(core_lifecycle=core)
    state.google_path = (
        StarTools.get_data_dir("astrbot_plugin_astrweave") / "google-selection.json"
    )
    try:
        state.google_selection = Selection.model_validate_json(
            state.google_path.read_bytes()
        ).model_dump()
    except (OSError, ValueError):
        pass

    def handle(action, schema):
        async def route(body=None):
            user = request.username
            session_id = request.headers.get("authorization") or getattr(
                request, "cookies", {}
            ).get("astrbot_dashboard_jwt")
            if session_id:
                user = (user, hashlib.sha256(session_id.encode()).digest())
            payload = schema.model_validate(body) if schema else None
            session = None
            if not payload or payload.kind == "gemini":
                try:
                    svc = _agy(core)
                    session = svc._login_owner(request) if svc else None
                except Exception:
                    if payload:
                        raise
            if payload:
                result = await action(payload, state, user, google_owner=session)
            else:
                result = await action(
                    state,
                    user,
                    google_owner=session,
                    kind=getattr(request, "query", {}).get("kind"),
                )
            return json_response(result, headers=NO_STORE)

        return protected(
            context, route, "POST" if schema else "GET", request, owner_only=True
        )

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
    return state

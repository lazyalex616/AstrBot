"""Standalone plugin controls through AstrBot's authenticated extension bridge."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import time

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from astrbot.api.star import Context
from astrbot.api.web import error_response, json_response, request
from astrbot.core import logger
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.skills.skill_manager import SkillManager
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX
from astrbot.dashboard.responses import ApiError

from . import (
    LIMITS,
    PLUGIN_NAME,
    ConflictError,
    Instructions,
    Rule,
    Settings,
    Target,
    get_assistant,
)


class Change(Target):
    revision: int = Field(ge=0)


class Tuning(Change):
    instructions: Instructions


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rule: Rule
    private: bool = False
    text: str = Field(min_length=1, max_length=LIMITS["instructions"])


class Preview(Sample):
    sender_id: str = Field(default="", max_length=LIMITS["name"])
    mentioned: bool = False
    quoted: bool = False


NO_STORE = {"Cache-Control": "no-store, private"}


def protected(context, handler, method, req, *, owner_only=False):
    """Share auth, body handling and redacted errors across both dashboard routes."""

    async def run(**params):
        user = req.username
        owner = context.get_config().get("dashboard", {}).get("username")
        if not user or req.plugin_name != PLUGIN_NAME:
            return error_response("Authentication required", status_code=401)
        agent = user.startswith(API_KEY_USERNAME_PREFIX)
        if (
            (agent and owner_only)
            or (not agent and user != owner)
            or os.getenv("DEMO_MODE", "").strip().lower() in {"true", "1", "t"}
            or req.headers.get("sec-fetch-site") == "cross-site"
        ):
            return error_response("Dashboard access denied", status_code=403)
        try:
            if method == "POST" and not params:
                if (req.content_type or "").partition(";")[
                    0
                ].strip().lower() != "application/json":
                    raise ApiError("JSON body required", 415)
                return await handler(await req.json())
            return await handler(**params)
        except ApiError as exc:
            return error_response(
                exc.message, status_code=exc.status_code, headers=NO_STORE
            )
        except ValidationError as exc:
            details = [
                {"field": ".".join(map(str, item["loc"])), "type": item["type"]}
                for item in exc.errors(include_input=False)[:8]
            ]
            return error_response(
                "Invalid assistant input", status_code=422, data=details
            )
        except ConflictError:
            return error_response(
                "Settings changed. Reload before saving.", status_code=409
            )
        except TimeoutError:
            return error_response("Operation timed out", status_code=504)
        except Exception as exc:
            logger.warning("Assistant operation failed (%s)", type(exc).__name__)
            return error_response(
                "Assistant operation failed", status_code=500, headers=NO_STORE
            )

    return run


def _ok(data=None):
    return json_response(
        {"status": "ok", "data": {} if data is None else data},
        headers=NO_STORE,
    )


class AssistantAPI:
    """One owner dashboard or an API key verified by AstrBot for plugin access."""

    def __init__(self, context: Context):
        self.context = context
        self._match = None
        self._expiry = None
        self._identity = self._lease = None

    def forget_match(self):
        """Discard the owner's temporary challenge and matched destination."""
        if self._expiry is not None:
            self._expiry.cancel()
        self._expiry = self._match = None

    def _linked_account(self):
        adapter = self.context.get_platform_inst("aw_whatsapp")
        account = None
        if adapter and adapter.meta().name == "astrweave_whatsapp":
            info = adapter.connection
            if info.get("state") == "online":
                account = info.get("me")
        identity = (id(adapter), account, getattr(adapter, "generation", None))
        if identity != self._identity:
            self._identity = identity
            self._lease = secrets.token_hex(16) if account else ""
            self.forget_match()
        return account

    async def recent(self, body=None):
        """Expose only an explicitly matched live conversation to the dashboard owner."""
        account = self._linked_account()
        if request.method == "POST":
            if body not in ({}, {"source": "chats"}):
                return error_response(
                    "Expected an empty object or chats source", status_code=422
                )
            if not account:
                self.forget_match()
                return error_response("Connect WhatsApp first", status_code=409)
            if body == {"source": "chats"}:
                adapter = self.context.get_platform_inst("aw_whatsapp")
                lease = self._lease
                async with asyncio.timeout(10):
                    result = await adapter.request("chats", limit=20)
                if account != self._linked_account() or lease != self._lease:
                    return error_response("Linked account changed", status_code=409)
                sessions = []
                for row in result.get("chats", [])[:20]:
                    jid = row.get("chat", "")
                    if not re.fullmatch(
                        r"(?:[0-9]+@(?:s\.whatsapp\.net|lid)|[0-9]+(?:-[0-9]+)?@g\.us)",
                        jid,
                    ) or jid in {account, adapter.connection.get("lid")}:
                        continue
                    sessions.append(
                        {
                            "platform_id": "aw_whatsapp",
                            "session_id": jid,
                            "name": str(row.get("name") or "")[:100],
                            "private": not jid.endswith("@g.us"),
                            "received_at": int(row.get("timestamp", 0)),
                        }
                    )
                return _ok(
                    {
                        "code": "",
                        "lease": self._lease,
                        "expires_at": 0,
                        "sessions": sessions,
                    }
                )
            self.forget_match()
            self._match = {
                "account": account,
                "lease": self._lease,
                "code": f"AW-{secrets.randbelow(1000000):06d}",
                "expires_at": int(time.time()) + 300,
                "sessions": [],
            }
            self._expiry = asyncio.get_running_loop().call_later(300, self.forget_match)
        match = self._match
        if (
            not match
            or match["account"] != account
            or match["expires_at"] <= time.time()
        ):
            self.forget_match()
            return _ok(
                {"code": "", "lease": self._lease, "expires_at": 0, "sessions": []}
            )
        return _ok({k: match[k] for k in ("code", "expires_at", "sessions", "lease")})

    def match_challenge(self, event):
        """Consume the pairing message before AI, memory or automatic replies."""
        match = self._match
        if (
            not match
            or event.get_platform_id() != "aw_whatsapp"
            or event.get_platform_name() != "astrweave_whatsapp"
        ):
            return False
        if (
            match["expires_at"] <= time.time()
            or match["account"] != self._linked_account()
            or match is not self._match
        ):
            self.forget_match()
            return False
        raw = event.message_obj.raw_message
        if (
            not isinstance(raw, dict)
            or str(raw.get("text", "")).strip().upper() != match["code"]
        ):
            return False
        from .turn import room_for

        room = room_for(event)
        if (
            match["sessions"]
            or not room.session_id
            or room.session_id == "*"
            or raw.get("chat") != room.session_id
            or room.account != match["account"]
            or getattr(event, "platform", None)
            is not self.context.get_platform_inst("aw_whatsapp")
            or raw.get("kind", "text") != "text"
            or getattr(event, "generation", None)
            != getattr(event.platform, "generation", None)
            or any(raw.get(k) for k in ("from_me", "historical", "is_history"))
            or not event.get_sender_id()
            or event.get_sender_id() == room.account
        ):
            return True
        match["sessions"].append(
            {
                "platform_id": room.platform_id,
                "session_id": room.session_id,
                "private": room.private,
                "received_at": int(time.time()),
            }
        )
        return True

    def register(self):
        """Register the same routes for plugin views and authenticated HTTP clients."""
        root = f"/{PLUGIN_NAME}/assistant"
        for method, handlers in {
            "GET": {"": self.read, "/jobs": self.jobs, "/recent": self.recent},
            "POST": {
                "": self.save,
                "/recent": self.recent,
                "/jobs/<job_id>/cancel": self.cancel,
                "/memory/clear": self.clear,
                "/tune": self.tune,
                "/preview": self.preview,
                "/test": self.test,
            },
        }.items():
            for path, handler in handlers.items():
                self.context.register_web_api(
                    root + path,
                    protected(
                        self.context,
                        handler,
                        method,
                        request,
                        owner_only=path in {"/recent", "/memory/clear"},
                    ),
                    [method],
                    handler.__doc__,
                )

    async def jobs(self):
        """Poll job metadata without reading rules, skills or provider catalogs."""
        return _ok({"jobs": get_assistant().job_list()})

    async def read(self, update: Settings | None = None):
        """Return identifiers and job states, never credentials or message bodies."""
        state = get_assistant()
        context = self.context
        from ..images import image_generator

        providers = []
        for provider in context.get_all_providers():
            meta = provider.meta()
            kind = getattr(meta, "type", "")
            providers.append(
                {
                    "id": meta.id,
                    "type": kind,
                    "model": getattr(meta, "model", ""),
                    "drawing": callable(image_generator(provider)),
                }
            )
        skills = await asyncio.to_thread(SkillManager().list_skills, active_only=True)
        if update is not None:
            if update.revision != state.settings.revision:
                raise ConflictError
            available = {p["id"]: p for p in providers}
            for rule in update.rules:
                if "enabled" not in rule.model_fields_set:
                    return error_response(
                        "Specify enabled for each rule", status_code=422
                    )
                if not rule.enabled:
                    continue
                old = state.settings.match(rule.platform_id, rule.session_id)
                if old == rule and (state.settings.enabled or not update.enabled):
                    continue
                if rule.provider_id and (
                    rule.provider_id not in available
                    or (rule.drawing and not available[rule.provider_id]["drawing"])
                ):
                    return error_response(
                        "Provider or drawing unavailable", status_code=422
                    )
                if rule.persona_id and not context.persona_manager.get_persona_v3_by_id(
                    rule.persona_id
                ):
                    return error_response("Persona unavailable", status_code=422)
        payload = {
            "platforms": sorted(
                {
                    p.meta().id
                    for p in context.platform_manager.get_insts()
                    if p.meta().id
                }
            ),
            "providers": sorted({p["id"] for p in providers}),
            "provider_details": providers,
            "personas": sorted(
                {p["name"] for p in context.persona_manager.personas_v3}
            ),
            "skills": sorted({s.name for s in skills if s.local_exists}),
            "tools": sorted(
                {
                    t.name
                    for t in context.get_llm_tool_manager().get_full_tool_set().tools
                    if t.active and not t.is_background_task
                }
            ),
            "defaults": Rule(platform_id="_", session_id="_", enabled=False).model_dump(
                exclude={"platform_id", "session_id", "provider_id"}
            ),
            "limits": LIMITS,
        }
        if update is not None:
            state.save(update)
        return _ok({**payload, **state.settings.model_dump(), "jobs": state.job_list()})

    async def save(self, body):
        """Replace all rules atomically, rejecting stale edits."""
        return await self.read(Settings.model_validate(body))

    async def tune(self, body):
        """Edit a single existing rule without granting new permissions."""
        update = Tuning.model_validate(body)
        state = get_assistant()
        if update.revision != state.settings.revision:
            raise ConflictError
        settings = state.settings.model_copy(deep=True)
        rule = settings.match(update.platform_id, update.session_id)
        if not rule or rule.session_id != update.session_id:
            return error_response("No exact matching rule", status_code=404)
        rule.instructions = update.instructions
        state.save(settings)
        return _ok({"revision": state.settings.revision})

    async def clear(self, body):
        """Retain delivery claims while removing the selected memory."""
        update = Change.model_validate(body)
        state = get_assistant()
        if state.settings.revision != update.revision:
            raise ConflictError
        state.clear(update)
        return _ok()

    async def cancel(self, job_id: str):
        """Request cancellation without retrying an ambiguous send."""
        if not get_assistant().cancel(job_id):
            return error_response("No active job with that ID", status_code=404)
        return _ok()

    async def preview(self, body):
        """Evaluate one draft rule locally without any provider request."""
        item = Preview.model_validate(body)
        if not item.rule.enabled:
            reason = "disabled"
        elif not item.rule.admits(item.sender_id or "preview"):
            reason = "denied"
        else:
            reason = item.rule.trigger(
                item.text,
                private=item.private,
                mentioned=item.mentioned,
                quoted=item.quoted,
            )
        return _ok(
            {
                "reason": reason,
                "direct": reason in {"private", "mentioned", "quoted", "keyword"},
            }
        )

    async def test(self, body):
        """Use an explicit model and an isolated text sample. No tools or platform."""
        item = Sample.model_validate(body)
        rule = item.rule
        if not rule.provider_id or not any(
            p.meta().id == rule.provider_id for p in self.context.get_all_providers()
        ):
            return error_response("Select an available provider", status_code=422)
        if rule.persona_id:
            persona = self.context.persona_manager.get_persona_v3_by_id(rule.persona_id)
            if not persona:
                return error_response("Select an available persona", status_code=422)
        else:
            kind = (
                MessageType.FRIEND_MESSAGE
                if item.private
                else MessageType.GROUP_MESSAGE
            )
            session = MessageSession(rule.platform_id, kind, rule.session_id)
            persona = await self.context.persona_manager.get_default_persona_v3(
                str(session)
            )
        async with asyncio.timeout(min(120, rule.timeout_seconds)):
            response = await self.context.llm_generate(
                chat_provider_id=rule.provider_id,
                system_prompt="\n".join(
                    [persona.get("prompt", "") or "", rule.instructions]
                ),
                prompt=item.text,
                contexts=[],
                tools=None,
            )
        if response.role == "err" or not (response.completion_text or "").strip():
            return error_response("Provider rejected the sample", status_code=502)
        return _ok({"text": response.completion_text})

"""Standalone plugin controls through AstrBot's authenticated extension bridge."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import time
from dataclasses import asdict

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from astrbot.api.star import Context
from astrbot.api.web import error_response, json_response, request
from astrbot.core.skills.skill_manager import SkillManager
from astrbot.core.workspace import API_KEY_USERNAME_PREFIX

from . import (
    PLUGIN_NAME,
    ConflictError,
    Instructions,
    Rule,
    Settings,
    Target,
    get_assistant,
)


class Tuning(Target):
    revision: int = Field(ge=0)
    instructions: Instructions


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rule: Rule
    text: str = Field(min_length=1, max_length=12000)


class Preview(Sample):
    sender_id: str = Field(default="", max_length=512)
    mentioned: bool = False
    quoted: bool = False
    private: bool = False


def _ok(data=None):
    return json_response(
        {"status": "ok", "data": {} if data is None else data},
        headers={"Cache-Control": "no-store, private"},
    )


class AssistantAPI:
    """One owner dashboard or an API key verified by AstrBot for plugin access."""

    def __init__(self, context: Context):
        self.context = context
        self._match = None
        self._expiry = None

    def forget_match(self):
        """Discard the owner's temporary challenge and matched destination."""
        if self._expiry is not None:
            self._expiry.cancel()
        self._expiry = self._match = None

    def _linked_account(self):
        adapter = self.context.get_platform_inst("aw_whatsapp")
        if not adapter or adapter.meta().name != "astrweave_whatsapp":
            return None
        info = adapter.connection
        return info.get("me") if info.get("state") == "online" else None

    async def recent(self, body=None):
        """Expose only an explicitly matched live conversation to the dashboard owner."""
        if request.username.startswith(API_KEY_USERNAME_PREFIX):
            return error_response("Dashboard owner required", status_code=403)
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
                generation = getattr(adapter, "generation", None)
                async with asyncio.timeout(10):
                    result = await adapter.request("chats", limit=20)
                if (
                    account != self._linked_account()
                    or adapter is not self.context.get_platform_inst("aw_whatsapp")
                    or generation != getattr(adapter, "generation", None)
                ):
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
                return _ok({"code": "", "expires_at": 0, "sessions": sessions})
            self.forget_match()
            self._match = {
                "account": account,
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
            return _ok({"code": "", "expires_at": 0, "sessions": []})
        return _ok({k: match[k] for k in ("code", "expires_at", "sessions")})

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
        routes = (
            (
                "/recent",
                "GET",
                self.recent,
                "Read the owner's matched WhatsApp test session",
            ),
            (
                "/recent",
                "POST",
                self.recent,
                "Start a temporary WhatsApp session challenge",
            ),
            (
                "",
                "GET",
                self.read,
                "Read assistant settings and available capabilities",
            ),
            ("", "POST", self.save, "Replace settings with revision control"),
            (
                "/jobs/<job_id>/cancel",
                "POST",
                self.cancel,
                "Cancel a pending assistant job",
            ),
            (
                "/memory/clear",
                "POST",
                self.clear,
                "Clear memory for a session or platform",
            ),
            ("/tune", "POST", self.tune, "Replace only the instructions for a rule"),
            (
                "/preview",
                "POST",
                self.preview,
                "Preview routing without executing a request",
            ),
            (
                "/test",
                "POST",
                self.test,
                "Try one isolated text request with no delivery",
            ),
        )
        for route, method, handler, description in routes:
            self.context.register_web_api(
                root + route, self._protected(handler), [method], description
            )

    def _protected(self, handler):
        async def run(**params):
            user = request.username
            if not user or request.plugin_name != PLUGIN_NAME:
                return error_response("Authentication required", status_code=401)
            # The host's extension route resolves API-key scopes before dispatch.
            owner = self.context.get_config().get("dashboard", {}).get("username")
            if user != owner and not user.startswith(API_KEY_USERNAME_PREFIX):
                return error_response("Dashboard owner required", status_code=403)
            if os.getenv("DEMO_MODE", "").strip().lower() in {"true", "1", "t"}:
                return error_response(
                    "Assistant unavailable in demo mode", status_code=403
                )
            try:
                if request.method == "POST":
                    if request.headers.get("sec-fetch-site") == "cross-site":
                        return error_response(
                            "Cross-site requests are not supported", status_code=403
                        )
                    if params:
                        return await handler(**params)
                    if (request.content_type or "").split(";")[
                        0
                    ].lower() != "application/json":
                        return error_response("Send a JSON body", status_code=415)
                    return await handler(await request.json())
                return await handler()
            except ValidationError as exc:
                details = [
                    {
                        "field": ".".join(str(v) for v in item["loc"]),
                        "type": item["type"],
                    }
                    for item in exc.errors()[:8]
                ]
                return error_response(
                    "Invalid assistant input", status_code=422, data=details
                )
            except ConflictError:
                return error_response(
                    "Settings changed. Reload before saving.", status_code=409
                )
            except TimeoutError:
                return error_response("Provider timed out", status_code=504)
            except Exception:
                # Provider exceptions may include request data or credentials.
                return error_response("Assistant operation failed", status_code=500)

        return run

    async def read(self):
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
        return _ok(
            {
                **state.settings.model_dump(),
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
                        for t in context.get_llm_tool_manager()
                        .get_full_tool_set()
                        .tools
                        if t.active and not t.is_background_task
                    }
                ),
                "jobs": [asdict(job) for job in reversed(state.jobs.values())],
            }
        )

    async def save(self, body):
        """Replace all rules atomically, rejecting stale edits."""
        get_assistant().save(Settings.model_validate(body))
        return await self.read()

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
        get_assistant().clear(Target.model_validate(body))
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
            persona = await self.context.persona_manager.get_default_persona_v3()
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
        if response.role == "err":
            return error_response("Provider rejected the sample", status_code=502)
        return _ok({"text": response.completion_text})

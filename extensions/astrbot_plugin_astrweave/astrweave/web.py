"""Standalone plugin controls through AstrBot's authenticated extension bridge."""

from __future__ import annotations

import asyncio
import os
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

    def register(self):
        """Register the same routes for plugin views and authenticated HTTP clients."""
        root = f"/{PLUGIN_NAME}/assistant"
        routes = (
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

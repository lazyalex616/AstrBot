"""Claim only conversations managed by AstrWeave, ahead of default handlers."""

import asyncio
import sys

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core import logger
from astrbot.core.platform.message_type import MessageType

from .astrweave import PLUGIN_NAME, get_assistant
from .astrweave.turn import handle_event, room_for
from .astrweave.web import AssistantAPI


class ManagedConversation(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg) -> bool:
        """Preserve the upstream pipeline for conversations outside our rules."""
        room = room_for(event)
        reserved = room.platform_id in {"aw_wechat", "aw_whatsapp"}
        managed = reserved
        if reserved:
            bot = next(
                (b for b in cfg.get("platform", []) if b.get("id") == room.platform_id),
                None,
            )
            if bot:
                managed = bot.get("astrweave_managed") is True
        try:
            rule = get_assistant().settings.match(room.platform_id, room.session_id)
        except Exception as exc:
            logger.error("Assistant configuration unavailable (%s)", type(exc).__name__)
            if managed:
                event.stop_event()
            return False
        if (
            reserved
            and not managed
            and rule
            and rule.session_id == "*"
            and not rule.enabled
        ):
            return False
        if managed or rule is not None:
            # ProcessStage skips the default LLM when this flag is true.
            event.should_call_llm(True)
            return True
        return False


class Main(star.Star):
    def __init__(self, context: star.Context):
        super().__init__(context)
        from .connections import register_connections

        self.connections = register_connections(self.context)
        self.api = AssistantAPI(self.context)
        self.api.register()

    async def initialize(self):
        from .subscription import attach

        await attach(self.context.provider_manager)

    @filter.custom_filter(ManagedConversation, priority=sys.maxsize)
    async def route(self, event: AstrMessageEvent):
        """Consume all managed events, including denied and disabled ones."""
        try:
            if self.api.match_challenge(event):
                return
            if event.get_extra("astrweave_recall_id") or event.get_message_type() in (
                MessageType.GROUP_MESSAGE,
                MessageType.FRIEND_MESSAGE,
            ):
                await handle_event(self.context, get_assistant(), event)
        except Exception as exc:
            logger.error("Assistant routing failed (%s)", type(exc).__name__)
        finally:
            event.stop_event()

    async def terminate(self):
        """Cancel pending output during plugin reload or shutdown."""
        from .subscription import detach

        self.api.forget_match()
        self.context.registered_web_apis[:] = [
            entry
            for entry in self.context.registered_web_apis
            if not entry[0].startswith(f"/{PLUGIN_NAME}/")
        ]
        tasks = []
        task = getattr(self.connections, "google_task", None)
        if task and not task.done():
            task.cancel()
            tasks.append(task)
        try:
            state = get_assistant()
            for batch in list(state.batches.values()):
                batch.invalid = True
                batch.close.set()
            tasks.extend(turn.task for turn in state.tasks.values())
            for job_id in list(state.tasks):
                state.cancel(job_id)
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
            await detach(self.context.provider_manager)

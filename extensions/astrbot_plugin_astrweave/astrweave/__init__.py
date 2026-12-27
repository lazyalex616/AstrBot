"""Conversation routing, job cancellation and memory for AstrWeave Assistant."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from collections import OrderedDict, deque
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from astrbot.api.star import StarTools

if TYPE_CHECKING:
    from .turn import Turn

PLUGIN_NAME = "astrbot_plugin_astrweave"
LIMITS = {"name": 512, "names": 256, "rules": 2000, "instructions": 12000}
Instructions = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=LIMITS["instructions"])
]

Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=LIMITS["name"]),
]
Names = Annotated[list[Name], Field(max_length=LIMITS["names"])]
OptionalName = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=LIMITS["name"])
]


def stop_requested(text: str) -> bool:
    return text.strip().rstrip(".!。！").casefold() in {
        "别回了",
        "不要回复",
        "stop replying",
        "don't reply",
    }


class Target(BaseModel):
    """Match one platform instance. A wildcard covers its unlisted sessions."""

    model_config = ConfigDict(extra="forbid", strict=True)
    platform_id: Name
    session_id: Name


class Rule(Target):
    enabled: bool = True
    mode: Literal["mention", "aware", "chat"] = "mention"
    keywords: Names = Field(default_factory=list)
    allow_users: Names = Field(default_factory=list)
    deny_users: Names = Field(default_factory=list)
    persona_id: OptionalName = ""
    provider_id: OptionalName = ""
    skills: Names = Field(default_factory=list)
    tools: Names = Field(default_factory=list)
    drawing: bool = False
    memory: bool = False
    quote: bool = True
    instructions: Instructions = ""
    context_limit: int = Field(default=20, ge=0, le=100)
    timeout_seconds: int = Field(default=180, ge=10, le=900)

    def trigger(
        self, text: str, *, private: bool, mentioned: bool, quoted: bool
    ) -> str:
        """Share exact routing semantics with the offline preview."""
        if stop_requested(text):
            return "stop"
        if private:
            return "private"
        if mentioned:
            return "mentioned"
        if quoted:
            return "quoted"
        if any(word.casefold() in text.casefold() for word in self.keywords):
            return "keyword"
        return self.mode if self.mode != "mention" else "no_trigger"

    def admits(self, sender: str) -> bool:
        """Deny takes precedence over an explicit allow."""
        return bool(
            self.enabled
            and sender
            and sender not in self.deny_users
            and (not self.allow_users or sender in self.allow_users)
        )


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    enabled: bool
    rules: list[Rule] = Field(max_length=LIMITS["rules"])

    @cached_property
    def targets(self):
        return {(rule.platform_id, rule.session_id): rule for rule in self.rules}

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        """Reject ambiguous edits instead of taking an arbitrary first match."""
        if len(self.targets) != len(self.rules):
            raise ValueError("Duplicate platform and session")
        return self

    def for_room(self, room: Room) -> Rule | None:
        return self.match(room.platform_id, room.session_id) if self.enabled else None

    def match(self, platform: str, session: str) -> Rule | None:
        """A disabled specific rule also overrides an enabled wildcard."""
        return self.targets.get((platform, session)) or self.targets.get(
            (platform, "*")
        )


@dataclass(frozen=True)
class Room:
    platform_id: str
    session_id: str
    account: str
    private: bool

    def matches(self, target: Target) -> bool:
        return self.platform_id == target.platform_id and target.session_id in {
            "*",
            self.session_id,
        }

    @property
    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


@dataclass
class Job:
    id: str
    platform_id: str
    session_id: str
    started_at: int
    state: str = "running"


@dataclass
class Batch:
    events: list
    close: asyncio.Event
    done: asyncio.Event
    invalid: bool = False


class ConflictError(Exception):
    """A newer settings revision already exists."""


class Assistant:
    """One event-loop owner for routing, the bounded job list and message claims."""

    def __init__(self, path: Path):
        self.path = path
        self.jobs: OrderedDict[str, Job] = OrderedDict()
        self.tasks: dict[str, Turn] = {}
        self.cleanup_at = 0
        self.batches: dict[Room, Batch] = {}
        self.buffer: OrderedDict[tuple[Room, str], deque] = OrderedDict()
        self.windows: dict[Room, tuple[float, str]] = {}
        self.rates: OrderedDict[Room, deque] = OrderedDict()
        self.settings = Settings(
            revision=0,
            enabled=False,
            rules=[
                Rule(platform_id=platform, session_id="*", enabled=False)
                for platform in ("aw_wechat", "aw_whatsapp")
            ],
        )
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS config (
                    id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    room TEXT NOT NULL, message TEXT NOT NULL, seen INTEGER NOT NULL,
                    recalled INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(room, message)
                );
                CREATE INDEX IF NOT EXISTS expiration ON receipts(seen);
                CREATE TABLE IF NOT EXISTS history (
                    seq INTEGER PRIMARY KEY, platform TEXT NOT NULL,
                    session TEXT NOT NULL, room TEXT NOT NULL, scope TEXT NOT NULL,
                    message TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
                    created REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS thread ON history(room, scope, seq);
                CREATE INDEX IF NOT EXISTS by_message ON history(room, message);
            """)
            if "inputs" not in {r[1] for r in db.execute("PRAGMA table_info(history)")}:
                db.execute(
                    "ALTER TABLE history ADD COLUMN inputs TEXT NOT NULL DEFAULT '[]'"
                )
            row = db.execute("SELECT body FROM config WHERE id=1").fetchone()
            if row:
                self.settings = Settings.model_validate_json(row[0])

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=0.2)) as db, db:
            yield db

    def save(self, settings: Settings) -> None:
        """Invalidate stale work and flag eligible direct turns for revalidation."""
        if settings.revision != self.settings.revision:
            raise ConflictError
        updated = Settings(
            revision=settings.revision + 1,
            enabled=settings.enabled,
            rules=settings.rules,
        )
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM config WHERE id=1").fetchone()
            if row and json.loads(row[0])["revision"] != settings.revision:
                raise ConflictError
            db.execute(
                "INSERT OR REPLACE INTO config VALUES(1,?)",
                (updated.model_dump_json(),),
            )
        previous = self.settings
        self.settings = updated
        affected = {
            room
            for room in {
                *(turn.room for turn in self.tasks.values()),
                *self.batches,
                *(r for r, _ in self.buffer),
            }
            if previous.for_room(room) != updated.for_room(room)
        }
        for key in list(self.buffer):
            if key[0] in affected:
                del self.buffer[key]
        for room in affected:
            self.windows.pop(room, None)
            if batch := self.batches.get(room):
                rule = updated.for_room(room)
                if not rule or not rule.admits(batch.events[0].get_sender_id()):
                    batch.invalid = True
                batch.close.set()
        for job_id, turn in self.tasks.items():
            room = turn.room
            if room not in affected:
                continue
            old, new = previous.for_room(room), updated.for_room(room)
            active = self.jobs[job_id].state == "running"
            self.cancel(job_id)
            if (
                active
                and new
                and old
                and new.enabled
                and (
                    new.persona_id != old.persona_id
                    or (old.mode != "mention" and new.mode == "mention")
                    or (old.mode == "chat" and new.mode == "aware")
                )
            ):
                turn.refresh = True

    def start(self, room: Room) -> Job:
        """Track one interruptible request without exposing its prompt."""
        job = Job(uuid.uuid4().hex, room.platform_id, room.session_id, int(time.time()))
        self.jobs[job.id] = job
        while len(self.jobs) > 100:
            for old in list(self.jobs):
                if old not in self.tasks and old != job.id:
                    del self.jobs[old]
                    break
            else:
                break
        return job

    def job_list(self):
        """Include active jobs and the most recent finished jobs."""
        return [asdict(job) for job in reversed(self.jobs.values())]

    def cancel(self, job_id: str) -> bool:
        """Discard pending output. A send already in flight cannot be undone."""
        turn = self.tasks.get(job_id)
        if not turn:
            return False
        turn.refresh = False
        if turn.task.done():
            return False
        turn.job.state = "uncertain" if turn.delivering else "cancelled"
        return turn.task.cancel()

    def clear(self, target: Target) -> None:
        """Remove history across personas, retaining anti-replay receipts."""
        for room, batch in list(self.batches.items()):
            if room.matches(target):
                batch.invalid = True
                batch.close.set()
        for room, scope in list(self.buffer):
            if room.matches(target):
                del self.buffer[room, scope]
        for job_id, turn in self.tasks.items():
            if turn.room.matches(target):
                self.cancel(job_id)
        with self.db() as db:
            db.execute(
                "DELETE FROM history WHERE platform=? AND (?='*' OR session=?)",
                (target.platform_id, target.session_id, target.session_id),
            )

    def claim(self, room: Room, message: str) -> bool:
        """Commit before processing. An ambiguous delivery is never retried."""
        now = int(time.time())
        with self.db() as db:
            if now >= self.cleanup_at:
                db.execute("DELETE FROM receipts WHERE seen < ?", (now - 30 * 86400,))
                self.cleanup_at = now + 3600
            return (
                db.execute(
                    "INSERT OR IGNORE INTO receipts(room,message,seen) VALUES(?,?,?)",
                    (room.key, message, now),
                ).rowcount
                == 1
            )

    def recall(self, room: Room, message: str) -> None:
        """Handle out-of-order recalls and invalidate replies using room context."""
        with self.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO receipts VALUES(?,?,?,1)",
                (room.key, message, int(time.time())),
            )
            db.execute(
                """DELETE FROM history WHERE room=? AND
                (message=? OR ? IN (SELECT value FROM json_each(history.inputs)))""",
                (room.key, message, message),
            )
        for (current, scope), queue in list(self.buffer.items()):
            if current == room:
                self.buffer[current, scope] = deque(
                    (
                        row
                        for row in queue
                        if row[1] != message and message not in row[4]
                    ),
                    maxlen=queue.maxlen,
                )
        self.cancel_using(room, message)

    def cancel_using(self, room: Room, message: str) -> None:
        for job_id, turn in self.tasks.items():
            if turn.room == room and message in turn.inputs:
                self.cancel(job_id)

    def recalled_ids(self, room: Room, messages) -> set[str]:
        with self.db() as db:
            return {
                row[0]
                for row in db.execute(
                    """SELECT message FROM receipts WHERE room=? AND recalled=1
                AND message IN (SELECT value FROM json_each(?))""",
                    (room.key, json.dumps(list(messages))),
                )
            }

    def recalled(self, room: Room, message: str) -> bool:
        return bool(self.recalled_ids(room, [message]))

    def append(
        self,
        room: Room,
        scope: str,
        message: str,
        role: str,
        content: str,
        *,
        persist: bool,
        created: float,
        inputs: tuple[str, ...] = (),
    ) -> None:
        """Limit retained text and never record media paths or provider details."""
        if not persist:
            key = (room, scope)
            self.buffer.setdefault(key, deque(maxlen=100)).append(
                (created, message, role, content[:4000], inputs)
            )
            self.buffer.move_to_end(key)
            if len(self.buffer) > 256:
                self.buffer.popitem(last=False)
            return
        with self.db() as db:
            db.execute(
                "INSERT INTO history(platform,session,room,scope,message,role,content,created,inputs) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    room.platform_id,
                    room.session_id,
                    room.key,
                    scope,
                    message,
                    role,
                    content[:4000],
                    created,
                    json.dumps(inputs),
                ),
            )
            db.execute(
                """DELETE FROM history WHERE room=? AND scope=? AND seq <=
                       (SELECT seq FROM history WHERE room=? AND scope=? ORDER BY seq DESC LIMIT 1 OFFSET 1000)""",
                (room.key, scope, room.key, scope),
            )

    def quoted_text(self, room: Room, scope: str, message: str, before: float) -> str:
        """Look up an ID-only quote within the authorized history, never globally."""
        for stamp, original, role, content, _ in reversed(
            self.buffer.get((room, scope), ())
        ):
            if stamp < time.time() - 3600 or stamp >= before:
                continue
            if original == message and role == "user":
                return content
        with self.db() as db:
            row = db.execute(
                "SELECT content FROM history WHERE room=? AND scope=? AND message=? AND role='user' AND created<?",
                (room.key, scope, message, before),
            ).fetchone()
        return row[0] if row else ""

    def search(
        self,
        room: Room,
        scope: str,
        query: str,
        current: str,
        before: float,
        *,
        inputs: set[str],
    ) -> list[dict]:
        """Search a literal phrase in earlier local turns under this policy."""
        if not query.strip():
            return []
        with self.db() as db:
            rows = db.execute(
                """SELECT role,content,created,message FROM history
                WHERE room=? AND scope=? AND message!=? AND created<?
                AND instr(lower(content),lower(?))>0 ORDER BY seq DESC LIMIT 6""",
                (room.key, scope, current, before, query.strip()[:160]),
            ).fetchall()
        inputs.update(row[3] for row in rows)
        return [
            {"role": role, "content": text[:1600], "timestamp": stamp}
            for role, text, stamp, _ in rows
        ]

    def recent(
        self,
        room: Room,
        scope: str,
        limit: int,
        *,
        persist: bool,
        before: float,
        inputs: set[str],
    ) -> list[dict]:
        """Read only this account, room and policy's text history."""
        if not limit:
            return []
        if not persist:
            since = time.time() - 3600
            rows = [
                (role, content, mid)
                for stamp, mid, role, content, _ in sorted(
                    self.buffer.get((room, scope), ()), key=lambda row: row[0]
                )
                if since <= stamp < before
            ][-limit:]
        else:
            with self.db() as db:
                rows = db.execute(
                    """SELECT role,content,message FROM history WHERE room=? AND scope=?
                    AND created<? ORDER BY created DESC,seq DESC LIMIT ?""",
                    (room.key, scope, before, limit),
                ).fetchall()[::-1]
        inputs.update(row[2] for row in rows)
        return [{"role": role, "content": content} for role, content, _ in rows]


@lru_cache(maxsize=1)
def get_assistant() -> Assistant:
    """Share routing and cancellations across the plugin and authenticated API."""
    return Assistant(StarTools.get_data_dir(PLUGIN_NAME) / "assistant.sqlite3")

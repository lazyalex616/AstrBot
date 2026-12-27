"""Conversation routing, job cancellation and memory for AstrWeave Assistant."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from collections import OrderedDict, deque
from contextlib import closing
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from astrbot.api.star import StarTools

PLUGIN_NAME = "astrbot_plugin_astrweave"
Instructions = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=12000)
]

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
]
Names = Annotated[list[Name], Field(max_length=256)]
OptionalName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)]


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
    rules: list[Rule] = Field(max_length=2000)

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        """Reject ambiguous edits instead of taking an arbitrary first match."""
        if len({(r.platform_id, r.session_id) for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate platform and session")
        return self

    def match(self, platform: str, session: str) -> Rule | None:
        """A disabled specific rule also overrides an enabled wildcard."""
        fallback = None
        for rule in self.rules:
            if rule.platform_id == platform:
                if rule.session_id == session:
                    return rule
                if rule.session_id == "*":
                    fallback = rule
        return fallback


@dataclass(frozen=True)
class Room:
    platform_id: str
    session_id: str
    account: str
    private: bool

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
        self.tasks: dict[str, asyncio.Task] = {}
        self.sending: set[str] = set()
        self.refresh: set[str] = set()
        self.batches: dict[Room, Batch] = {}
        self.rooms: dict[str, Room] = {}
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
            row = db.execute("SELECT body FROM config WHERE id=1").fetchone()
            if row:
                self.settings = Settings.model_validate_json(row[0])

    def save(self, settings: Settings) -> None:
        """Invalidate stale work and flag eligible direct turns for revalidation."""
        if settings.revision != self.settings.revision:
            raise ConflictError
        updated = settings.model_copy(update={"revision": settings.revision + 1})
        with closing(sqlite3.connect(self.path)) as db, db:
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
        self.buffer.clear()
        self.windows.clear()
        for room, batch in list(self.batches.items()):
            rule = updated.match(room.platform_id, room.session_id)
            if (
                not updated.enabled
                or not rule
                or not rule.admits(batch.events[0].get_sender_id())
            ):
                batch.invalid = True
            batch.close.set()
        for job_id in list(self.tasks):
            room = self.rooms[job_id]
            old = previous.match(room.platform_id, room.session_id)
            new = updated.match(room.platform_id, room.session_id)
            active = self.jobs[job_id].state == "running"
            self.cancel(job_id)
            if (
                active
                and new
                and old
                and updated.enabled
                and new.enabled
                and (
                    new.persona_id != old.persona_id
                    or (old.mode != "mention" and new.mode == "mention")
                    or (old.mode == "chat" and new.mode == "aware")
                )
            ):
                self.refresh.add(job_id)

    def start(self, room: Room) -> Job:
        """Track one interruptible request without exposing its prompt."""
        job = Job(uuid.uuid4().hex, room.platform_id, room.session_id, int(time.time()))
        self.jobs[job.id] = job
        self.rooms[job.id] = room
        while len(self.jobs) > 100:
            for old in list(self.jobs):
                if old not in self.tasks and old != job.id:
                    del self.jobs[old]
                    break
            else:
                break
        return job

    def cancel(self, job_id: str) -> bool:
        """Discard pending output. A send already in flight cannot be undone."""
        self.refresh.discard(job_id)
        task = self.tasks.get(job_id)
        if not task or task.done():
            return False
        self.jobs[job_id].state = "uncertain" if job_id in self.sending else "cancelled"
        task.cancel()
        return True

    def clear(self, target: Target) -> None:
        """Remove history across personas, retaining anti-replay receipts."""
        for room, batch in list(self.batches.items()):
            if room.platform_id == target.platform_id and target.session_id in {
                "*",
                room.session_id,
            }:
                batch.invalid = True
                batch.close.set()
        for room, scope in list(self.buffer):
            if room.platform_id == target.platform_id and target.session_id in {
                "*",
                room.session_id,
            }:
                del self.buffer[room, scope]
        for job_id, room in list(self.rooms.items()):
            if room.platform_id == target.platform_id and target.session_id in {
                "*",
                room.session_id,
            }:
                self.cancel(job_id)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "DELETE FROM history WHERE platform=? AND (?='*' OR session=?)",
                (target.platform_id, target.session_id, target.session_id),
            )

    def claim(self, room: Room, message: str) -> bool:
        """Commit before processing. An ambiguous delivery is never retried."""
        now = int(time.time())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM receipts WHERE seen < ?", (now - 30 * 86400,))
            return (
                db.execute(
                    "INSERT OR IGNORE INTO receipts(room,message,seen) VALUES(?,?,?)",
                    (room.key, message, now),
                ).rowcount
                == 1
            )

    def recall(self, room: Room, message: str) -> None:
        """Handle out-of-order recalls and invalidate replies using room context."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO receipts VALUES(?,?,?,1)",
                (room.key, message, int(time.time())),
            )
            db.execute(
                "DELETE FROM history WHERE room=? AND message=?", (room.key, message)
            )
        for (current, scope), queue in list(self.buffer.items()):
            if current == room:
                self.buffer[current, scope] = deque(
                    (row for row in queue if row[1] != message), maxlen=queue.maxlen
                )
        for job_id, current in list(self.rooms.items()):
            if current == room:
                self.cancel(job_id)

    def recalled(self, room: Room, message: str) -> bool:
        """Check a quote even when its original arrived before the bot did."""
        with closing(sqlite3.connect(self.path)) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM receipts WHERE room=? AND message=? AND recalled=1",
                    (room.key, message),
                ).fetchone()
            )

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
    ) -> None:
        """Limit retained text and never record media paths or provider details."""
        if not persist:
            key = (room, scope)
            self.buffer.setdefault(key, deque(maxlen=100)).append(
                (created, message, role, content[:4000])
            )
            self.buffer.move_to_end(key)
            if len(self.buffer) > 256:
                self.buffer.popitem(last=False)
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO history(platform,session,room,scope,message,role,content,created) VALUES(?,?,?,?,?,?,?,?)",
                (
                    room.platform_id,
                    room.session_id,
                    room.key,
                    scope,
                    message,
                    role,
                    content[:4000],
                    created,
                ),
            )
            db.execute(
                """DELETE FROM history WHERE room=? AND scope=? AND seq <=
                       (SELECT seq FROM history WHERE room=? AND scope=? ORDER BY seq DESC LIMIT 1 OFFSET 1000)""",
                (room.key, scope, room.key, scope),
            )

    def quoted_text(self, room: Room, scope: str, message: str, before: float) -> str:
        """Look up an ID-only quote within the authorized history, never globally."""
        for stamp, original, role, content in reversed(
            self.buffer.get((room, scope), ())
        ):
            if stamp < time.time() - 3600 or stamp >= before:
                continue
            if original == message and role == "user":
                return content
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT content FROM history WHERE room=? AND scope=? AND message=? AND role='user' AND created<?",
                (room.key, scope, message, before),
            ).fetchone()
        return row[0] if row else ""

    def search(
        self, room: Room, scope: str, query: str, current: str, before: float
    ) -> list[dict]:
        """Search a literal phrase in earlier local turns under this policy."""
        if not query.strip():
            return []
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                """SELECT role,content,created FROM history
                WHERE room=? AND scope=? AND message!=? AND created<?
                AND instr(lower(content),lower(?))>0 ORDER BY seq DESC LIMIT 6""",
                (room.key, scope, current, before, query.strip()[:160]),
            ).fetchall()
        return [
            {"role": role, "content": text[:1600], "timestamp": stamp}
            for role, text, stamp in rows
        ]

    def recent(
        self, room: Room, scope: str, limit: int, *, persist: bool, before: float
    ) -> list[dict]:
        """Read only this account, room and policy's text history."""
        if not limit:
            return []
        if not persist:
            since = time.time() - 3600
            return [
                {"role": role, "content": content}
                for stamp, _, role, content in sorted(
                    self.buffer.get((room, scope), ())
                )
                if since <= stamp < before
            ][-limit:]
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT role,content FROM history WHERE room=? AND scope=? AND created<? ORDER BY created DESC,seq DESC LIMIT ?",
                (room.key, scope, before, limit),
            ).fetchall()
        return [{"role": role, "content": content} for role, content in reversed(rows)]


@lru_cache(maxsize=1)
def get_assistant() -> Assistant:
    """Share routing and cancellations across the plugin and authenticated API."""
    return Assistant(StarTools.get_data_dir(PLUGIN_NAME) / "assistant.sqlite3")

"""What went wrong, named, and who knows (docs/problems.md).

A problem is something that did not go as it should: a message the channel did not deliver, a
payment declined after the turn, an app's own rule that said no. meydan names its own (a kind
under its prefixes, e.g. `message.not_delivered`); an app names its own under its name:

    CAPACITY_FULL = problems.kind("myapp.capacity_full", about="no place left in the event")

Every problem is written down (`record`), so the team sees it in meydan.observe. Who else knows
is the app's policy, one line per kind:

    policy = problems.Policy({
        "message.not_delivered": problems.Known(agent="note"),
        "myapp.*": problems.Known(agent="note"),
    })

`agent="note"`: the agent reads it in the conversation, at its time, as a note the system adds
(meydan.agent). A kind the policy doesn't name: the agent doesn't know.
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import Connection, exists, insert, select

from meydan.runtime.tables import PROBLEM_SOURCES, RuntimeTables

Source = Literal["model", "channel", "provider", "app"]
_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


@dataclass(frozen=True)
class Kind:
    """A kind of problem: its dotted name (the owner's prefix first) and, in a few words, what
    it means; `about` is what an agent reads in a note."""

    name: str
    about: str = ""

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise ValueError(
                f"problem kind {self.name!r}: lowercase dotted words, the owner's prefix first "
                '(e.g. "myapp.capacity_full")'
            )

    def error(self, subject: str | None = None, **detail: Any) -> "ProblemError":
        """This problem as an exception, to raise where it happens."""
        return ProblemError(self, subject, detail)


class ProblemError(Exception):
    """A problem raised in code: its kind, what it is about, details for the team."""

    def __init__(self, kind: Kind, subject: str | None = None, detail: dict | None = None):
        super().__init__(f"{kind.name}" + (f" ({subject})" if subject else ""))
        self.kind, self.subject, self.detail = kind, subject, detail or {}


KINDS: dict[str, Kind] = {}
_PREFIX = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*\.\*$")


def kind(name: str, about: str = "") -> Kind:
    """Declare a kind of problem once, where it belongs. Declaring one name twice with other
    words is a mistake (two meanings for one name)."""
    k = Kind(name, about)
    if KINDS.get(name, k) != k:
        raise ValueError(f"problem kind {name!r} is declared twice, with other words")
    KINDS[name] = k
    return k


# meydan's own.
NOT_DELIVERED = kind(
    "message.not_delivered",
    about="the channel did not deliver this message; they have not seen it",
)


def record(
    conn: Connection,
    tables: RuntimeTables,
    problem: Kind,
    *,
    source: Source = "app",
    subject: str | None = None,
    conversation_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
    detail: Mapping[str, Any] | None = None,
) -> uuid.UUID:
    """Write a problem down, in the caller's transaction. `conversation_id` places it in a
    conversation (where an agent may read it); `message_id` is our message it is about."""
    if source not in PROBLEM_SOURCES:
        raise ValueError(f"source {source!r}: one of {', '.join(PROBLEM_SOURCES)}")
    return conn.execute(
        insert(tables.problems)
        .values(
            kind=problem.name, source=source, subject=subject, conversation_id=conversation_id,
            message_id=message_id, detail=dict(detail) if detail else None,
        )
        .returning(tables.problems.c.id)
    ).scalar_one()  # fmt: skip


def not_delivered(
    conn: Connection, tables: RuntimeTables, message: Mapping[str, Any], reason: str | None
) -> uuid.UUID | None:
    """Our message (an outbox row) did not reach the person: written down once per message, so a
    receipt the channel sends twice is one problem."""
    p = tables.problems
    if conn.scalar(select(exists().where(p.c.message_id == message["id"]))):
        return None
    return record(
        conn, tables, NOT_DELIVERED, source="channel", conversation_id=message["conversation_id"],
        message_id=message["id"], detail={"channel": message["channel"], "reason": reason},
    )  # fmt: skip


@dataclass(frozen=True)
class Known:
    """Who knows of a problem besides the team. `agent="note"`: the agent reads it."""

    agent: Literal["note"] | None = None


@dataclass(frozen=True)
class Policy:
    """The app's word on who knows of each kind: exact names, or a prefix with `.*`
    ("myapp.*"); the exact name wins, then the longest prefix. Not named: nobody but the team."""

    rules: Mapping[str, Known] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in self.rules:
            if not (_NAME.match(name) or _PREFIX.match(name)):
                raise ValueError(f"policy {name!r}: a kind's name, or a prefix ending in .*")

    def of(self, name: str) -> Known:
        if name in self.rules:
            return self.rules[name]
        prefixes = [p for p in self.rules if p.endswith(".*") and name.startswith(p[:-1])]
        return self.rules[max(prefixes, key=len)] if prefixes else Known()

    def agent_notes(self) -> bool:
        """Whether any kind is a note to the agent (else the transcript needn't look)."""
        return any(k.agent == "note" for k in self.rules.values())


def about(name: str) -> str:
    """What a kind means, for a note: meydan's own words, or an app's kind's `about` once it was
    declared with `kind(...)` in a module that has been imported."""
    found = KINDS.get(name)
    return found.about if found else name


__all__ = [
    "NOT_DELIVERED",
    "Known",
    "Kind",
    "Policy",
    "ProblemError",
    "about",
    "kind",
    "not_delivered",
    "record",
]

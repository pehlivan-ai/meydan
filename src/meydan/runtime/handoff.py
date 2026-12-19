"""Handing off: the agent leaves a conversation to a person, for a time or until given back.

The hold is the same one a takeover uses (`operator_holds`), held by `AGENT`: while it lasts the
worker answers nothing, and a person on the team who writes takes it over. docs/handoff.md.

Asked inside a turn, it is done where the turn is recorded (worker), never by the tool: the hold
and the reply commit together, and a tool waiting on rows its own turn holds would never return.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from meydan import conversations
from meydan.bus import emit
from meydan.runtime.follow_up import follow_up
from meydan.runtime.tables import RuntimeTables
from meydan.runtime.types import _clock

AGENT = "agent"  # who holds a conversation the agent handed off (a person's hold names them)
# The fact (meydan.bus): subject_id is the conversation, data {"name", "note", "until"}.
HANDED_OFF = "conversation.handoff"
AND = " · "  # between the notes of two handoffs asked in one turn
WHY = "handed off: "  # a follow-up set by a handoff begins with this


@dataclass(frozen=True)
class Handoff:
    """One way to hand a conversation to a person, as an app declares it. meydan has none of its
    own: the names and reasons are the app's.

    `name`: what the team reads. `description`: when to choose it, read by the agent (only needed
    where the agent chooses, `meydan.handoff.handoff_tool`). `wait`: how long ("10m", "2h")
    before the agent goes on if nobody came; None: until a person gives it back. `silent`: the
    turn's reply is not sent, so a person can be the first to answer (only with `wait`)."""

    name: str
    description: str = ""
    wait: str | None = None
    silent: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip() or len(self.name) > 60:
            raise ValueError(f"a handoff's name is 1 to 60 characters: {self.name!r}")
        if self.silent and self.span is None:
            raise ValueError(
                f"handoff {self.name!r}: silent needs a wait. Without one, a person nobody answers "
                "never hears anything"
            )
        if self.span is not None and self.span <= timedelta(0):
            raise ValueError(
                f"handoff {self.name!r}: wait is a time ('10m'); leave it out for none"
            )

    @property
    def span(self) -> timedelta | None:
        from meydan.timing import duration  # noqa: PLC0415 (timing imports the runtime)

        return duration(self.wait)


@dataclass(frozen=True)
class HandedOff:
    """A handoff that was made: its name and what the person should know."""

    name: str
    note: str = ""


def place(
    conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, kind: Handoff, note: str = ""
) -> bool:
    """Leave the conversation to the team, in this transaction. False: a person has it already
    (or is taking it now), and nothing changes."""
    # The lock a takeover takes first. Not waited for: one in progress may be waiting for rows
    # this transaction holds, and it is a person taking the conversation, which is the point.
    lock = func.pg_try_advisory_xact_lock(func.hashtextextended(f"operator:{conversation_id}", 0))
    if not conn.scalar(select(lock)):
        return False
    h, i = t.operator_holds, t.inbox
    # The wall clock: the transaction of a turn began before the model thought.
    now = conn.scalar(select(_clock()))
    until = now + kind.span if kind.span is not None else None
    note = note.strip()[:500]
    values = {"taken_by": AGENT, "until": until, "at": now, "handoff": kind.name,
              "handoff_note": note or None}  # fmt: skip
    placed = conn.scalar(
        insert(h)
        .values(conversation_id=conversation_id, **values)
        .on_conflict_do_update(
            index_elements=[h.c.conversation_id],
            set_=values,
            where=or_(h.c.until <= now, h.c.taken_by == AGENT),
        )
        .returning(h.c.conversation_id)
    )
    if placed is None:
        return False
    if until is not None:
        # Nothing of theirs waits (the reply went): the agent looks again when the time is up. A
        # message that waits gets its turn then by itself, and one that arrives drops this.
        waits = exists().where(i.c.conversation_id == conversation_id, i.c.processed_at.is_(None))
        if not conn.scalar(select(waits)):
            follow_up(conn, t, conversation_id, until, WHY + kind.name)
    cv = t.conversations
    channel = conn.scalar(select(cv.c.channel).where(cv.c.id == conversation_id))
    ends = until.isoformat() if until else None
    emit(conn, t, HANDED_OFF, subject_id=conversation_id, channel=channel,
         data={"name": kind.name, "note": note, "until": ends})  # fmt: skip
    conversations.changed(conn, t, conversation_id, conversations.TAKEOVER,
                          {"taken_by": AGENT, "until": until, "handoff": kind.name})  # fmt: skip
    return True


def came_back(
    conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, since: datetime | None
) -> HandedOff | None:
    """The handoff that ended with nobody writing, when what waits now waited through it (`since`:
    when the first waiting message arrived; None: nothing waits, the agent looks again)."""
    h = t.operator_holds
    row = conn.execute(
        select(h.c.handoff, h.c.handoff_note).where(
            h.c.conversation_id == conversation_id,
            h.c.handoff.is_not(None),
            h.c.until <= _clock(),
            *([h.c.until >= since] if since is not None else []),
        )
    ).first()
    return HandedOff(row.handoff, row.handoff_note or "") if row else None


def waited(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, since: datetime) -> bool:
    """Whether what waits now (`since`: when the first of it arrived) already waited through a hold
    that ended: the agent's handoff, or a person who had the conversation and gave it back."""
    h = t.operator_holds
    ended = (h.c.conversation_id == conversation_id, h.c.until <= _clock(), h.c.until >= since)
    return bool(conn.scalar(select(exists().where(*ended))))


def both(a: tuple[Handoff, str], b: tuple[Handoff, str]) -> tuple[Handoff, str]:
    """Two handoffs asked in one turn are one: the longer wait, and both notes."""
    far = timedelta.max
    kind = a[0] if (a[0].span or far) >= (b[0].span or far) else b[0]
    notes = [*a[1].split(AND), b[1].strip()]
    return kind, AND.join(dict.fromkeys(n for n in notes if n))


__all__ = ["AGENT", "HANDED_OFF", "HandedOff", "Handoff", "both", "came_back", "place", "waited"]

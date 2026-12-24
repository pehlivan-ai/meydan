"""Someone waits: a person wrote and nobody answered them for too long, whatever the reason.

A conversation someone on the team holds and forgot, a handoff, a turn that keeps failing, a bug:
each has its own cure, and this does not ask which it is. It reads one thing, whether what they
wrote was answered, and states it once as the fact `person.waiting` (meydan.bus), so the team
hears it before the person gives up. `RuntimeConfig.waiting_after` turns it on. docs/waiting.md.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, and_, exists, func, or_, select

from meydan.bus import emit
from meydan.channels.base import describe, seen_kind
from meydan.runtime.handoff import AGENT
from meydan.runtime.tables import RuntimeTables
from meydan.runtime.types import _clock

# subject_id is the conversation; data {"since", "messages", "held_by"}. Once for one
# wait, and once more if it changes hands (given back to the agent, and still no answer).
WAITING = "person.waiting"
NEVER_REACHED = ("superseded", "cancelled", "failed", "dead")


@dataclass(frozen=True)
class Waiting:
    """A person whose messages nobody answered."""

    conversation_id: uuid.UUID
    channel: str
    since: datetime  # when the first unanswered message arrived
    messages: int  # how many they wrote since
    held_by: str | None  # who has the conversation (a person, or "agent"); None: the agent's
    name: str | None
    said: str  # their newest message, as a transcript reads it
    first: uuid.UUID  # the first unanswered message


def given_up_unanswered(t: RuntimeTables):
    """A SQL condition on the inbox: a turn gave up on this message, and no reply went since."""
    i, o = t.inbox, t.outbox
    replied = exists().where(
        o.c.conversation_id == i.c.conversation_id,
        o.c.created_at > i.c.received_at,
        o.c.author.in_(("agent", "staff")),
        o.c.status.not_in(NEVER_REACHED),
    )
    # `is_not(None)` first: without an error LIKE says NULL, not false, and Postgres then goes on to
    # look for a reply to every message there ever was.
    return and_(i.c.error.is_not(None), i.c.error.like("gave up%"), ~replied)


def waiting(
    conn: Connection,
    t: RuntimeTables,
    after: timedelta = timedelta(0),
    *,
    channel: str | None = None,
    conversation_id: uuid.UUID | None = None,
) -> list[Waiting]:
    """Who has waited at least `after`, the longest first. Unanswered: no turn and no person took
    the message, or a turn gave up on it and no reply went since. Once a hold ended (given back,
    or its time was up), the time runs from there. A handoff with `wait` still in force is not
    waiting: it ends by itself."""
    i, h = t.inbox, t.operator_holds
    open_ = or_(i.c.processed_at.is_(None), given_up_unanswered(t))
    where = [open_]
    if channel is not None:
        where.append(i.c.channel == channel)
    if conversation_id is not None:
        where.append(i.c.conversation_id == conversation_id)
    rows = conn.execute(
        select(i.c.id, i.c.conversation_id, i.c.channel, i.c.received_at, i.c.sender_name,
               i.c.kind, i.c.payload, i.c.text, h.c.taken_by, h.c.until,
               func.coalesce(or_(h.c.until.is_(None), h.c.until > _clock()), False).label("held"))
        .outerjoin(h, h.c.conversation_id == i.c.conversation_id)
        .where(*where).order_by(i.c.received_at, i.c.id)
    ).all()  # fmt: skip
    now = conn.scalar(select(_clock()))
    by: dict[uuid.UUID, list] = {}
    for r in rows:
        by.setdefault(r.conversation_id, []).append(r)
    out = []
    for key, rs in by.items():
        first = rs[0]
        held = first.held and first.taken_by is not None
        if held and first.taken_by == AGENT and first.until is not None:
            continue
        ended = first.until if not held and first.until is not None else first.received_at
        if now - max(first.received_at, ended) < after:
            continue
        out.append(
            Waiting(
                conversation_id=key,
                channel=first.channel,
                since=first.received_at,
                messages=len(rs),
                held_by=first.taken_by if held else None,
                name=next((r.sender_name for r in reversed(rs) if r.sender_name), None),
                said=describe(seen_kind(rs[-1].kind, rs[-1].payload), rs[-1].text),
                first=first.id,
            )
        )
    return out


def tell(
    conn: Connection, t: RuntimeTables, after: timedelta, *, channel: str | None = None
) -> int:
    """State `person.waiting` for each wait not stated yet. Returns how many were new."""
    new = 0
    for w in waiting(conn, t, after, channel=channel):
        data = {"since": w.since.isoformat(), "messages": w.messages, "held_by": w.held_by}
        new += (
            emit(conn, t, WAITING, key=f"{w.first}:{w.held_by or ''}", subject_id=w.conversation_id,
                 channel=w.channel, data=data)
            is not None
        )  # fmt: skip
    return new


__all__ = ["WAITING", "Waiting", "tell", "waiting"]

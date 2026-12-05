"""Reaching a person outside a turn: where they last wrote, and whether we may write freely there.

The reply window runs from when the person wrote (the channel's timestamp, `sent_at`), not from
when the message reached us: a channel may deliver hours late (WhatsApp redelivering after an
outage), and its window has closed by its own clock. `wrote_at` is the earlier of the two.

A message we start (a payment card, a reminder, a confirmation) goes where the person last wrote
to us: that conversation, from the endpoint they wrote to, to the address they wrote from. Inside
the channel's reply window (meydan/rules.py: WhatsApp 24 hours) it may be free-form; outside it,
only what the channel allows instead (an approved template). `busy` says a turn is about to run or
running in a conversation (a message of theirs not yet answered): a message we start then waits,
so it follows the agent's reply instead of cutting into it (meydan.pay.notices).
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.sql.elements import ColumnElement

from meydan.runtime.tables import RuntimeTables


def wrote_at(inbox: Any) -> ColumnElement[Any]:
    """When the person wrote a message: the channel's timestamp, never later than its arrival."""
    return func.least(inbox.c.sent_at, inbox.c.received_at)


@dataclass(frozen=True)
class Reach:
    channel: str
    conversation_id: uuid.UUID
    identity_id: uuid.UUID | None  # the address they wrote from
    to: str  # our endpoint they wrote to: we write from it
    sender: str  # their address on the channel: we write to it
    last_at: datetime  # when they wrote their last message (wrote_at)
    window_open: bool  # free-form allowed now


def reach(
    conn: Connection,
    t: RuntimeTables,
    rules: Any,
    actor_id: uuid.UUID,
    *,
    channel: str | None = None,
) -> Reach | None:
    """Where this person last wrote to us (on `channel`, or any), through an address they hold
    (an active claim). None if they never wrote. `rules`: the runtime's (`Runtime.rules`)."""
    i, c = t.inbox, t.claims
    q = (
        select(
            i.c.channel, i.c.conversation_id, i.c.sender_identity_id, i.c.to, i.c.sender,
            wrote_at(i).label("wrote_at"), func.now().label("now"),
        )
        .join(c, c.c.identity_id == i.c.sender_identity_id)
        .where(c.c.actor_id == actor_id, c.c.state == "active", c.c.valid_to.is_(None))
        .order_by(wrote_at(i).desc())
        .limit(1)
    )  # fmt: skip
    if channel is not None:
        q = q.where(i.c.channel == channel)
    last = conn.execute(q).first()
    if last is None:
        return None
    window = rules.of(last.channel).reply_window
    return Reach(
        channel=last.channel, conversation_id=last.conversation_id,
        identity_id=last.sender_identity_id, to=last.to, sender=last.sender,
        last_at=last.wrote_at,
        window_open=window is None or last.now - last.wrote_at <= window,
    )  # fmt: skip


def reach_many(
    conn: Connection,
    t: RuntimeTables,
    rules: Any,
    actor_ids: Iterable[uuid.UUID],
    *,
    channel: str | None = None,
) -> dict[uuid.UUID, Reach]:
    """`reach` for many people in one query: each one's last message (on `channel`, or any),
    keyed by actor. Someone who never wrote is not in the result."""
    ids = list(dict.fromkeys(actor_ids))
    if not ids:
        return {}
    i, c = t.inbox, t.claims
    q = (
        select(
            c.c.actor_id, i.c.channel, i.c.conversation_id, i.c.sender_identity_id, i.c.to,
            i.c.sender, wrote_at(i).label("wrote_at"), func.now().label("now"),
        )
        .join(c, c.c.identity_id == i.c.sender_identity_id)
        .where(c.c.actor_id.in_(ids), c.c.state == "active", c.c.valid_to.is_(None))
        .ext(distinct_on(c.c.actor_id))
        .order_by(c.c.actor_id, wrote_at(i).desc())
    )  # fmt: skip
    if channel is not None:
        q = q.where(i.c.channel == channel)
    out = {}
    for last in conn.execute(q):
        window = rules.of(last.channel).reply_window
        out[last.actor_id] = Reach(
            channel=last.channel, conversation_id=last.conversation_id,
            identity_id=last.sender_identity_id, to=last.to, sender=last.sender,
            last_at=last.wrote_at,
            window_open=window is None or last.now - last.wrote_at <= window,
        )  # fmt: skip
    return out


def busy(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID) -> bool:
    """Whether a turn will run or is running in this conversation: a message of theirs there is
    not answered yet (the worker marks it processed when its turn's reply is queued)."""
    i = t.inbox
    q = select(i.c.id).where(i.c.conversation_id == conversation_id, i.c.processed_at.is_(None))
    return conn.execute(q.limit(1)).first() is not None


__all__ = ["Reach", "busy", "reach", "reach_many", "wrote_at"]

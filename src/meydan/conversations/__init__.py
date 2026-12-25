"""Conversations as live data: every change a console shows, as it happens (docs/conversations.md).

The runtime publishes each change of a conversation in the transaction that makes it: a message
in or out, a delivery status (the ticks), a turn, a takeover, a read mark. Each event's key is
the conversation and its version is the conversation's own (`conversations.version`, raised by
`changed`), so a console that loaded a conversation at version 12 applies only what is newer
(meydan.live's contract). Events carry ids and statuses, never text or addresses: a console reads
those through the routes that check and audit what they show.

`thinking` (a turn started) is ephemeral, with no version: missing it costs nothing, a turn's end
is a versioned event. Who on the team is looking or writing is meydan.live's presence at the place
"conversation" (`presence.conversation.join | update | leave`, the key the conversation's id):
tied to each person's stream, said only when it changes, and the name is the server's.

    changed(conn, t, conversation_id, MESSAGE, {...})  # the one seam the runtime publishes through
    statuses(conn, t, rows)                             # rows of UPDATE outbox ... RETURNING
"""

import logging
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, func, select, update

from meydan import live

if TYPE_CHECKING:  # only a type: meydan.runtime imports this module
    from meydan.runtime.tables import RuntimeTables

log = logging.getLogger(__name__)

PREFIX = "conversation"
MESSAGE = (
    "conversation.message"  # {message: "in:<id>" | "out:<id>", direction, author, status?, turn?}
)
STATUS = "conversation.status"  # {message: "out:<id>", status}
TURN = "conversation.turn"  # {turn, status}: replied | failed | gave_up | superseded
THINKING = "conversation.thinking"  # {turn}: a turn started (no version)
TAKEOVER = "conversation.takeover"  # {taken_by, until}
HANDBACK = "conversation.handback"  # {}
READ = "conversation.read"  # {reader}
PLACE = "conversation"  # meydan.live presence: who on the team is at a conversation
PRESENCE = f"presence.{PLACE}"  # presence.conversation.join | update | leave, {state: {doing}}

DOING = ("viewing", "writing", "left")


OWN = (MESSAGE, STATUS)  # what a person hears of their own conversations
AGENT = (TURN, THINKING)  # heard only with agent details


def hears(sees_all: bool, agent_details: bool, own: set[str]):
    """Which events a reader hears: everyone's (turns only with agent details, presence only within
    the team), or messages and ticks of their own conversations (ids as text). Pure: run for each
    event in the event loop."""

    def allow(e: live.Event) -> bool:
        if not sees_all:
            return e.key in own and e.name in OWN
        return agent_details or e.name not in AGENT

    return allow


def changed(
    conn: Connection,
    t: "RuntimeTables",
    conversation_id: uuid.UUID,
    name: str,
    data: dict[str, Any] | None = None,
    *,
    message_at: datetime | None = None,
) -> live.Event:
    """Raise the conversation's version and publish `name` with it, in this transaction.
    `message_at`: when a message was stored in it, which moves it up in the list.

    Call it only where the transaction is short: the version's row stays locked until commit
    (a turn publishes at its commit stage, never while the model thinks)."""
    cv = t.conversations
    values: dict[str, Any] = {"version": cv.c.version + 1}
    if message_at is not None:  # never back: another transaction may have stored a newer one
        values["last_message_at"] = func.greatest(cv.c.last_message_at, message_at)
    version = conn.scalar(
        update(cv).where(cv.c.id == conversation_id).values(values).returning(cv.c.version)
    )
    if version is None:
        raise LookupError(f"no conversation {conversation_id}")
    return live.publish(conn, name, data, key=conversation_id, version=version)


def statuses(conn: Connection, t: "RuntimeTables", rows: Iterable[Any]) -> None:
    """A status event for each outbox row an UPDATE ... RETURNING (id, conversation_id, status)
    changed."""
    for r in rows:
        changed(conn, t, r.conversation_id, STATUS, {"message": f"out:{r.id}", "status": r.status})


def out_line(conn: Connection, t: "RuntimeTables", row: Any) -> None:
    """A message of ours queued (RETURNING id, conversation_id, status, author, turn_id,
    created_at)."""
    changed(conn, t, row.conversation_id, MESSAGE, {
        "message": f"out:{row.id}", "direction": "out", "author": row.author,
        "status": row.status, "turn": str(row.turn_id) if row.turn_id else None,
    }, message_at=row.created_at)  # fmt: skip


def thinking(engine: Engine, conversation_id: uuid.UUID, turn_id: uuid.UUID) -> None:
    """A turn started (the agent is thinking). Ephemeral: a failure is logged, the turn goes on."""
    try:
        live.publish_now(engine, THINKING, {"turn": str(turn_id)}, key=conversation_id)
    except Exception:  # timeliness, never integrity: the turn does not depend on it
        log.warning("conversations: thinking not published for %s", conversation_id, exc_info=True)


def reader(person: Any) -> str:
    """Whose presence and read marks: whom a service acts for, else the person's own actor."""
    return person.on_behalf_of or str(person.actor_id)


def reader_name(conn: Connection, t: "RuntimeTables", reader_id: str) -> str | None:
    """A reader's name, from the server (never what a browser says): their actor's, or for whom a
    service acts, the team member's it was given (operator.staff_actor)."""
    from meydan.channels.base import Address  # noqa: PLC0415
    from meydan.operator import STAFF  # noqa: PLC0415 (operator imports this module)
    from meydan.runtime import identity  # noqa: PLC0415

    try:
        actor: uuid.UUID | None = uuid.UUID(reader_id)
    except ValueError:
        found = identity.find(conn, t, Address(STAFF, reader_id[:255]))
        actor = identity.owner(conn, t, found) if found else None
    if actor is None:
        return None
    return conn.scalar(select(t.actors.c.name).where(t.actors.c.id == actor))


__all__ = [
    "AGENT",
    "DOING",
    "HANDBACK",
    "MESSAGE",
    "OWN",
    "PLACE",
    "PRESENCE",
    "READ",
    "STATUS",
    "TAKEOVER",
    "THINKING",
    "TURN",
    "changed",
    "hears",
    "out_line",
    "reader",
    "reader_name",
    "statuses",
    "thinking",
]

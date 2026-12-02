"""Conversations as live data: every change a console shows, as it happens (docs/conversations.md).

The runtime publishes each change of a conversation in the transaction that makes it: a message
in or out, a delivery status (the ticks), a turn, a takeover, a read mark. Each event's key is
the conversation and its version is the conversation's own (`conversations.version`, raised by
`changed`), so a console that loaded a conversation at version 12 applies only what is newer
(meydan.live's contract). Events carry ids and statuses, never text or addresses: a console reads
those through the routes that check and audit what they show.

Two are ephemeral, with no version: `thinking` (a turn started) and `presence` (someone on the team
is looking or writing). Missing one costs nothing: a turn's end is a versioned event, and
presence comes again within seconds.

    changed(conn, t, conversation_id, MESSAGE, {...})  # the one seam the runtime publishes through
    statuses(conn, t, rows)                             # rows of UPDATE outbox ... RETURNING
"""

import logging
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, update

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
PRESENCE = "conversation.presence"  # {reader, name, doing, ttl_s} (no version)

DOING = ("viewing", "writing", "left")
PRESENCE_TTL_S = 30  # a tab says it again every ~10 s; a watcher forgets it after this


OWN = (MESSAGE, STATUS)  # what a person hears of their own conversations
AGENT = (TURN, THINKING)  # heard only with agent details


def hears(sees_all: bool, agent_details: bool, own: set[str]):
    """Which events a reader hears: everyone's (turns only with agent details), or messages and
    ticks of their own conversations (ids as text). Pure: run for each event in the event loop."""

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
) -> live.Event:
    """Raise the conversation's version and publish `name` with it, in this transaction.

    Call it only where the transaction is short: the version's row stays locked until commit
    (a turn publishes at its commit stage, never while the model thinks)."""
    cv = t.conversations
    version = conn.scalar(
        update(cv).where(cv.c.id == conversation_id).values(version=cv.c.version + 1)
        .returning(cv.c.version)
    )  # fmt: skip
    if version is None:
        raise LookupError(f"no conversation {conversation_id}")
    return live.publish(conn, name, data, key=conversation_id, version=version)


def statuses(conn: Connection, t: "RuntimeTables", rows: Iterable[Any]) -> None:
    """A status event for each outbox row an UPDATE ... RETURNING (id, conversation_id, status)
    changed."""
    for r in rows:
        changed(conn, t, r.conversation_id, STATUS, {"message": f"out:{r.id}", "status": r.status})


def out_line(conn: Connection, t: "RuntimeTables", row: Any) -> None:
    """A message of ours queued (RETURNING id, conversation_id, status, author, turn_id)."""
    changed(conn, t, row.conversation_id, MESSAGE, {
        "message": f"out:{row.id}", "direction": "out", "author": row.author,
        "status": row.status, "turn": str(row.turn_id) if row.turn_id else None,
    })  # fmt: skip


def thinking(engine: Engine, conversation_id: uuid.UUID, turn_id: uuid.UUID) -> None:
    """A turn started (the agent is thinking). Ephemeral: a failure is logged, the turn goes on."""
    try:
        live.publish_now(engine, THINKING, {"turn": str(turn_id)}, key=conversation_id)
    except Exception:  # timeliness, never integrity: the turn does not depend on it
        log.warning("conversations: thinking not published for %s", conversation_id, exc_info=True)


def presence(
    engine: Engine,
    conversation_id: uuid.UUID,
    reader: str,
    doing: str,
    *,
    name: str | None = None,
    ttl_s: int = PRESENCE_TTL_S,
) -> live.Event:
    """Someone on the team is `viewing` or `writing` this conversation (or has `left`): heard by
    the others for `ttl_s` unless said again."""
    if doing not in DOING:
        raise ValueError(f"doing is one of {DOING}")
    return live.publish_now(
        engine, PRESENCE,
        {"reader": reader[:200], "name": (name or None) and name[:100], "doing": doing,
         "ttl_s": ttl_s},
        key=conversation_id,
    )  # fmt: skip


__all__ = [
    "AGENT",
    "DOING",
    "HANDBACK",
    "MESSAGE",
    "OWN",
    "PRESENCE",
    "PRESENCE_TTL_S",
    "READ",
    "STATUS",
    "TAKEOVER",
    "THINKING",
    "TURN",
    "changed",
    "hears",
    "out_line",
    "presence",
    "statuses",
    "thinking",
]

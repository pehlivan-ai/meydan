"""Following up: the agent looks at a conversation again at a time, unless the person writes first.

A conversation has at most one follow-up (`conversations.follow_up_at`, with why). When it is due
and nothing from the person waits, the worker runs a turn with no new messages, and `Turn.why`
says why it runs. A message from the person drops it: their message decides what comes next.
Whatever chooses the time (a rule, a model, `meydan.timing`) lives outside the runtime and calls
`follow_up`. docs/timing.md.
"""

import uuid
from datetime import datetime

from sqlalchemy import Connection, update

from meydan.runtime.tables import RuntimeTables
from meydan.wake import wake


def follow_up(
    conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, at: datetime, why: str
) -> None:
    """Look at the conversation again at `at` (replacing a follow-up already set)."""
    if at.tzinfo is None:
        raise ValueError("follow_up needs a time with its offset")
    cv = t.conversations
    conn.execute(
        update(cv)
        .where(cv.c.id == conversation_id)
        .values(follow_up_at=at, follow_up_why=why[:500] or None)
    )
    wake(conn, "runtime")


def drop(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID) -> bool:
    """No follow-up for this conversation (the person wrote, or it is no longer wanted). True:
    there was one."""
    cv = t.conversations
    done = conn.execute(
        update(cv)
        .where(cv.c.id == conversation_id, cv.c.follow_up_at.is_not(None))
        .values(follow_up_at=None, follow_up_why=None)
    )
    return done.rowcount > 0

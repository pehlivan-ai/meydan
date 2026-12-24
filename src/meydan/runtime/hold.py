"""Holding a message: its turn runs no sooner than a time someone chose for it.

The worker starts a turn once the latest unanswered message's hold has passed (no hold:
`debounce_s` after it arrived), or once the first has waited `max_wait_s`. Whatever decides the
hold (a rule, a model, an end-of-turn part) lives outside the runtime and calls `hold`.
docs/hold.md.
"""

import uuid
from datetime import timedelta

from sqlalchemy import Connection, exists, func, select, update

from meydan.runtime.tables import RuntimeTables
from meydan.runtime.types import _clock
from meydan.wake import wake


def hold(
    conn: Connection,
    t: RuntimeTables,
    inbox_id: uuid.UUID,
    seconds: float,
    reason: str = "",
    *,
    answer: bool = True,
) -> bool:
    """Hold an unanswered message `seconds` after it arrived (`inbox.reply_after`; 0 releases it
    now). `answer=False`: it opens no turn alone; it is consumed unless other messages of its
    conversation wait (then it joins their turn). False: already answered."""
    i = t.inbox
    waits = select(i.c.conversation_id, i.c.received_at).where(
        i.c.id == inbox_id, i.c.processed_at.is_(None)
    )
    row = conn.execute(waits.with_for_update(skip_locked=True)).first()
    if row is None:
        # Answered, held by a turn now (its lock lasts as long as the model thinks), or locked for
        # a moment by something else ("seen" being written). Only the last is worth waiting for,
        # and a turn is told apart by the conversation's lock (meydan.runtime.worker).
        key = conn.scalar(waits.with_only_columns(i.c.conversation_id))
        if key is None:
            return False
        turn = func.hashtextextended(f"conversation:{key}", 0)
        if not conn.scalar(select(func.pg_try_advisory_xact_lock(turn))):
            return False
        row = conn.execute(waits.with_for_update()).first()
        if row is None:
            return False
    after = row.received_at + timedelta(seconds=max(float(seconds), 0.0))
    values: dict = {"reply_after": after, "hold_reason": reason[:200] or None}
    if not answer:
        others = exists().where(
            i.c.conversation_id == row.conversation_id,
            i.c.processed_at.is_(None),
            i.c.id != inbox_id,
        )
        if not conn.scalar(select(others)):
            values["processed_at"] = _clock()
    conn.execute(update(i).where(i.c.id == inbox_id).values(values))
    wake(conn, "runtime")
    return True

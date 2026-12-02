"""Holding a message: its turn runs no sooner than a time someone chose for it.

The worker starts a turn once the latest unanswered message's hold has passed (no hold:
`debounce_s` after it arrived), or once the first has waited `max_wait_s`. Whatever decides the
hold (a rule, a model, an end-of-turn part) lives outside the runtime and calls `hold`.
docs/hold.md.
"""

import uuid
from datetime import timedelta

from sqlalchemy import Connection, exists, select, update

from meydan.runtime.tables import RuntimeTables
from meydan.runtime.types import _clock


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
    row = conn.execute(
        select(i.c.conversation_id, i.c.received_at)
        .where(i.c.id == inbox_id, i.c.processed_at.is_(None))
        .with_for_update(skip_locked=True)
    ).first()
    if row is None:
        return False  # answered, or a turn holds it now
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
    return True

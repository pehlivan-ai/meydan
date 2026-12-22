"""Review: while someone of the team is in a conversation, the agent's reply waits for them.

They are there, so nothing goes out over their head: the agent writes, they see it before the
person does, and send it, change it or leave it out. Nobody there: it goes at once, as ever. They
leave (or stop doing anything) while it waits: it goes then, so a page left open keeps nobody
waiting. `Runtime(review=Review())` turns it on. docs/review.md.

A reply that waits is a `held` message with `wait="review"` (no message of its own kind, no new
column): the person writes again and it is taken over by the next turn, a takeover cancels it. One
that never went keeps its `wait`, so a console can tell a draft from a reply that failed.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import Connection, func, select, update

from meydan import conversations
from meydan.channels.base import Outbound
from meydan.runtime.tables import RuntimeTables
from meydan.runtime.types import _clock

if TYPE_CHECKING:
    from meydan.runtime.core import Runtime

log = logging.getLogger("meydan.runtime")

REVIEW = "review"  # outbox.wait: held until someone on the team decides, or nobody is there


@dataclass(frozen=True)
class Review:
    """When the agent's reply waits for a person.

    `here`: is someone in this conversation now? None: the team's presence (meydan.live, place
    "conversation"), which a console keeps with `POST /operator/conversations/{id}/presence`.
    `at_most`: a reply that waited this long goes, even if someone is still there. None: it waits
    as long as they are."""

    here: Callable[[uuid.UUID], bool] | None = None
    at_most: timedelta | None = None


@dataclass(frozen=True)
class Chosen:
    """One message to send. `line`: a waiting one ("out:<id>"), as it is, or with `text` in place
    of its words. No `line`: a new message, `text`."""

    line: str | None = None
    text: str | None = None


class NothingWaitsError(Exception):
    """No reply waits any more (it went, the person wrote again, someone else decided), or not the
    one they decided on: read the conversation again."""


def waits(t: RuntimeTables):
    """A SQL condition on the outbox: this message waits for someone on the team."""
    return (t.outbox.c.status == "held") & (t.outbox.c.wait == REVIEW)


def team_is_here(runtime: "Runtime", conversation_id: uuid.UUID) -> bool:
    """Someone of the team is in it (presence, any process). In the event loop."""
    from meydan.live import Presence  # noqa: PLC0415 (extra `api` brings the routes, not this)

    return bool(Presence.of(runtime.engine).at(conversations.PLACE, conversation_id))


def someone_is_here(runtime: "Runtime", conversation_id: uuid.UUID) -> bool:
    """Whether a reply written now waits. In the event loop: presence lives
    there. A check that fails sends it: nobody is kept waiting by a broken check."""
    if runtime.review is None:
        return False
    try:
        if runtime.review.here is not None:
            return runtime.review.here(conversation_id)
        return team_is_here(runtime, conversation_id)
    except Exception:
        log.exception("review: could not tell who is in %s", conversation_id)
        return False


def decide(
    conn: Connection,
    runtime: "Runtime",
    conversation_id: uuid.UUID,
    messages: Sequence[Chosen],
    by: uuid.UUID,
) -> int:
    """Someone on the team (`by`, their actor) says what goes of the reply that waits: `messages`,
    in that order. What is not in them does not go. As the agent wrote it, it stays the agent's;
    with any other words it is theirs (author `staff`). The agent keeps the conversation. Returns
    how many go. NothingWaitsError: nothing waits, or a line that doesn't."""
    t = runtime.t
    rows = _lock(conn, t, conversation_id)
    if not rows:
        raise NothingWaitsError("no reply waits in this conversation")
    of = {f"out:{r.id}": r for r in rows}
    if any(m.line is not None and m.line not in of for m in messages):
        raise NothingWaitsError("a message that doesn't wait any more")
    kept = [of[m.line] for m in messages if m.line is not None and m.text is None]
    if len(kept) == len(messages) and kept == [r for r in rows if r in kept]:
        _cancel(conn, t, [r.id for r in rows if r not in kept])
        _release(conn, runtime, kept, chosen=True)
        return len(kept)
    out = []
    for m in messages:
        said = None if m.line is None else Outbound.from_payload(of[m.line].message)
        if m.text is None:
            out.append(said)
        elif m.text.strip():
            new = Outbound.text_message(m.text.strip())
            out.append(new if said is None or said.kind != "text" else replace(said, text=new.text))
    _cancel(conn, t, [r.id for r in rows])
    first = rows[0]
    runtime.enqueue(
        conn, channel=first.channel, conversation_id=conversation_id,
        from_number=first.from_number, to=first.to,
        recipient_identity_id=first.recipient_identity_id, messages=out,
        author="staff", author_actor_id=by,
    )  # fmt: skip
    return len(out)


def waiting(conn: Connection, runtime: "Runtime") -> dict[uuid.UUID, timedelta]:
    """The conversations where a reply waits for the team, and how long it has."""
    t, o = runtime.t, runtime.t.outbox
    ours = [o.c.channel == runtime.serves] if runtime.serves else []
    found = conn.execute(
        select(o.c.conversation_id, _clock() - func.min(o.c.created_at))
        .where(waits(t), *ours).group_by(o.c.conversation_id)
    )  # fmt: skip
    return {key: age for key, age in found}


async def release_unattended(runtime: "Runtime") -> int:
    """Send the replies that wait where nobody is any more, or that waited `at_most`. Returns how
    many conversations. Run by the runtime's loop, and asked there who is where: presence lives in
    the event loop, not in the threads that talk to the database."""

    def tx(fn, *args):
        with runtime.engine.begin() as conn:
            return fn(conn, *args)

    def go(conn: Connection, key: uuid.UUID) -> bool:
        rows = _lock(conn, runtime.t, key)
        if rows:
            _release(conn, runtime, rows)
        return bool(rows)

    at_most = runtime.review.at_most if runtime.review else timedelta(0)
    n = 0
    for key, age in (await asyncio.to_thread(tx, waiting, runtime)).items():
        late = at_most is not None and age >= at_most
        if late or not someone_is_here(runtime, key):
            n += await asyncio.to_thread(tx, go, key)
    return n


def _lock(conn: Connection, t: RuntimeTables, key: uuid.UUID) -> list:
    o = t.outbox
    return list(
        conn.execute(
            select(o).where(o.c.conversation_id == key, waits(t)).order_by(o.c.id).with_for_update()
        )
    )


def _release(conn: Connection, runtime: "Runtime", rows: Sequence, *, chosen: bool = False) -> None:
    """Now, paced as if queued now. `chosen`: by a person, who saw the conversation: it goes also
    when the other side wrote a moment ago (an agent's reply waits for the next turn then)."""
    t, o, gap = runtime.t, runtime.t.outbox, timedelta()
    for n, r in enumerate(rows):
        if n:
            s = len((r.message or {}).get("text") or "") / runtime.cfg.chars_per_second
            gap += timedelta(seconds=min(s, runtime.cfg.max_bubble_gap_s))
        went = conn.execute(
            update(o).where(o.c.id == r.id)
            .values(status="pending", wait=None, last_error=None, next_attempt_at=_clock() + gap,
                    updated_at=func.now(), **({"created_at": _clock()} if chosen else {}))
            .returning(o.c.id, o.c.conversation_id, o.c.status)
        ).all()  # fmt: skip
        conversations.statuses(conn, t, went)


def _cancel(conn: Connection, t: RuntimeTables, ids: Sequence[uuid.UUID]) -> None:
    if not ids:
        return
    o = t.outbox
    gone = conn.execute(
        update(o).where(o.c.id.in_(ids))
        .values(status="cancelled", last_error="not chosen by the team",
                updated_at=func.now())
        .returning(o.c.id, o.c.conversation_id, o.c.status)
    ).all()  # fmt: skip
    conversations.statuses(conn, t, gone)


__all__ = [
    "REVIEW", "Chosen", "NothingWaitsError", "Review", "decide", "release_unattended",
    "someone_is_here", "waiting", "waits",
]  # fmt: skip

"""Holding a message (meydan.runtime.hold), and replies superseded by a newer message."""

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta

from conftest import T0, msg, receive, runtime
from sqlalchemy import func, select, update

from meydan.channels.base import Outbound
from meydan.observe import acted
from meydan.runtime import Turn, hold


async def echo(turn: Turn):
    return [Outbound.text_message(f"got: {turn.text}")]


async def answered(rt) -> list[str]:
    while await rt.send_once():
        pass
    return [text for _, _, text in rt.channel.sent]


def inbox_id(rt, message_id: str):
    i = rt.t.inbox
    with rt.engine.connect() as c:
        return c.scalar(select(i.c.id).where(i.c.message_id == message_id))


def held(rt, message_id: str, seconds: float, reason: str = "", answer: bool = True) -> bool:
    with rt.engine.begin() as c:
        return hold(c, rt.t, inbox_id(rt, message_id), seconds, reason, answer=answer)


async def test_the_latest_messages_hold_decides_when_the_turn_runs(db):
    rt = runtime(db, echo, debounce_s=0, max_wait_s=120)
    receive(rt, [msg("w1", "hello", T0)])
    held(rt, "w1", 600, "more is coming")
    assert await rt.work_once() == 0
    receive(rt, [msg("w2", "is court 5 free?", T0 + timedelta(seconds=3))])
    held(rt, "w2", 0, "a question")
    assert await rt.work_once() == 1
    assert await answered(rt) == ["got: hello\nis court 5 free?"]
    i = rt.t.inbox
    with rt.engine.connect() as c:
        reasons = c.scalars(select(i.c.hold_reason).order_by(i.c.sent_at)).all()
    assert reasons == ["more is coming", "a question"]


async def test_max_wait_ends_a_turn_however_long_the_hold(db):
    rt = runtime(db, echo, max_wait_s=0)
    receive(rt, [msg("w1", "hello", T0)])
    held(rt, "w1", 600)
    assert await rt.work_once() == 1


async def test_new_messages_start_held_until_something_decides(db):
    rt = runtime(db, echo, debounce_s=0, max_wait_s=120, hold_new_s=600)
    receive(rt, [msg("w1", "hello", T0)])
    assert await rt.work_once() == 0  # nobody decided yet
    held(rt, "w1", 0)
    assert await rt.work_once() == 1


async def test_a_message_that_needs_no_answer_opens_no_turn_alone(db):
    rt = runtime(db, echo, debounce_s=0, max_wait_s=120, hold_new_s=600)
    receive(rt, [msg("w1", "thanks", T0)])
    held(rt, "w1", 0, "thanks", answer=False)
    assert await rt.work_once() == 0
    receive(rt, [msg("w2", "one more thing?", T0 + timedelta(seconds=5))])
    receive(rt, [msg("w3", "thanks", T0 + timedelta(seconds=6))])
    held(rt, "w2", 0)
    held(rt, "w3", 0, "thanks", answer=False)  # joins the one that waits
    assert await rt.work_once() == 1
    assert await answered(rt) == ["got: one more thing?\nthanks"]


async def test_an_answered_message_is_not_held(db):
    rt = runtime(db, echo)
    receive(rt, [msg("w1", "hello", T0)])
    assert await rt.work_once() == 1
    assert held(rt, "w1", 600) is False


def interrupted(rt, times: int, act: bool = False):
    """A handler during which the person writes again, the first `times` turns."""
    turns: list[str] = []

    async def handler(turn: Turn):
        turns.append(turn.text)
        told.append((list(turn.done), list(turn.unsent)))
        if len(turns) <= times:
            n = len(turns)
            receive(rt, [msg(f"late{n}", f"also {n}", T0 + timedelta(seconds=n))])
        if act:
            acted("book")
        return [Outbound.text_message(f"reply to: {turn.text}")]

    told: list = []
    handler.told = told  # type: ignore[attr-defined]
    return handler, turns


async def test_a_message_during_a_turn_supersedes_its_reply(db):
    rt = runtime(db, echo)
    rt.handler, turns = interrupted(rt, times=1)
    receive(rt, [msg("w1", "hello", T0)])
    assert await rt.work_once() == 0  # superseded: nothing sent
    assert await rt.work_once() == 1
    assert turns == ["hello", "hello\nalso 1"]
    assert await answered(rt) == ["reply to: hello\nalso 1"]
    tu = rt.t.turns
    with rt.engine.connect() as c:
        statuses = c.scalars(select(tu.c.status).order_by(tu.c.started_at)).all()
    assert statuses == ["superseded", "replied"]  # the dropped turn's cost is still recorded


async def test_a_burst_is_superseded_at_most_max_supersede_times(db):
    rt = runtime(db, echo, max_supersede=2)
    rt.handler, turns = interrupted(rt, times=10)
    receive(rt, [msg("w1", "hello", T0)])
    assert [await rt.work_once() for _ in range(3)] == [0, 0, 1]
    assert await answered(rt) == ["reply to: hello\nalso 1\nalso 2"]


async def test_a_turn_that_acted_is_superseded_and_the_next_is_told_what_it_did(db):
    rt = runtime(db, echo)
    rt.handler, turns = interrupted(rt, times=1, act=True)
    receive(rt, [msg("w1", "book it", T0)])
    assert await rt.work_once() == 0  # superseded: done, not said
    assert await rt.work_once() == 1  # one reply to everything, knowing what was done
    assert rt.handler.told[1] == (["book"], ["reply to: book it"])
    assert await answered(rt) == ["reply to: book it\nalso 1"]
    o = rt.t.outbox
    with rt.engine.connect() as c:
        statuses = c.scalars(select(o.c.status).order_by(o.c.id)).all()
    assert statuses == ["superseded", "sent"]  # kept, never sent, never in the transcript


async def test_a_reply_not_yet_sent_waits_for_the_next_turn_and_is_handed_over(db):
    told = []

    async def reply(turn: Turn):
        told.append(list(turn.unsent))
        return [Outbound.text_message(f"re: {turn.text}")]

    rt = runtime(db, reply)
    receive(rt, [msg("w1", "court 5?", T0)])
    assert await rt.work_once() == 1  # its reply is queued, not sent yet
    receive(rt, [msg("w2", "or 6", T0 + timedelta(seconds=5))])
    assert await rt.send_once() == 0  # it waits: a newer message is unanswered
    assert await rt.work_once() == 1
    assert told[1] == ["re: court 5?"]
    assert await answered(rt) == ["re: or 6"]


async def test_a_reply_waiting_behind_a_message_that_needs_no_turn_still_goes(db):
    rt = runtime(db, echo)
    receive(rt, [msg("w1", "court 5?", T0)])
    assert await rt.work_once() == 1
    receive(rt, [msg("w2", "ok", T0 + timedelta(seconds=5))])
    with rt.engine.begin() as c:  # decided: nothing to answer (meydan.timing's "nothing")
        hold(c, rt.t, inbox_id(rt, "w2"), 0, "nothing", answer=False)
    assert await answered(rt) == ["got: court 5?"]


async def test_a_hold_is_not_lost_to_the_moment_the_message_is_marked_seen(db):
    """`seen` locks the message's row while it writes `read_at`, side by side with whatever decides
    the hold. The decision was dropped without a word, and the turn ran as if nobody had decided
    (found by test_timing failing now and then on CI, 2026-12-19)."""
    rt = runtime(db, echo)
    receive(rt, [msg("s1", "hi", datetime.now(UTC))])
    i = rt.t.inbox
    with rt.engine.connect() as c:
        row = c.execute(select(i.c.id)).scalar_one()
    locked = threading.Event()

    def seen():
        with rt.engine.begin() as c:
            c.execute(update(i).where(i.c.id == row).values(read_at=func.clock_timestamp()))
            locked.set()
            time.sleep(0.3)

    marking = asyncio.create_task(asyncio.to_thread(seen))
    await asyncio.to_thread(locked.wait)

    def decide():
        with rt.engine.begin() as c:
            return hold(c, rt.t, row, 60, "more is coming")

    assert await asyncio.to_thread(decide)
    await marking
    with rt.engine.connect() as c:
        assert c.scalar(select(i.c.hold_reason)) == "more is coming"

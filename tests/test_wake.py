"""The loops sleep until there is work (meydan.wake): idle costs next to nothing, what is written
is done at once, what waits for a time is done at that time, and a wake-up that is lost, or can't
be heard at all, loses nothing. The slow look is far away (60 s) in these tests unless one is about
it: done within `until`'s 10 s means woken. A machine that stalls for a second breaks no test, so
nothing here is asked to be faster than that, and a wait is measured from before what starts it."""

import asyncio
import contextlib
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeChannel, msg, receive, runtime
from sqlalchemy import event, func, insert, select, text, update

from meydan import live, operator
from meydan.bus import Bus, Later, Subscriber, emit
from meydan.channels.base import Outbound
from meydan.runtime import Runtime, RuntimeConfig
from meydan.runtime.follow_up import follow_up
from meydan.runtime.hold import hold
from meydan.runtime.review import Review
from meydan.wake import Waker, wake, work

NOW = datetime.now(UTC)
FAR = dict(poll_s=60.0, fallback_s=60.0)  # nothing but a wake-up or its time gets work done


async def echo(turn):
    return [Outbound.text_message(f"re: {turn.text}")]


async def until(done, seconds=10.0):
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.01)


async def said(rt, n=1):
    """`n` messages are out and saved. Until it is saved the sender holds the row, and needs this
    event loop to go on: a test that writes to it from here before that waits for itself."""
    o = rt.t.outbox

    def saved():
        with rt.engine.connect() as c:
            return c.scalar(select(func.count()).where(o.c.status == "sent")) >= n

    await until(lambda: len(rt.channel.sent) >= n and saved())


@contextlib.asynccontextmanager
async def not_before(seconds):
    """What is waited for in here is started in here, and takes at least `seconds`."""
    began = time.monotonic()
    yield
    assert time.monotonic() - began > seconds - 0.05


@contextlib.asynccontextmanager
async def running(*loops, engine):
    stop = asyncio.Event()
    tasks = [asyncio.create_task(run(stop)) for run in loops]
    try:
        await asyncio.sleep(1.2)  # started, listening, looked once
        yield
    finally:
        stop.set()
        async with asyncio.timeout(5):  # they stop at once, however long they would sleep
            await asyncio.gather(*tasks)
        await live.Hub.of(engine).close()


@contextlib.contextmanager
def counted(engine):
    seen = []

    def one(conn, cursor, statement, *rest):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", one)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", one)


async def test_idle_asks_the_database_nothing(db):
    rt = runtime(db, echo, FakeChannel(), waiting_after=timedelta(minutes=10))
    rt.review = Review()
    receive(rt, [msg("a1", "hello", NOW)])
    async with running(rt.run, engine=rt.engine):
        await said(rt)
        await asyncio.sleep(1.5)  # "seen", its ticks
        with counted(rt.engine) as statements:
            await asyncio.sleep(4)
        assert statements == []


async def test_a_message_is_answered_as_it_arrives(db):
    rt = runtime(db, echo, FakeChannel(), **FAR)
    async with running(rt.run, engine=rt.engine):
        for n in range(3):
            receive(rt, [msg(f"a{n}", f"hello {n}", NOW)])
            await said(rt, n + 1)


async def test_what_waits_for_a_time_is_done_at_that_time(db):
    rt = runtime(db, echo, FakeChannel(), **FAR)
    async with running(rt.run, engine=rt.engine):
        rt.cfg.debounce_s, rt.cfg.max_wait_s = 1.0, 30.0
        async with not_before(1):  # the wait after a message
            receive(rt, [msg("a1", "hello", NOW)])
            await said(rt)
        async with not_before(1):
            with rt.engine.begin() as c:
                conv = c.scalar(select(rt.t.conversations.c.id))
                at = c.scalar(select(text("clock_timestamp()"))) + timedelta(seconds=1)
                follow_up(c, rt.t, conv, at, "look again")
            await said(rt, 2)


async def test_a_turn_that_failed_is_tried_again_at_its_time(db):
    tries = []

    async def fails_once(turn):
        tries.append(time.monotonic())
        if len(tries) == 1:
            raise RuntimeError("no")
        return [Outbound.text_message("there")]

    rt = runtime(db, fails_once, FakeChannel(), **FAR | {"retry_wait_s": 1})
    async with running(rt.run, engine=rt.engine):
        receive(rt, [msg("a1", "hello", NOW)])
        await said(rt)
    assert tries[1] - tries[0] > 0.95


async def test_a_message_let_go_and_a_conversation_given_back_are_answered_at_once(db):
    rt = runtime(db, echo, FakeChannel(), **FAR | {"hold_new_s": 60, "max_wait_s": 60})
    i = rt.t.inbox
    async with running(rt.run, engine=rt.engine):
        receive(rt, [msg("a1", "hello", NOW)])
        await asyncio.sleep(0.5)
        assert rt.channel.sent == []
        with rt.engine.begin() as c:
            assert hold(c, rt.t, c.scalar(select(i.c.id)), 0)
        await said(rt)
        with rt.engine.begin() as c:
            conv = c.scalar(select(rt.t.conversations.c.id))
            operator.takeover(c, rt.t, conv, "ada")
        receive(rt, [msg("a2", "still there?", NOW)])
        with rt.engine.begin() as c:
            hold(c, rt.t, c.scalar(select(i.c.id).where(i.c.message_id == "a2")), 0)
        await asyncio.sleep(0.5)
        assert len(rt.channel.sent) == 1
        with rt.engine.begin() as c:
            operator.handback(c, rt.t, conv)
        await said(rt, 2)


async def test_a_takeover_that_runs_out_wakes_the_worker(db):
    rt = runtime(db, echo, FakeChannel(), **FAR)
    async with running(rt.run, engine=rt.engine):
        receive(rt, [msg("a1", "hello", NOW)])
        await said(rt)
        async with not_before(1.5):
            with rt.engine.begin() as c:
                conv = c.scalar(select(rt.t.conversations.c.id))
                operator.takeover(c, rt.t, conv, "ada", timedelta(seconds=1.5))
            receive(rt, [msg("a2", "still there?", NOW)])
            await said(rt, 2)


async def test_the_bus_handles_facts_as_they_come_and_later_ones_later(db):
    engine, t = db
    at: dict[str, list[float]] = {"now": [], "delayed": [], "again": []}

    def handler(name, outcome=lambda n: None):
        async def handle(_event):
            at[name].append(time.monotonic())
            return outcome(len(at[name]))

        return handle

    bus = Bus(engine, t, [
        Subscriber("now", ("x",), handler("now")),
        Subscriber("delayed", ("x",), handler("delayed"), delay_s=1),
        Subscriber("again", ("x",), handler("again", lambda n: Later(1) if n == 1 else None)),
    ], **FAR)  # fmt: skip
    async with running(bus.run, engine=engine):
        began = time.monotonic()
        with engine.begin() as c:
            emit(c, t, "x")
        await until(lambda: [len(v) for v in at.values()] == [1, 1, 2])
    assert at["delayed"][0] - began > 0.95
    assert at["again"][1] - at["again"][0] > 0.95


async def test_work_nobody_told_about_is_found_and_said(db, caplog):
    """An app that writes to the tables itself and forgets to wake: late, never lost, and seen."""
    rt = runtime(db, echo, FakeChannel(), poll_s=0.1, fallback_s=2.0)
    receive(rt, [msg("a1", "hello", NOW)])
    async with running(rt.run, engine=rt.engine):
        await said(rt)
        await asyncio.sleep(0.3)
        assert "nobody told" not in caplog.text
        o = rt.t.outbox
        with rt.engine.begin() as c:
            row = dict(c.execute(select(o)).mappings().first())
            new = {k: row[k] for k in ("channel", "conversation_id", "from_number", "to", "seq",
                                       "turn_id", "recipient_identity_id", "message")}  # fmt: skip
            c.execute(insert(o).values(**new, author="system"))
        await said(rt, 2)
        await until(lambda: "sender found work nobody told it about" in caplog.text)


async def test_a_process_that_cannot_hear_looks_often(db, caplog, monkeypatch):
    """Behind a pooler in transaction mode LISTEN succeeds and nothing ever arrives."""
    deaf = live.Hub(live.PostgresTransport(db[0], channel="elsewhere"))
    monkeypatch.setattr(live.Hub, "of", classmethod(lambda cls, *a, **k: deaf))
    rt = runtime(db, echo, FakeChannel(), poll_s=0.2, fallback_s=60.0)
    async with running(rt.run, engine=rt.engine):
        await until(lambda: "no wake-ups arrive" in caplog.text)
        for n in range(2):
            receive(rt, [msg(f"a{n}", "hello", NOW)])
            await said(rt, n + 1)
    assert "nobody told" not in caplog.text


async def test_what_is_written_while_the_connection_is_down_is_found_when_it_is_back(db):
    rt = runtime(db, echo, FakeChannel(), **FAR | {"poll_s": 59.0})
    async with running(rt.run, engine=rt.engine):
        with rt.engine.begin() as c:
            gone = c.scalar(text(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                "WHERE datname = current_database() AND query LIKE 'LISTEN%'"))  # fmt: skip
        assert gone == 1
        receive(rt, [msg("a1", "hello", NOW)])
        await said(rt)


async def test_no_database_to_listen_to_is_tried_again(db, caplog, monkeypatch):
    real, tries = live.Hub.of.__func__, []

    def of(cls, *a, **k):
        tries.append(1)
        if len(tries) == 1:
            raise live.LiveUnavailableError("down")
        return real(cls, *a, **k)

    monkeypatch.setattr(live.Hub, "of", classmethod(of))
    rt = runtime(db, echo, FakeChannel(), poll_s=0.2, fallback_s=60.0)
    async with running(rt.run, engine=rt.engine):
        receive(rt, [msg("a1", "hello", NOW)])
        await said(rt)
        await until(lambda: len(tries) >= 2)
    assert "not listening (down)" in caplog.text


async def test_an_apps_own_loop(db):
    """The same for a table of the app's own: `wake` where it writes, `work` where it works."""
    engine, _ = db
    done, todo = [], []

    async def step():
        n = len(todo)
        done.extend(todo)
        todo.clear()
        return n

    async def run(stop):
        waker = Waker(engine, **FAR)
        await asyncio.gather(
            waker.run(stop), work(waker.bell("jobs", hears=("wake.jobs",)), step, stop)
        )

    async with running(run, engine=engine):
        with contextlib.suppress(ZeroDivisionError), engine.begin() as c:
            todo.append("rolled back")
            wake(c, "jobs")
            raise ZeroDivisionError
        await asyncio.sleep(0.3)
        assert done == []  # never happened: nobody hears of it
        with engine.begin() as c:
            wake(c, "jobs")
        await until(lambda: done)


@pytest.mark.parametrize("what", ["a turn", "a message", "a fact"])
async def test_what_someone_else_held_when_it_came_due_is_done_soon_after(db, what):
    """A claim skips what another transaction holds (SKIP LOCKED), and letting go wakes nobody."""
    done = []

    async def handle(_event):
        done.append(1)

    facts = Subscriber("facts", ("x",), handle, delay_s=1)
    rt = Runtime(*db, FakeChannel(), echo, subscribers=[facts], config=RuntimeConfig(
        debounce_s=0, max_wait_s=0, chars_per_second=1e9, presence="instant", **FAR))  # fmt: skip
    t, o, d = rt.t, rt.t.outbox, rt.t.event_deliveries
    async with running(rt.run, engine=rt.engine):
        receive(rt, [msg("a1", "hello", NOW)])
        await said(rt)
        await asyncio.sleep(0.3)
        with rt.engine.begin() as c:
            conv = c.scalar(select(t.conversations.c.id))
            if what == "a fact":
                emit(c, t, "x")
            if what == "a message":
                row = dict(c.execute(select(o)).mappings().first())
                new = {k: row[k] for k in ("channel", "conversation_id", "from_number", "to",
                                           "seq", "turn_id", "recipient_identity_id",
                                           "message")}  # fmt: skip
                c.execute(insert(o).values(
                    **new, author="system",
                    next_attempt_at=func.clock_timestamp() + timedelta(seconds=1)))  # fmt: skip
                wake(c, "runtime")
        with rt.engine.connect() as other, other.begin():
            if what == "a fact":
                held = select(d).where(d.c.subscriber == "facts").with_for_update()
            elif what == "a message":
                held = select(o).where(o.c.status == "pending").with_for_update()
            else:
                held = select(func.pg_advisory_xact_lock(
                    func.hashtextextended(f"conversation:{conv}", 0)))  # fmt: skip
            assert len(other.execute(held).all()) == 1
            if what == "a turn":
                await asyncio.to_thread(receive, rt, [msg("a2", "again", NOW)])
            await asyncio.sleep(1.5)
            assert (done, len(rt.channel.sent)) == ([], 1)
        await until(lambda: done or len(rt.channel.sent) == 2)


@pytest.mark.parametrize("what", ["a turn", "a message"])
def test_what_comes_due_between_two_queries_is_not_overlooked(db, what):
    """Asking what is due and asking when the next comes due are two queries: what comes due
    between them must be in one of the answers, or the loop sleeps on."""
    rt = runtime(db, echo, FakeChannel(), debounce_s=0.4, max_wait_s=60)
    receive(rt, [msg("a1", "hello", NOW)])
    with rt.engine.begin() as c:
        c.execute(update(rt.t.inbox).values(ingested_at=func.now()))
        if what == "a message":
            c.execute(update(rt.t.inbox).values(processed_at=func.now()))
            i = c.execute(select(rt.t.inbox)).mappings().one()
            at = func.clock_timestamp() + timedelta(seconds=0.4)
            c.execute(insert(rt.t.outbox).values(
                conversation_id=i["conversation_id"], channel=i["channel"], from_number="1",
                to="2", seq=0, author="system", message={}, next_attempt_at=at))  # fmt: skip
    part = rt._worker if what == "a turn" else rt._outbox
    asked = []

    def slow(conn, cursor, statement, *rest):
        if asked:  # before the second query, its time passes
            time.sleep(0.6)
        asked.append(statement)

    event.listen(rt.engine, "before_cursor_execute", slow)
    try:
        due = part.next_due(0.01)
    finally:
        event.remove(rt.engine, "before_cursor_execute", slow)
    assert due is not None and due <= 0.5  # not a clock: what was decided


@pytest.mark.parametrize("what", ["step", "next_due"])
async def test_a_loop_that_fails_goes_on(db, caplog, what):
    engine, _ = db
    calls = []

    async def step():
        calls.append("step")
        if what == "step" and len(calls) == 1:
            raise RuntimeError("no")
        return 0

    def next_due(_since):
        if what == "next_due" and len(calls) == 1:
            raise RuntimeError("no")

    async def run(stop):
        waker = Waker(engine, poll_s=0.1, fallback_s=60)
        await asyncio.gather(waker.run(stop), work(waker.bell("x", ()), step, stop,
                                                   next_due=next_due))  # fmt: skip

    async with running(run, engine=engine):
        assert len(calls) >= 2
    assert "x loop error" in caplog.text


async def test_a_message_past_its_time_is_cancelled_at_that_time(db):
    rt = runtime(db, echo, FakeChannel(), **FAR)
    o = rt.t.outbox

    def status():
        with rt.engine.connect() as c:
            return c.scalar(select(o.c.status).where(o.c.last_error == "not_after passed"))

    async with running(rt.run, engine=rt.engine):
        receive(rt, [msg("a1", "hello", NOW)])
        await said(rt)
        async with not_before(1):
            with rt.engine.begin() as c:
                last = c.scalar(select(text("clock_timestamp()"))) + timedelta(seconds=1)
                c.execute(update(o).values(status="held", wait="window", not_after=last))
                wake(c, "runtime")
            await until(lambda: status() == "cancelled")


logging.getLogger("meydan").setLevel(logging.INFO)

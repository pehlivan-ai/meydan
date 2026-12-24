"""Wake: a loop that sleeps until there is work (docs/wake.md).

    with engine.begin() as conn:
        conn.execute(insert(jobs)...)
        wake(conn, "jobs")                       # heard once this commits

    waker = Waker(engine)                        # one per process is enough
    await asyncio.gather(
        waker.run(stop),
        work(waker.bell("jobs", hears=("wake.jobs",)), step, stop, next_due=next_due),
    )

What travels is only "look": the work stays in its table, and the worker reads it there, so a
wake-up that is lost loses nothing. A worker sleeps until the first of these:

    wake      something was written (Postgres NOTIFY, sent in the writer's transaction)
    due       the next thing that already waits comes due (`next_due`)
    fallback  `fallback_s` passed: a slow look for what no wake-up told. It should find nothing;
              what it finds is logged, because somewhere a writer does not wake
    poll      `poll_s` passed and the process can't hear (not connected, or a pooler in
              transaction mode in between): it looks often, as if there were no wake-ups

Whether it can hear is not assumed: it sends itself a ping and counts as hearing once one arrives.

Shapes borrowed, with thanks: River, Graphile Worker and Procrastinate (NOTIFY with a poll behind
it), DBOS (a notification is a ping, the table is the truth), Kubernetes controllers (list, then
watch; act on the state, not on the event; look again after a while).
"""

import asyncio
import contextlib
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import Connection, Engine

from meydan import live

log = logging.getLogger(__name__)

NAME = "wake"
PING = "wake.ping"
GRACE_S = 0.2  # before the fallback looks: a wake-up on its way is not a missed one
HEARD_S = 1.0  # a ping that has not come back after this long did not
AGAIN_S = 0.5  # work that is due and could not be taken: someone else holds it
TICK_S = 5.0  # how often "are we still connected" is looked at, in memory


def spread(s: float) -> float:
    """Up to a fifth less: apps that started together (a machine that came back) don't go on
    looking together."""
    return s * random.uniform(0.8, 1.0)


def wake(conn: Connection, topic: str) -> None:
    """Something for `topic` was written in this transaction: whoever waits for it looks once
    this commits. Also when only the time it is due changed."""
    live.publish(conn, f"{NAME}.{topic}")


class Bell:
    """What one loop waits on. Rung while the loop works, it rings on: nothing is lost."""

    def __init__(self, waker: "Waker", name: str, hears: Callable[[str], bool]):
        self.waker, self.name, self.hears = waker, name, hears
        self._rung = asyncio.Event()

    def ring(self) -> None:
        self._rung.set()

    def clear(self) -> None:
        """Before looking for work: what is written from here on rings again."""
        self._rung.clear()

    async def wait(self, due_s: float | None = None) -> str:
        """Sleep until there may be work; why it woke: wake | due | fallback | poll."""
        hearing = self.waker.hearing
        why, timeout = ("fallback", spread(self.waker.fallback_s)) if hearing else (
            "poll", self.waker.poll_s)  # fmt: skip
        if due_s is not None and due_s < timeout:
            why, timeout = "due", max(due_s, 0.0) + 0.005  # just after it, not just before
        if await self._heard(timeout):
            return "wake"
        return "wake" if why == "fallback" and await self._heard(GRACE_S) else why

    async def _heard(self, timeout: float) -> bool:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._rung.wait(), timeout)
        return self._rung.is_set()


class Waker:
    """Hears for this process, and rings the bells of its loops."""

    def __init__(self, engine: Engine, *, poll_s: float = 0.5, fallback_s: float = 30.0):
        self.engine = engine
        self.poll_s, self.fallback_s = poll_s, max(fallback_s, poll_s)
        self.missed = 0  # how often the fallback found what no wake-up told
        self._bells: list[Bell] = []
        self._heard_at: float | None = None
        self._hub: live.Hub | None = None

    def bell(self, name: str, hears: "tuple[str, ...] | Callable[[str], bool]") -> Bell:
        """A bell for one loop, rung by the live events it `hears`: their names, or a rule."""
        rule = hears if callable(hears) else lambda event: event in hears
        bell = Bell(self, name, rule)
        self._bells.append(bell)
        return bell

    @property
    def hearing(self) -> bool:
        """Something arrived lately (at least our own ping), and we are still connected."""
        if self._heard_at is None or self._hub is None or not self._hub.stats().listening:
            return False
        return asyncio.get_running_loop().time() - self._heard_at < self.fallback_s * 1.5 + 5

    def ring_all(self) -> None:
        for bell in self._bells:
            bell.ring()

    async def run(self, stop: asyncio.Event) -> None:
        """Hear until `stop`. A database that can't be listened to is tried again: meanwhile the
        loops poll."""
        stopping = asyncio.create_task(stop.wait())
        stopping.add_done_callback(lambda _: self.ring_all())
        try:
            while not stop.is_set():
                listening = asyncio.create_task(self._listen())
                pinging = asyncio.create_task(self._ping())
                await asyncio.wait(
                    {stopping, listening, pinging}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in (listening, pinging):
                    task.cancel()
                for result in await asyncio.gather(listening, pinging, return_exceptions=True):
                    if isinstance(result, Exception):
                        log.warning("wake: not listening (%s); looking every %g s", result,
                                    self.poll_s)  # fmt: skip
                self._heard_at = None
                if not stop.is_set():
                    self.ring_all()
                    await asyncio.wait({stopping}, timeout=5)
        finally:
            stopping.cancel()

    async def _listen(self) -> None:
        self._hub = live.Hub.of(self.engine)
        async with self._hub.subscribe((NAME, "conversation")) as sub:
            self.ring_all()  # listen first, then look: nothing falls in between
            async for event in sub:
                if event.name == live.RESET:  # we were away: what was said meanwhile is gone
                    self._heard_at = None
                    self.ring_all()
                    await asyncio.to_thread(live.publish_now, self.engine, PING)
                    continue
                self._heard_at = asyncio.get_running_loop().time()
                for bell in self._bells:
                    if bell.hears(event.name):
                        bell.ring()

    async def _ping(self) -> None:
        """Say something to ourselves now and then, through the app's own connections: heard, the
        whole way works. Warn once when it stops, and let the loops know at once."""
        loop = asyncio.get_running_loop()
        while self._hub is None or not self._hub.stats().listening:
            await asyncio.sleep(0.05)
        next_ping, was = 0.0, None
        while True:
            now = loop.time()
            if now >= next_ping:
                await asyncio.to_thread(live.publish_now, self.engine, PING)
                next_ping, asked = now + spread(self.fallback_s), now
            await asyncio.sleep(TICK_S if was else HEARD_S)
            hearing = self.hearing
            if hearing != was and (hearing or loop.time() - asked >= HEARD_S):
                if not hearing:
                    log.warning("wake: no wake-ups arrive; looking every %g s", self.poll_s)
                    self.ring_all()  # they sleep for long: let them poll from now on
                elif was is not None:
                    log.info("wake: wake-ups arrive again")
                was = hearing


async def work(
    bell: Bell,
    step: Callable[[], Awaitable[int]],
    stop: asyncio.Event,
    *,
    next_due: Callable[[float], float | None] | None = None,
) -> None:
    """Run `step` whenever there may be work, until `stop`: again at once while it does some,
    else asleep until the bell. `next_due(since_s)` runs in a thread and says in how many seconds
    the next thing that waits comes due, counting what came due within the last `since_s` seconds
    (while the step looked) as now; None: nothing waits for a time. Work that is due and that the
    step could not take (another transaction holds the row: SKIP LOCKED) comes due again in
    `AGAIN_S`: letting go of a lock wakes nobody."""
    loop = asyncio.get_running_loop()
    why: str = "wake"
    while not stop.is_set():
        bell.clear()
        began, due = loop.time(), None
        try:
            if await step():
                if why == "fallback":
                    bell.waker.missed += 1
                    log.warning("wake: %s found work nobody told it about; whoever wrote it "
                                "should call meydan.wake.wake", bell.name)  # fmt: skip
                why = "wake"
                continue  # more may be waiting
            if next_due is not None:
                due = await asyncio.to_thread(next_due, loop.time() - began + 0.01)
        except Exception:
            log.exception("%s loop error", bell.name)
            due = bell.waker.poll_s
        if stop.is_set():
            return
        why = await bell.wait(due)


def seconds(value: Any) -> float | None:
    """A number of seconds from SQL, or None."""
    return None if value is None else float(value)


def sooner(a: float | None, b: float) -> float:
    return b if a is None else min(a, b)


__all__ = ["AGAIN_S", "Bell", "Waker", "wake", "work"]

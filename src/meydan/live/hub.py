"""The hub: one transport listening for the process, one fan-out to its watchers.

    async with Hub.of(engine).subscribe("order", key=ref) as sub:
        async for event in sub:
            ...

Subscribing waits until the hub listens, so a watcher that reads the state after subscribing
misses nothing that commits later. When the connection comes back after a drop, every watcher
gets `reset`: what was published meanwhile is gone.
"""

import asyncio
import contextlib
import logging
import weakref
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.engine import URL

from meydan.live.events import Event
from meydan.live.fanout import Allow, Fanout, Fifo, Latest, Selector, Subscription
from meydan.live.transport import PostgresTransport, Signal, Transport, conninfo

log = logging.getLogger(__name__)


class LiveUnavailableError(Exception):
    """The hub is not listening (the database did not answer in time, or the hub is closed)."""


@dataclass(frozen=True)
class Stats:
    """For health checks: is it listening, for how many, and what happened so far."""

    listening: bool
    watchers: int
    events: int
    resets: int
    rule_errors: int
    reconnects: int
    undecodable: int


class Hub:
    """One per process and database (`Hub.of`): listens on first use and keeps listening."""

    _hubs: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, Hub]]" = (
        weakref.WeakKeyDictionary()
    )

    def __init__(self, transport: Transport, *, ready_timeout_s: float = 10.0):
        self.transport = transport
        self.ready_timeout_s = ready_timeout_s
        self.fanout = Fanout()
        self._listening = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._closed = False
        self._reconnects = 0
        self._undecodable = 0

    @classmethod
    def of(cls, source: "Engine | URL | str", **transport: Any) -> "Hub":
        """This process's hub for that database (one per event loop), listening with Postgres."""
        hubs = cls._hubs.setdefault(asyncio.get_running_loop(), {})
        key = conninfo(source)
        if key not in hubs:
            pg = PostgresTransport(source, **transport)
            hubs[key] = cls(pg, ready_timeout_s=pg.connect_timeout_s)
        return hubs[key]

    def subscribe(
        self,
        names: Any,
        *,
        key: Any = None,
        allow: Allow | None = None,
        latest: bool = False,
        buffer: int = 256,
    ) -> "_Watching":
        """Events under `names` (for one `key`), that `allow` lets through. `latest`: while the
        watcher is behind, only the newest version per thing. Use with `async with`."""
        sub = Subscription(
            Selector.of(names, key), Latest(buffer) if latest else Fifo(buffer), allow
        )
        return _Watching(self, sub)

    def stats(self) -> Stats:
        c = self.fanout.counts
        return Stats(self._listening.is_set(), len(self.fanout.subscriptions), c.events, c.resets,
                     c.rule_errors, self._reconnects, self._undecodable)  # fmt: skip

    async def close(self) -> None:
        """Stop listening (an app's shutdown); open subscriptions hear nothing more."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        for hubs in self._hubs.values():
            for k, h in list(hubs.items()):
                if h is self:
                    del hubs[k]

    async def _enter(self, sub: Subscription) -> None:
        if self._closed:
            raise LiveUnavailableError("live: this hub is closed")
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="meydan.live")
        self.fanout.add(sub)
        try:
            await asyncio.wait_for(self._listening.wait(), self.ready_timeout_s)
        except TimeoutError as e:
            self.fanout.remove(sub)
            raise LiveUnavailableError(
                f"live: not listening after {self.ready_timeout_s:g} s (is the database up?)"
            ) from e

    async def _run(self) -> None:
        first = True
        async for item in self.transport.listen():
            if item is Signal.LISTENING:
                if not first:  # what was published while we were away is gone: read again
                    self._reconnects += 1
                    log.info(
                        "live: listening again; %d watchers reset", len(self.fanout.subscriptions)
                    )
                    self.fanout.reset_all()
                first = False
                self._listening.set()
            elif item is Signal.LOST:
                self._listening.clear()
            else:
                self._dispatch(item)

    def _dispatch(self, payload: str) -> None:
        try:
            event = Event.from_payload(payload)
        except (ValueError, KeyError, TypeError):
            self._undecodable += 1
            log.warning("live: a notification that isn't an event was ignored")
            return
        self.fanout.dispatch(event)


class _Watching:
    """`async with hub.subscribe(...) as sub`: added on entry (once listening), removed on exit."""

    def __init__(self, hub: Hub, sub: Subscription):
        self.hub, self.sub = hub, sub

    async def __aenter__(self) -> Subscription:
        await self.hub._enter(self.sub)
        return self.sub

    async def __aexit__(self, *exc: object) -> None:
        self.hub.fanout.remove(self.sub)

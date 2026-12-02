"""Fan-out inside one process: each event to the subscriptions it matches. Pure: no I/O.

A subscription selects by name and key, lets the app's rule decide per event (`allow`), and keeps
what its watcher hasn't taken yet in a buffer whose policy says what happens when the watcher
falls behind:

- `Fifo`: every event, in order; when full, everything waiting is dropped and the watcher gets
  `reset` (read the state again);
- `Latest`: only the newest version per thing (compaction: right because an event states a
  value); when there are too many things waiting, `reset`.

Dropping with a notice, never blocking: a commit must not wait for a browser, and one slow
watcher must not hold up another (DDIA: drop, buffer or backpressure; here buffer, then drop).
"""

import asyncio
import logging
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from meydan.live.events import RESET, Event, check_key, check_name

log = logging.getLogger(__name__)

Allow = Callable[[Event], bool]


@dataclass(frozen=True)
class Selector:
    """Events whose name is one of `names` or under one (`order` hears `order.status`), for one
    `key` if given."""

    names: tuple[str, ...]
    key: str | None = None

    @classmethod
    def of(cls, names: "str | Iterable[str]", key: object = None) -> "Selector":
        names = (names,) if isinstance(names, str) else tuple(names)
        if not names:
            raise ValueError("live: subscribe to at least one name")
        return cls(tuple(check_name(n) for n in names), check_key(key))

    def matches(self, event: Event) -> bool:
        if self.key is not None and event.key != self.key:
            return False
        return any(event.name == n or event.name.startswith(n + ".") for n in self.names)


class Buffer(Protocol):
    def put(self, event: Event) -> bool:
        """Keep it; False when the watcher is too far behind."""
        ...

    def take(self) -> Event | None: ...

    def clear(self) -> None: ...

    def __len__(self) -> int: ...


class Fifo:
    def __init__(self, size: int = 256):
        if size < 1:
            raise ValueError("live: a buffer holds at least 1")
        self.size = size
        self._q: deque[Event] = deque()

    def put(self, event: Event) -> bool:
        if len(self._q) >= self.size:
            return False
        self._q.append(event)
        return True

    def take(self) -> Event | None:
        return self._q.popleft() if self._q else None

    def clear(self) -> None:
        self._q.clear()

    def __len__(self) -> int:
        return len(self._q)


class Latest:
    """The newest version per (name, key); an older version arriving late is dropped. Events
    without a key are each their own thing."""

    def __init__(self, size: int = 256):
        if size < 1:
            raise ValueError("live: a buffer holds at least 1")
        self.size = size
        self._by_thing: OrderedDict[tuple[str, str], Event] = OrderedDict()

    def put(self, event: Event) -> bool:
        thing = (event.name, event.key if event.key is not None else event.id)
        held = self._by_thing.get(thing)
        if held is not None:
            if not event.newer_than(held):
                return True  # stale: what waits is already newer
            del self._by_thing[thing]
        elif len(self._by_thing) >= self.size:
            return False
        self._by_thing[thing] = event
        return True

    def take(self) -> Event | None:
        return self._by_thing.popitem(last=False)[1] if self._by_thing else None

    def clear(self) -> None:
        self._by_thing.clear()

    def __len__(self) -> int:
        return len(self._by_thing)


@dataclass
class Counts:
    """What a fan-out has done, for health checks (trust, but verify)."""

    events: int = 0  # dispatched
    resets: int = 0  # watchers told to read again (behind, or the connection came back)
    rule_errors: int = 0  # `allow` raised: the event was hidden from that watcher


@dataclass(eq=False)
class Subscription:
    """What one watcher hears, in commit order. Iterate it (`async for`): `Event`s, and an
    `Event` named `reset` when it may have missed some."""

    selector: Selector
    buffer: Buffer
    allow: Allow | None = None
    counts: Counts = field(default_factory=Counts)
    _reset: bool = False
    _wake: asyncio.Event = field(default_factory=asyncio.Event)

    def offer(self, event: Event) -> None:
        if not self.selector.matches(event):
            return
        if self.allow is not None:
            try:
                if not self.allow(event):
                    return
            except Exception:  # a rule that fails shows nothing, and says why in the log
                self.counts.rule_errors += 1
                log.exception("live: allow failed for %s; not shown", event.name)
                return
        if not self.buffer.put(event):
            log.warning("live: a watcher of %s fell behind; reset", ",".join(self.selector.names))
            self.mark_reset()
            return
        self._wake.set()

    def mark_reset(self) -> None:
        self.buffer.clear()
        self._reset = True
        self.counts.resets += 1
        self._wake.set()

    def __aiter__(self) -> "Subscription":
        return self

    async def __anext__(self) -> Event:
        while True:
            if self._reset:
                self._reset = False
                return Event(RESET)
            event = self.buffer.take()
            if event is not None:
                return event
            self._wake.clear()
            await self._wake.wait()


class Fanout:
    """The subscriptions of one process, and what each event does to them."""

    def __init__(self) -> None:
        self.subscriptions: set[Subscription] = set()
        self.counts = Counts()

    def add(self, sub: Subscription) -> None:
        sub.counts = self.counts  # one tally for the process
        self.subscriptions.add(sub)

    def remove(self, sub: Subscription) -> None:
        self.subscriptions.discard(sub)

    def dispatch(self, event: Event) -> None:
        self.counts.events += 1
        for sub in list(self.subscriptions):
            sub.offer(event)

    def reset_all(self) -> None:
        for sub in list(self.subscriptions):
            sub.mark_reset()

"""Pauses: how long Python stops everything to look for garbage, and less of it (docs/pauses.md).

Python's garbage collector now and then goes through every object it knows, and nothing else runs
in the process meanwhile: no turn, no webhook, no screen. Most of those objects are the app's own
code and libraries, loaded at the start and there until the end.

    watch()    # count the full collections and how long they took (Runtime.run does it)
    freeze()   # what is here now is not looked through again (Runtime.run does it, once)
    taken()    # what was counted since the last time it was taken

One collector serves the whole process, however many apps or runtimes are in it, so all of this
is the process's, not a runtime's.
"""

import asyncio
import contextlib
import gc
import logging
import time
from dataclasses import dataclass

log = logging.getLogger("meydan.pauses")

SLOW_MS = 100  # a stop this long is told as a warning


@dataclass(frozen=True)
class Pauses:
    full: int  # collections that went through every object not frozen
    longest_ms: float  # the longest of those
    total_ms: float  # of every collection, the small ones too
    over_s: float  # how long this was counted
    frozen: int  # objects no collection looks through

    @property
    def share(self) -> float:
        """The part of the time the process was stopped."""
        return min(self.total_ms / 1000 / self.over_s, 1.0) if self.over_s > 0 else 0.0


class _Counter:
    """Called by Python at the start and the end of each collection, in the middle of whatever
    ran: it only adds up. It never logs (a lock may be held there)."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.full, self.longest, self.total = 0, 0.0, 0.0
        self.since = time.monotonic()
        self.started: float | None = None

    def __call__(self, phase: str, info: dict) -> None:
        if phase == "start":
            self.started = time.perf_counter()
        elif self.started is not None:
            ms = (time.perf_counter() - self.started) * 1000
            self.started = None
            self.total += ms
            if info["generation"] == 2:
                self.full += 1
                self.longest = max(self.longest, ms)


_counter = _Counter()
_frozen = False
_telling = False


def watch() -> None:
    """Count from now on. Again: nothing changes."""
    if _counter not in gc.callbacks:
        _counter.clear()
        gc.callbacks.append(_counter)


def taken() -> Pauses:
    """What was counted since `watch`, or since this was last called. The count starts anew."""
    now = time.monotonic()
    out = Pauses(
        full=_counter.full,
        longest_ms=round(_counter.longest, 1),
        total_ms=round(_counter.total, 1),
        over_s=now - _counter.since,
        frozen=gc.get_freeze_count(),
    )
    _counter.clear()
    return out


def freeze(again: bool = False) -> bool:
    """Collect what is garbage now, then leave everything else out of every later collection.
    Once in the life of the process; False: it was done before. Frozen objects are still freed
    when nothing uses them, except those in a circle (they point at each other): these stay. So
    call it when the app is built, not while it works. `again`: also what was loaded since, for a
    process that adds apps later."""
    global _frozen
    if _frozen and not again:
        return False
    _frozen = True
    began = time.perf_counter()
    gc.collect()
    gc.freeze()
    log.info(
        "frozen: %d objects are not looked through again (%.0f ms, once)",
        gc.get_freeze_count(), (time.perf_counter() - began) * 1000,
    )  # fmt: skip
    return True


async def tell(stop: asyncio.Event, every_s: float) -> None:
    """Log what was counted, every `every_s`, until `stop`. One teller in a process: while one
    runs, others wait to take over from it."""
    global _telling
    mine = False
    try:
        while not stop.is_set():
            if not mine and not _telling:
                _telling = mine = True
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=every_s)
            if mine and not stop.is_set():
                p = taken()
                log.log(
                    logging.WARNING if p.longest_ms >= SLOW_MS else logging.INFO,
                    "stopped for garbage: %d full collections in %.0f min, the longest %.0f ms, "
                    "%.2f%% of the time; %d objects frozen",
                    p.full, p.over_s / 60, p.longest_ms, p.share * 100, p.frozen,
                )  # fmt: skip
    finally:
        if mine:
            _telling = False


__all__ = ["Pauses", "freeze", "taken", "tell", "watch"]

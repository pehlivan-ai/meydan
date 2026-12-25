"""Shorter stops for Python's garbage collection. The runtime's own; apps see `gc_freeze`.

A full collection goes through every object in the process, and nothing else runs meanwhile. Most
of them are the app's code and libraries, there from the start to the end. The collector is the
process's, however many runtimes are in it: so it is frozen once, and logged once an hour.
"""

import asyncio
import contextlib
import gc
import logging
import time

log = logging.getLogger("meydan.runtime")

LOG_S = 3600.0
SLOW_MS = 100  # a stop this long makes the hourly line a warning


class _Stops:
    """Python calls it around each collection, in the middle of whatever runs: it only adds up."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.full, self.longest_ms, self.total_ms = 0, 0.0, 0.0
        self.since, self.began = time.monotonic(), None

    def __call__(self, phase: str, info: dict) -> None:
        if phase == "start":
            self.began = time.perf_counter()
        elif self.began is not None:
            ms, self.began = (time.perf_counter() - self.began) * 1000, None
            self.total_ms += ms
            if info["generation"] == 2:
                self.full += 1
                self.longest_ms = max(self.longest_ms, ms)


stops = _Stops()
_frozen = False


def start(freeze: bool) -> None:
    """Count the stops from now on. `freeze`: collect once, then leave what is here out of every
    later collection. New garbage is still found."""
    global _frozen
    if stops not in gc.callbacks:
        stops.clear()
        gc.callbacks.append(stops)
    if freeze and not _frozen:
        _frozen = True
        gc.collect()
        gc.freeze()


async def tell(stop: asyncio.Event) -> None:
    """Log the stops of each hour. Every runtime runs this; whoever is first in an hour says it."""
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LOG_S)
        over_s = time.monotonic() - stops.since
        if stop.is_set() or over_s < LOG_S * 0.9:
            continue
        log.log(
            logging.WARNING if stops.longest_ms >= SLOW_MS else logging.INFO,
            "garbage collection: %d full in %.0f min, longest %.0f ms, %.2f%% of the time",
            stops.full, over_s / 60, stops.longest_ms, stops.total_ms / over_s / 10,
        )  # fmt: skip
        stops.clear()

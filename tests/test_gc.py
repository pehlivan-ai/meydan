"""What the app loaded at its start is left out of garbage collection, and the stops are logged."""

import asyncio
import gc
import logging
import subprocess
import sys
import textwrap

import pytest
from conftest import runtime

from meydan.runtime import _gc


@pytest.fixture(autouse=True)
def as_a_new_process(monkeypatch):
    monkeypatch.setattr(_gc, "_frozen", False)
    yield
    gc.unfreeze()
    if _gc.stops in gc.callbacks:
        gc.callbacks.remove(_gc.stops)


def test_the_start_is_left_out_and_new_garbage_is_still_found():
    """In a process of its own: the counts are exact there."""
    code = """
        import gc, weakref
        from meydan.runtime import _gc
        class Node:
            def __init__(self): self.me = self       # a circle: only the collector frees it
        start = [[i] for i in range(100_000)]
        old = weakref.ref(Node())
        _gc.start(freeze=True)
        assert old() is None                         # garbage of the start was not kept
        frozen = gc.get_freeze_count()
        assert frozen > 100_000
        assert len(gc.get_objects()) < 10_000        # what a full collection goes through now
        new = weakref.ref(Node())
        gc.collect()
        assert new() is None
        assert _gc.stops.full == 2 and _gc.stops.longest_ms > 0
        later = [[i] for i in range(1_000)]
        _gc.start(freeze=True)                       # another runtime in the process: once only
        assert gc.get_freeze_count() <= frozen
    """
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("wanted", [True, False])
async def test_the_runtime_freezes_unless_told_not_to_and_counts_either_way(db, wanted):
    rt, stop = runtime(db, None, gc_freeze=wanted), asyncio.Event()
    running = asyncio.create_task(rt.run(stop))
    await asyncio.sleep(0.1)
    stop.set()
    await running
    assert _gc._frozen is wanted and _gc.stops in gc.callbacks


async def test_two_runtimes_log_an_hour_once(monkeypatch, caplog):
    monkeypatch.setattr(_gc, "LOG_S", 0.3)
    monkeypatch.setattr(_gc, "SLOW_MS", 0)  # any stop is a long one here
    caplog.set_level(logging.INFO, logger="meydan.runtime")
    _gc.start(freeze=False)
    stop = asyncio.Event()
    both = [asyncio.create_task(_gc.tell(stop)) for _ in range(2)]
    await asyncio.sleep(0.45)
    stop.set()
    await asyncio.gather(*both)
    told = [r for r in caplog.records if r.message.startswith("garbage collection")]
    assert len(told) == 1 and told[0].levelno == logging.WARNING

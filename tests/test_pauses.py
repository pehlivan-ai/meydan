"""What the app loaded at its start is not looked through again, and the stops are counted."""

import asyncio
import gc
import logging
import subprocess
import sys
import textwrap
import weakref

import pytest
from conftest import runtime

from meydan import pauses


@pytest.fixture(autouse=True)
def as_a_new_process(monkeypatch):
    monkeypatch.setattr(pauses, "_frozen", False)
    monkeypatch.setattr(pauses, "_telling", False)
    yield
    gc.unfreeze()
    if pauses._counter in gc.callbacks:
        gc.callbacks.remove(pauses._counter)


class Node:
    def __init__(self):
        self.me = self  # a circle: only the collector frees it


def test_a_big_start_is_left_out_and_new_garbage_is_still_found():
    """In a process of its own: the counts are exact there."""
    code = """
        import gc, weakref
        from meydan import pauses
        class Node:
            def __init__(self): self.me = self
        start = [[i] for i in range(100_000)]
        old = weakref.ref(Node())
        assert pauses.freeze()
        assert old() is None                          # garbage of the start was not kept
        assert gc.get_freeze_count() > 100_000
        assert len(gc.get_objects()) < 10_000         # what a full collection goes through now
        new = weakref.ref(Node())
        gc.collect()
        assert new() is None
        assert not pauses.freeze()                    # once
        more = [[i] for i in range(50_000)]
        assert pauses.freeze(again=True) and gc.get_freeze_count() > 150_000
    """
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


def test_full_collections_are_counted_and_taken_once():
    pauses.watch()
    pauses.watch()  # twice is once
    pauses.taken()
    gc.collect()
    gc.collect(0)
    p = pauses.taken()
    assert p.full == 1 and 0 < p.longest_ms <= p.total_ms
    assert 0 < p.share <= 1
    assert pauses.taken().full == 0


async def stopped_after(rt, seconds=0.1):
    stop = asyncio.Event()
    running = asyncio.create_task(rt.run(stop))
    await asyncio.sleep(seconds)
    stop.set()
    await running


@pytest.mark.parametrize("wanted", [True, False])
async def test_the_runtime_freezes_what_was_built_unless_told_not_to(db, wanted):
    rt = runtime(db, None, freeze_startup=wanted)
    gone = weakref.ref(Node())
    await stopped_after(rt)
    assert pauses._frozen is wanted
    assert not wanted or gone() is None
    assert pauses._counter in gc.callbacks  # counted either way


async def test_two_runtimes_in_a_process_tell_it_once(db, caplog, monkeypatch):
    monkeypatch.setattr(pauses, "SLOW_MS", 0)  # any stop is a long one here
    caplog.set_level(logging.INFO, logger="meydan.pauses")
    stop = asyncio.Event()
    tellers = [asyncio.create_task(pauses.tell(stop, 0.2)) for _ in range(2)]
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.gather(*tellers)
    told = [r for r in caplog.records if r.message.startswith("stopped for garbage")]
    assert len(told) == 1 and told[0].levelno == logging.WARNING


async def test_another_runtime_takes_over_the_telling(caplog):
    caplog.set_level(logging.INFO, logger="meydan.pauses")
    first, second = asyncio.Event(), asyncio.Event()
    a = asyncio.create_task(pauses.tell(first, 0.05))
    b = asyncio.create_task(pauses.tell(second, 0.05))
    await asyncio.sleep(0.02)
    first.set()
    await a
    caplog.clear()
    await asyncio.sleep(0.2)
    second.set()
    await b
    assert any(r.message.startswith("stopped for garbage") for r in caplog.records)

"""meydan.live: an event states one thing's value and version, published in the transaction,
heard once committed by the watchers it matches; a watcher that may have missed something is told
to read again (reset)."""

import asyncio
import json
import time
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from conftest import URL, unavailable
from sqlalchemy import create_engine, text

from meydan import live
from meydan.live import RESET, Event, Hub, InvalidLinkError, Links, LiveUnavailableError, links
from meydan.live.fanout import Fanout, Fifo, Latest, Selector, Subscription
from meydan.live.transport import Signal

SECRET = "x" * 32


async def next_of(sub, timeout: float = 5.0) -> Event:
    return await asyncio.wait_for(anext(sub), timeout)


async def nothing_from(sub, wait: float = 0.3) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(sub), wait)


def ev(name="order.status", key="A1", version=None, **data) -> Event:
    return Event.new(name, data, key=key, version=version)


# --- events ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["Order", "order..status", ".order", "order status", "", "ready", "reset"]
)
def test_a_name_is_lowercase_words_joined_by_dots_and_not_meydans_own(name):
    with pytest.raises(ValueError):
        Event.new(name)


@pytest.mark.parametrize("key", ["", "a\nb", "k" * 201])
def test_a_key_is_one_short_line(key):
    with pytest.raises(ValueError):
        Event.new("order.status", key=key)


@pytest.mark.parametrize("version", [-1, 1.5, "7", True])
def test_a_version_is_a_whole_number(version):
    with pytest.raises(ValueError):
        Event.new("order.status", version=version)


def test_ids_amounts_and_times_travel_as_text_other_objects_are_refused():
    e = Event.new("order.status", {"id": uuid.UUID(int=1), "amount": Decimal("1.50")}, version=3)
    back = Event.from_payload(e.to_payload())
    assert back.data == {"id": str(uuid.UUID(int=1)), "amount": "1.50"}
    assert (back.version, back.id) == (3, e.id)
    with pytest.raises(TypeError, match="not JSON"):
        Event.new("order.status", {"x": object()}).to_payload()


def sized(total: int) -> dict:
    base = len(Event.new("order.status", {"f": ""}).to_payload().encode())
    return {"f": "x" * (total - base)}


def test_an_event_of_8000_bytes_is_refused_with_what_to_do_instead():
    with pytest.raises(ValueError, match="publish ids and a"):
        Event.new("order.status", sized(8000)).to_payload()


# --- fan-out (no database) ---------------------------------------------------------------------


def sub_of(names="order", key=None, allow=None, buffer=None) -> Subscription:
    return Subscription(Selector.of(names, key), Fifo() if buffer is None else buffer, allow)


async def test_a_name_hears_itself_and_what_is_under_it_and_a_key_narrows_it():
    s = sub_of("order")
    for name in ("orders.status", "order", "order.status.detail", "queue.moved"):
        s.offer(ev(name))
    assert [(await next_of(s)).name for _ in range(2)] == ["order", "order.status.detail"]
    k = sub_of(["order", "queue"], key="A1")
    k.offer(ev("order.status", key="B2"))
    k.offer(ev("queue.moved", key="A1"))
    assert (await next_of(k)).name == "queue.moved"
    await nothing_from(k)


async def test_allow_decides_per_event_and_a_rule_that_fails_hides_it_and_is_counted():
    def mine(e):
        if e.data.get("boom"):
            raise RuntimeError("bad rule")
        return e.data.get("owner") == "me"

    f = Fanout()
    s, everyone = sub_of(allow=mine), sub_of()
    f.add(s)
    f.add(everyone)
    for e in (ev(owner="them"), ev(boom=True), ev(owner="me")):
        f.dispatch(e)
    assert (await next_of(s)).data == {"owner": "me"}
    await nothing_from(s)
    assert len([await next_of(everyone) for _ in range(3)]) == 3
    assert (f.counts.events, f.counts.rule_errors) == (3, 1)


async def test_fifo_keeps_order_and_a_watcher_too_far_behind_is_reset():
    slow, fine = sub_of(buffer=Fifo(2)), sub_of()
    for i in range(3):
        for s in (slow, fine):
            s.offer(ev(i=i))
    assert [(await next_of(fine)).data["i"] for _ in range(3)] == [0, 1, 2]
    assert (await next_of(slow)).name == RESET
    await nothing_from(slow)


async def test_latest_keeps_the_newest_version_per_thing_and_drops_a_late_older_one():
    board = sub_of("price", buffer=Latest())
    for symbol, version in (("XAU", 1), ("USD", 7), ("XAU", 3), ("XAU", 2)):
        board.offer(ev("price.changed", key=symbol, version=version))
    got = [(e.key, e.version) for e in (await next_of(board), await next_of(board))]
    assert got == [("USD", 7), ("XAU", 3)]
    await nothing_from(board)


async def test_latest_resets_when_too_many_things_wait():
    s = sub_of("price", buffer=Latest(2))
    for symbol in ("A", "B", "C"):
        s.offer(ev("price.changed", key=symbol, version=1))
    assert (await next_of(s)).name == RESET
    await nothing_from(s)


# --- the hub, on a transport that plays the database -----------------------------------------


class FakeTransport:
    """What `feed` gets, `listen` yields."""

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()

    def send(self, conn, payload):
        raise AssertionError("not used")

    def feed(self, *items):
        for item in items:
            self.q.put_nowait(item.to_payload() if isinstance(item, Event) else item)

    async def listen(self):
        while True:
            yield await self.q.get()


async def test_subscribing_waits_until_listening_and_fails_loudly_if_it_never_does():
    t = FakeTransport()
    hub = Hub(t, ready_timeout_s=0.2)
    with pytest.raises(LiveUnavailableError):
        async with hub.subscribe("order"):
            pass
    t.feed(Signal.LISTENING)
    async with hub.subscribe("order") as sub:
        t.feed(ev())
        assert (await next_of(sub)).key == "A1"
    await hub.close()


async def test_coming_back_after_a_drop_resets_every_watcher_and_is_counted():
    t = FakeTransport()
    t.feed(Signal.LISTENING)
    hub = Hub(t)
    async with hub.subscribe("order") as a, hub.subscribe("queue") as b:
        t.feed(Signal.LOST, Signal.LISTENING, "not json", ev())
        assert (await next_of(a)).name == RESET
        assert (await next_of(b)).name == RESET
        assert (await next_of(a)).key == "A1"
        s = hub.stats()
        assert (s.listening, s.watchers, s.reconnects, s.undecodable, s.events) == (
            True, 2, 1, 1, 1,
        )  # fmt: skip
    assert hub.stats().watchers == 0
    await hub.close()


# --- with Postgres ---------------------------------------------------------------------------


@pytest.fixture
def engine():
    e = create_engine(URL)
    try:
        with e.connect() as c:
            c.execute(text("select 1"))
    except Exception as err:
        unavailable(f"no Postgres test database: {err}")
    yield e
    e.dispose()


@pytest.fixture
async def hub(engine):
    h = Hub.of(engine, ping_s=0.2, max_backoff_s=0.2)
    yield h
    await h.close()


async def test_heard_once_committed_never_when_rolled_back(engine, hub):
    async with hub.subscribe("order") as sub:
        with engine.connect() as conn, conn.begin() as tx:
            live.publish(conn, "order.status", {"status": "lost"}, key="A1")
            tx.rollback()
        with engine.begin() as conn:
            sent = live.publish(conn, "order.status", {"status": "ready"}, key="A1", version=2)
            await nothing_from(sub)  # not before the commit
        assert await next_of(sub) == sent


async def test_postgres_takes_7999_bytes(engine, hub):
    async with hub.subscribe("order") as sub:
        sent = live.publish_now(engine, "order.status", sized(7999))
        assert len(sent.to_payload().encode()) == 7999
        assert await next_of(sub) == sent


async def test_listening_again_after_the_connection_drops_resets_every_watcher(engine, hub):
    async with hub.subscribe("order") as sub:
        with engine.begin() as conn:
            dropped = conn.scalar(
                text(
                    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                    "AND query IN ('LISTEN meydan_live', 'SELECT 1')"
                )
            )
        assert dropped >= 1
        assert (await next_of(sub)).name == RESET
        live.publish_now(engine, "order.status", key="A1")
        assert (await next_of(sub)).key == "A1"
        assert hub.stats().reconnects == 1


async def test_subscribing_fails_loudly_when_the_database_is_not_there():
    h = Hub.of("postgresql+psycopg://nobody:x@127.0.0.1:1/none", connect_timeout_s=0.5)
    with pytest.raises(LiveUnavailableError):
        async with h.subscribe("order"):
            pass
    await h.close()


async def test_one_hub_per_database_in_a_process(engine):
    a, b = Hub.of(engine), Hub.of(engine.url)
    assert a is b
    await a.close()
    assert Hub.of(engine) is not a


class Watcher:
    """The watcher's contract from docs/live.md: hold events while loading, then apply only
    versions newer than what was loaded."""

    def __init__(self):
        self.state: dict[str, tuple[int, str]] = {}  # key -> (version, status)
        self.loading, self.held = False, []

    def apply(self, e: Event) -> None:
        if e.version > self.state.get(e.key, (-1, ""))[0]:
            self.state[e.key] = (e.version, e.data["status"])

    def on_event(self, e: Event) -> None:
        if self.loading:
            self.held.append(e)
        else:
            self.apply(e)

    def loaded(self, rows) -> None:
        self.state = {k: (v, s) for k, v, s in rows}
        for e in self.held:
            self.apply(e)
        self.loading, self.held = False, []


async def test_a_change_that_commits_while_the_state_loads_is_not_lost_nor_applied_twice(
    engine, hub
):
    with engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS live_orders"))
        c.execute(text("CREATE TABLE live_orders (k text PRIMARY KEY, v int, s text)"))
        c.execute(text("INSERT INTO live_orders VALUES ('A1', 1, 'new'), ('B2', 1, 'new')"))

    def change(k: str, s: str) -> None:
        with engine.begin() as c:
            v = c.scalar(
                text("UPDATE live_orders SET v = v + 1, s = :s WHERE k = :k RETURNING v"),
                {"s": s, "k": k},
            )
            live.publish(c, "order.status", {"status": s}, key=k, version=v)

    try:
        w = Watcher()
        async with hub.subscribe("order") as sub:
            w.loading = True
            change("B2", "paid")  # commits before the read: in the snapshot, and heard too
            with engine.connect() as c:
                rows = c.execute(text("SELECT k, v, s FROM live_orders")).all()  # the snapshot
            change("A1", "ready")  # commits after the read: not in it, heard while loading
            for _ in range(2):
                w.on_event(await next_of(sub))
            w.loaded(rows)
        assert w.state == {"A1": (2, "ready"), "B2": (2, "paid")}
    finally:
        with engine.begin() as c:
            c.execute(text("DROP TABLE live_orders"))


# --- links -------------------------------------------------------------------------------------


def test_a_link_opens_what_it_was_signed_for_and_needs_a_key():
    ls = Links(SECRET)
    got = ls.open(ls.token("order", "A1", timedelta(minutes=5)))
    assert (got.name, got.key) == ("order", "A1")
    with pytest.raises(ValueError, match="key"):
        ls.token("order", None, timedelta(minutes=5))


def test_a_changed_foreign_or_expired_link_does_not_open(monkeypatch):
    ls = Links(SECRET)
    token = ls.token("order", "A1", timedelta(minutes=5))
    _, mac = token.split(".")
    forged = links._b64(json.dumps({"n": "order", "k": "B2", "e": 2**40}).encode())
    foreign = Links("y" * 32).token("order", "A1", timedelta(minutes=5))
    for bad in (f"{forged}.{mac}", foreign, "x", ""):
        with pytest.raises(InvalidLinkError):
            ls.open(bad)
    later = time.time() + 301
    monkeypatch.setattr(links.time, "time", lambda: later)
    with pytest.raises(InvalidLinkError, match="expired"):
        ls.open(token)


def test_a_rotated_secret_still_opens_links_signed_before_and_a_short_one_is_refused():
    old = Links(SECRET).token("order", "A1", timedelta(minutes=5))
    assert Links("z" * 32, previous=[SECRET]).open(old).key == "A1"
    with pytest.raises(ValueError, match="32 bytes"):
        Links("short")


# --- over HTTP -------------------------------------------------------------------------------


def test_a_browser_hears_ready_then_events_and_a_link_watches_one_thing(engine):
    from typing import Annotated

    from fastapi import Depends, FastAPI
    from fastapi.sse import EventSourceResponse
    from fastapi.testclient import TestClient

    from meydan.live import web

    ls = Links(SECRET)
    app = FastAPI()

    @app.get("/watch/{token}", response_class=EventSourceResponse)
    async def watch(link: Annotated[live.Link, Depends(web.link(ls))]):
        async for e in web.events(engine, link.name, key=link.key, allow=web.anyone):
            yield e

    def frames(lines):
        frame: dict[str, str] = {}
        for line in lines:
            if not line:
                if frame:
                    yield frame
                frame = {}
            elif not line.startswith(":"):
                name, _, value = line.partition(": ")
                frame[name] = value

    with TestClient(app) as client:
        assert client.get("/watch/not-a-link").status_code == 404
        token = ls.token("order", "A1", timedelta(minutes=5))
        with client.stream("GET", f"/watch/{token}") as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            it = frames(r.iter_lines())
            ready = next(it)
            assert ready["event"] == "ready"
            assert web.RETRY_MS[0] <= int(ready["retry"]) <= web.RETRY_MS[1]  # spread out
            live.publish_now(engine, "order.status", {"status": "other"}, key="B2")
            live.publish_now(engine, "order.status", {"status": "ready"}, key="A1", version=4)
            got = next(it)
            assert got["event"] == "order.status"
            assert json.loads(got["data"]) == {
                "key": "A1", "version": 4, "data": {"status": "ready"},
            }  # fmt: skip
            assert got["id"]


def test_operations_turn_streams_off_and_the_browser_stops_retrying(engine, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.sse import EventSourceResponse
    from fastapi.testclient import TestClient

    from meydan.live import web

    app = FastAPI()

    @app.get("/stream", response_class=EventSourceResponse, dependencies=[Depends(web.available)])
    async def stream():
        async for e in web.events(engine, "order", allow=web.anyone):
            yield e

    with TestClient(app) as client:
        monkeypatch.setenv(web.SWITCH, "off")
        assert client.get("/stream").status_code == 503  # not 200: EventSource gives up
        monkeypatch.setenv(web.SWITCH, "on")
        with client.stream("GET", "/stream") as r:
            assert r.status_code == 200


def test_a_stream_must_say_who_may_watch():
    from meydan.live import web

    with pytest.raises(TypeError):
        web.events(None, "order")  # no allow=: refused before anything listens

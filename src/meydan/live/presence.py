"""Presence: who is at a thing now, and what they are doing there (docs/live.md#presence).

A place is what people are at: a name and a key, like an event's (`"conversation", id`,
`"order", ref`, `"board", id`); the app names its places. A member is someone at a place: who
(a reader id), their name (the server's, never the client's), the live stream they watch on (the
connection), their small state (`{"doing": "writing"}`) and since when.

    presence = Presence.of(engine)
    async for e in live.web.events(engine, ["order", "presence.order"], allow=...,
                                   presence=presence, who=reader, name=name):
        yield e                                   # ready {connection, you, present}, then
                                                  # presence.order.join / update / leave
    await presence.set(connection, reader, "order", ref, {"doing": "editing"})   # on change
    await presence.leave(connection, reader, "order", ref)

Ephemeral, never a row. Clients write only when something changes, never on a timer: presence is
tied to the stream. When it closes, its member leaves every place after `grace_s` (a blip or a
new leader tab doesn't flicker). Every process keeps a replica of everyone's presence from the
events; processes, not browsers, say they are alive, and a connection nobody vouches for within
`ttl_s` leaves (a process that died). A process that starts, or missed events, asks the others
to say their members again (`sync`).
"""

import asyncio
import contextlib
import json
import logging
import secrets
import weakref
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine

from meydan.live.events import RESET, Event, check_key, check_name
from meydan.live.fanout import Allow, Selector
from meydan.live.hub import Hub

log = logging.getLogger(__name__)

PREFIX = "presence"  # presence.<place>.join | update | leave: what watchers hear
SYSTEM = "meydan.presence"  # open | alive | close | sync: what processes tell each other
JOIN, UPDATE, LEAVE = "join", "update", "leave"
MAX_STATE_BYTES = 1024  # a member's state, as JSON: small, so many fit an event


@dataclass(frozen=True)
class Member:
    """Someone at a place."""

    place: str
    key: str
    who: str
    name: str | None
    connection: str
    state: dict[str, Any]
    since: str  # ISO time they came

    def data(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _Connection:
    who: str
    name: str | None
    process: str
    seen: float  # the loop's clock, when last vouched for
    closed_at: float | None = None
    places: set[tuple[str, str]] = field(default_factory=set)


class Presence:
    """One per process and database (`Presence.of`), on that database's hub."""

    _all: "weakref.WeakKeyDictionary[Hub, Presence]" = weakref.WeakKeyDictionary()

    def __init__(
        self, engine: Engine, hub: Hub | None = None, *, grace_s: float = 15.0, ttl_s: float = 120.0
    ):
        if grace_s < 0 or ttl_s <= 0:
            raise ValueError("live: grace_s is 0 or more, ttl_s more than 0")
        self.engine, self._hub = engine, hub
        self.grace_s, self.ttl_s = grace_s, ttl_s
        self.process = secrets.token_hex(6)
        self.connections: dict[str, _Connection] = {}
        self.places: dict[tuple[str, str], dict[str, Member]] = {}
        self._mine: set[str] = set()  # connections whose stream is in this process
        self._tasks: set[asyncio.Task] = set()
        self._ready: asyncio.Future | None = None  # set once this process listens to presence

    @classmethod
    def of(cls, engine: Engine, **options: Any) -> "Presence":
        """This process's presence for that database (one per hub)."""
        hub = Hub.of(engine)
        if hub not in cls._all:
            cls._all[hub] = cls(engine, hub, **options)
        return cls._all[hub]

    @property
    def hub(self) -> Hub:
        if self._hub is None:
            self._hub = Hub.of(self.engine)
        return self._hub

    # --- a stream's life ------------------------------------------------------------------------

    async def open(self, who: str, name: str | None = None) -> str:
        """A stream opened for `who`: its connection id (sent in `ready`)."""
        await self._start()
        conn = secrets.token_urlsafe(12)
        self.connections[conn] = _Connection(who, _short(name), self.process, self._now())
        self._mine.add(conn)
        await self._say("open", {"connection": conn, "who": who, "name": _short(name),
                                 "process": self.process})  # fmt: skip
        return conn

    def closed(self, connection: str) -> None:
        """Its stream ended: it leaves every place after `grace_s`."""
        c = self.connections.get(connection)
        if c is None or connection not in self._mine:
            return
        c.closed_at = self._now()
        self._spawn(self._leave_later(connection))

    # --- what an app's routes call ----------------------------------------------------------------

    async def set(
        self, connection: str, who: str, place: str, key: Any, state: dict[str, Any] | None = None
    ) -> Member:
        """`who`, watching on `connection`, is at `place` `key` with `state`. Sent only if it
        changed. LookupError: no such open connection; PermissionError: it isn't theirs."""
        c = self._theirs(connection, who)
        place, key, state = check_name(place), _key(key), state or {}
        if len(json.dumps(state, default=str)) > MAX_STATE_BYTES:
            raise ValueError(f"live: a presence state is at most {MAX_STATE_BYTES} bytes")
        here = self.places.get((place, key), {}).get(connection)
        if here is not None and here.state == state:
            return here
        member = Member(place, key, who, c.name, connection, state,
                        here.since if here else datetime.now(UTC).isoformat())  # fmt: skip
        self._join(member)
        await self._publish(member, UPDATE if here else JOIN)
        return member

    async def leave(self, connection: str, who: str, place: str, key: Any) -> None:
        """`who` left `place` `key` (said so: at once)."""
        self._theirs(connection, who)
        member = self._part(connection, check_name(place), _key(key))
        if member is not None:
            await self._publish(member, LEAVE)

    def at(self, place: str, key: Any) -> list[Member]:
        """Who is at `place` `key` now, in any process (as this one knows)."""
        return sorted(self.places.get((place, _key(key)), {}).values(), key=lambda m: m.since)

    def present(self, names: Any, key: Any = None, allow: Allow | None = None) -> list[dict]:
        """Everyone a watcher of `names` (and `key`) that `allow` lets through would hear of: the
        snapshot its `ready` carries."""
        selector = Selector.of(names, key)
        out = []
        for members in self.places.values():
            for m in members.values():
                e = Event.new(f"{PREFIX}.{m.place}.{JOIN}", m.data(), key=m.key)
                if selector.matches(e) and _allowed(allow, e):
                    out.append(m.data())
        return sorted(out, key=lambda d: d["since"])

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        for t in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t

    # --- inside ---------------------------------------------------------------------------------

    def _theirs(self, connection: str, who: str) -> _Connection:
        c = self.connections.get(connection)
        if c is None or c.closed_at is not None:
            raise LookupError("live: no open connection by that id (open the stream first)")
        if c.who != who:
            raise PermissionError("live: that connection isn't theirs")
        return c

    def _join(self, m: Member) -> None:
        self.places.setdefault((m.place, m.key), {})[m.connection] = m
        c = self.connections.get(m.connection)
        if c is not None:
            c.places.add((m.place, m.key))
            c.seen = self._now()

    def _part(self, connection: str, place: str, key: str) -> Member | None:
        members = self.places.get((place, key), {})
        m = members.pop(connection, None)
        if not members:
            self.places.pop((place, key), None)
        c = self.connections.get(connection)
        if c is not None:
            c.places.discard((place, key))
        return m

    async def _leave_later(self, connection: str) -> None:
        await asyncio.sleep(self.grace_s)
        c = self.connections.get(connection)
        if c is None or c.closed_at is None:
            return
        for place, key in list(c.places):
            m = self._part(connection, place, key)
            if m is not None:
                await self._publish(m, LEAVE)
        self.connections.pop(connection, None)
        self._mine.discard(connection)
        await self._say("close", {"connection": connection})

    async def _publish(self, m: Member, kind: str) -> None:
        # `by`: this process applied it already; its echo, arriving late, must not undo a later
        # change (a leave after an update).
        await self._send(f"{PREFIX}.{m.place}.{kind}", {**m.data(), "by": self.process}, m.key)

    async def _say(self, what: str, data: dict[str, Any]) -> None:
        await self._send(f"{SYSTEM}.{what}", data, None)

    async def _send(self, name: str, data: dict[str, Any], key: str | None) -> None:
        from meydan.live import publish_now  # noqa: PLC0415 (live imports this module)

        try:
            await asyncio.to_thread(publish_now, self.engine, name, data, key=key)
        except Exception:  # timeliness, never integrity: the others catch up at the next sync
            log.warning("live: presence not published (%s)", name, exc_info=True)

    # Every process listens to presence and keeps the replica.
    async def _start(self) -> None:
        if self._ready is None:
            self._ready = asyncio.get_running_loop().create_future()
            self._spawn(self._listen(self._ready))
            self._spawn(self._beat())
            await self._ready
            await self._say("sync", {"process": self.process})  # the others: say who is here
        await self._ready

    async def _listen(self, ready: asyncio.Future) -> None:
        try:
            watching = self.hub.subscribe([PREFIX, SYSTEM], buffer=4096)
            sub = await watching.__aenter__()
        except Exception as e:
            ready.set_exception(e)
            self._ready = None  # the next open tries again
            raise
        try:
            ready.set_result(None)
            async for e in sub:
                try:
                    await self._heard(e)
                except Exception:  # noqa: BLE001 (one odd event must not stop presence)
                    log.warning("live: a presence event was not applied", exc_info=True)
        finally:
            await watching.__aexit__(None, None, None)

    async def _heard(self, e: Event) -> None:
        if e.name == RESET:  # we may have missed some: ask everyone again
            await self._say("sync", {"process": self.process})
            return
        d = e.data
        if e.name.startswith(PREFIX + "."):
            if d.get("by") == self.process:
                return  # ours: applied when we said it
            kind = e.name.rsplit(".", 1)[1]
            m = Member(**{k: d[k] for k in Member.__dataclass_fields__})
            if kind == LEAVE:
                self._part(m.connection, m.place, m.key)
                return
            if m.connection not in self.connections:  # another process's (its open came first)
                self.connections[m.connection] = _Connection(m.who, m.name, "", self._now())
            self._join(m)
            return
        what = e.name.rsplit(".", 1)[1]
        if what == "open":
            c = self.connections.setdefault(
                d["connection"], _Connection(d["who"], d.get("name"), d["process"], self._now())
            )
            c.process, c.seen = d["process"], self._now()
        elif what == "close":
            if d["connection"] not in self._mine:
                self._forget(d["connection"], local_leaves=False)
        elif what == "alive":
            for conn in d["connections"]:
                if conn in self.connections:
                    self.connections[conn].seen = self._now()
        elif what == "sync" and d.get("process") != self.process:
            await self._say_mine()

    async def _say_mine(self) -> None:
        for conn in list(self._mine):
            c = self.connections.get(conn)
            if c is None:
                continue
            await self._say("open", {"connection": conn, "who": c.who, "name": c.name,
                                     "process": self.process})  # fmt: skip
            for place, key in list(c.places):
                m = self.places.get((place, key), {}).get(conn)
                if m is not None:
                    await self._publish(m, UPDATE)

    async def _beat(self) -> None:
        every = self.ttl_s / 3
        while True:
            await asyncio.sleep(every)
            mine = [c for c in self._mine if c in self.connections]
            for chunk in _chunks(mine, 200):  # ~20 bytes each: well under the 7999
                await self._say("alive", {"process": self.process, "connections": chunk})
            now = self._now()
            for conn in [c for c, v in self.connections.items()
                         if c not in self._mine and now - v.seen > self.ttl_s]:  # fmt: skip
                self._forget(conn, local_leaves=True)

    def _forget(self, connection: str, *, local_leaves: bool) -> None:
        """A connection nobody vouches for: its member leaves, told to this process's watchers
        only (every process sweeps for itself)."""
        c = self.connections.pop(connection, None)
        if c is None:
            return
        for place, key in list(c.places):
            m = self._part(connection, place, key)
            if m is not None and local_leaves:
                self.hub.fanout.dispatch(
                    Event.new(f"{PREFIX}.{m.place}.{LEAVE}", m.data(), key=m.key)
                )

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro, name="meydan.live.presence")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()


def _key(key: Any) -> str:
    checked = check_key(key)
    if checked is None:
        raise ValueError("live: a place needs a key (what thing, e.g. an id)")
    return checked


def _short(name: str | None) -> str | None:
    return name[:100] if name else None


def _allowed(allow: Allow | None, e: Event) -> bool:
    if allow is None:
        return True
    try:
        return bool(allow(e))
    except Exception:  # noqa: BLE001 (a rule that fails hides it, as in the fan-out)
        return False


def _chunks(items: list[str], size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


__all__ = ["JOIN", "LEAVE", "MAX_STATE_BYTES", "PREFIX", "UPDATE", "Member", "Presence"]

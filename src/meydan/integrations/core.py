"""Layer 4, meaning: where a Meydan App says which protocols it speaks and what each message does.
It joins the layers below: who (peers), carrying (mailbox), and the protocols' definitions.
"""

import json
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, Row, select

from meydan.bridge import Bridge, Event
from meydan.bus import emit
from meydan.integrations.errors import RefusedError
from meydan.integrations.mailbox import Mailbox
from meydan.integrations.peers import Peers
from meydan.integrations.protocol import Kind, Protocol

BATCH = 100
AHEAD = timedelta(minutes=5)  # how far ahead the external system's clock may be
ANSWER = "_answer"
ACCEPTED = {"status": "accepted"}
MEYDAN_APP, EXTERNAL_SYSTEM = "meydan_app", "external_system"  # the two sides, always so named


@dataclass(frozen=True)
class Message:
    integration: str
    id: str
    kind: Kind
    data: Any  # an instance of the kind's model (of its answer's, in `on_answer`)
    at: datetime
    re: str | None = None  # the message this one answers


@dataclass(frozen=True)
class Page:
    messages: list[dict]
    cursor: str
    missed: bool  # something was left out: too old, no longer allowed, or dropped by a cancel
    more: bool


def _parse(model: type[BaseModel], data: Any) -> BaseModel:
    """Refusals say where, what kind, and what the definition asks for there; never the value: it
    may be someone's phone number."""

    def one(p: dict) -> str:
        field = model.model_fields.get(p["loc"][0]) if len(p["loc"]) == 1 else None
        asks = f" ({field.description})" if field and field.description else ""
        return f"{'.'.join(map(str, p['loc'])) or 'data'}: {p['type'].replace('_', ' ')}{asks}"

    try:
        return model.model_validate(data if data is not None else {})
    except ValidationError as e:
        found = e.errors(include_input=False, include_url=False, include_context=False)
        raise RefusedError("; ".join(map(one, found))[:480]) from None


def _plain(value: BaseModel) -> dict:
    out = value.model_dump(mode="json")
    if "\\u0000" in json.dumps(out):
        raise RefusedError("data: holds a null character")
    return out


@dataclass(frozen=True)
class Health:
    """How one integration is doing, read from what is stored. Never a reason to restart the
    Meydan App: the external system may simply be down."""

    integration: str
    state: str  # live | trial | off | ended
    ok: bool
    why: str | None  # the first thing that is wrong, for whoever looks
    seen_at: datetime | None  # the external system's last proven request
    to_handle: int  # the system said, the Meydan App has not handled
    unread: int  # the Meydan App said, the system has not read
    given_up: int  # the system said, given up on, in the last day
    refused: int  # refused at the door, in the last day


class Integrations:
    """The Meydan App's side. `bridge`: its worker handles what external systems say, and its
    keyring keeps their keys.
    `plays`: the protocols this Meydan App speaks, and its role in each."""

    def __init__(self, bridge: Bridge, *, plays: Mapping[Protocol, str]):
        if bridge.keyring is None:
            raise ValueError("integrations keep public keys: give the Bridge a keyring")
        if bridge.integrations is not None:
            raise ValueError("this bridge already has its integrations")
        self.engine, self.t, self.plays = bridge.engine, bridge.t, dict(plays)
        self.peers, self.box = Peers(bridge.engine, bridge.t, bridge.keyring), Mailbox(bridge.t)
        self.hears: dict[str, Kind] = {}  # what an external system may say
        self.says: dict[str, Kind] = {}  # what the Meydan App may say
        for protocol, role in plays.items():
            protocol.other(role)
            for k in protocol.kinds.values():
                (self.says if k.by == role else self.hears)[k.wire] = k
        self._on: dict[str, Callable] = {}
        self._trial: dict[str, Callable] = {}
        bridge.integrations = self  # its worker hands over what systems say

    # --- what a message does ---

    def _register(self, table: dict, key: str, known: bool) -> Callable:
        if not known:
            raise ValueError(f"{key}: an external system never says this")
        if key in table:
            raise ValueError(f"{key} already has a handler")

        def keep(f: Callable) -> Callable:
            table[key] = f
            return f

        return keep

    def on(self, kind: Kind) -> Callable:
        """What an external system says. An event: `f(conn, msg)`, by the worker, tried again if it
        fails. A query or request: `f(conn, msg) -> answer`, at once; raise `RefusedError` to say
        no.

        Whoever else cares about an event hears of it on the bus, as the fact `kind.wire`: see
        `message`."""
        return self._register(self._on, kind.wire, kind.wire in self.hears)

    def message(self, conn: Connection, id: uuid.UUID) -> Message | None:
        """The event a fact on the bus is about (its `subject_id`). None once what it said was
        forgotten."""
        row = self.box.kept(conn, id)
        if row is None or "data" not in row.payload:
            return None
        kind = self.hears[row.type]
        value = kind.data.model_validate(row.payload["data"])
        return Message(row.connection, row.event_id, kind, value, row.sent_at)

    def on_answer(self, kind: Kind) -> Callable:
        """A system's answer to the Meydan App's query or request: `f(conn, msg)`; `msg.re` is the
        id it was asked with."""
        known = kind.wire in self.says and kind.answer is not None
        return self._register(self._on, kind.wire + ANSWER, known)

    def on_trial(self, kind: Kind) -> Callable:
        """Stands in for `on(kind)` in an integration on trial. Without one an event is only
        recorded, and a query or request is refused."""
        return self._register(self._trial, kind.wire, kind.wire in self.hears)

    # --- meeting and parting ---

    def _names(self, allow: Iterable[Protocol | Kind]) -> list[str]:
        """As kept: a protocol by its name (what it gains later passes too), a message by its
        `type`."""
        spoken = {p.name for p in self.plays} | self.hears.keys() | self.says.keys()
        names = sorted({a.name if isinstance(a, Protocol) else a.wire for a in allow})
        if unknown := [n for n in names if n not in spoken]:
            raise ValueError(f"this Meydan App does not speak {', '.join(unknown)}")
        return names

    def wires(self, allow: Iterable[str]) -> set[str]:
        """The messages, by `type`, that an `allow` as kept lets pass now."""
        kinds = (*self.hears.values(), *self.says.values())
        return {k.wire for k in kinds if k.wire in allow or k.protocol in allow}

    def invite(
        self,
        conn: Connection,
        name: str,
        *,
        allow: Iterable[Protocol | Kind],
        trial: bool | None = None,
        replaces: bool = False,
        ttl: timedelta = timedelta(hours=24),
        by: str | None = None,
    ) -> str:
        """A code to hand to `name`, good once. `allow`: what may pass, either way: whole
        protocols (with what they gain later) or single messages; nothing else does. `trial`:
        whether it starts on trial; left out, a new system does, and one that was live comes back
        live. `replaces`: it may take over an active one, or a plain connection of that name."""
        return self.peers.invite(
            conn, name, allow=self._names(allow), trial=trial, replaces=replaces, ttl=ttl, by=by
        )

    def pair(self, conn: Connection, code: str, key: str | None) -> dict:
        """The external system answers an invitation with its public key. What this returns, and its
        private key, is all it needs to keep."""
        row = self.peers.pair(conn, code, key)
        return {
            "integration": row.endpoint_id,
            "trial": row.trial,
            "cursor": str(self.box.start(conn, row.name)),
        }

    def allow(self, conn: Connection, name: str, allow: Iterable[Protocol | Kind]) -> None:
        """What may pass from now on, in place of what might before. Nobody pairs again."""
        self.peers.change(conn, name, allow=self._names(allow))

    def go_live(self, conn: Connection, name: str) -> None:
        """The trial went well: from now on messages reach the handlers. The external system
        changes nothing."""
        self.peers.change(conn, name, trial=False)

    def cancel(self, conn: Connection, name: str, by: str = MEYDAN_APP) -> None:
        """Either side, at any time. Nothing passes after it; what is still waiting is dropped."""
        self.peers.end(conn, name, by)
        self.box.drop(conn, name)

    def spoken(self, conn: Connection, name: str) -> list[str]:
        """What may pass now, by its `type`."""
        return sorted(self.wires(self.peers.hold(conn, name).allow))

    # --- from the external system to the Meydan App ---

    def receive(
        self, name: str, wire: str, id: str, data: Any, at: datetime | None = None
    ) -> tuple[dict, bool]:
        """One message, in a transaction of its own. Returns what to answer, and whether it is a
        repeat. A refusal is recorded, then raised."""
        try:
            with self.engine.begin() as conn:
                peer = self.peers.hold(conn, name)
                asked = self.says.get(wire.removesuffix(ANSWER)) if wire.endswith(ANSWER) else None
                kind = asked if asked and asked.answer else self.hears.get(wire)
                if kind is None:
                    raise RefusedError(f"no such message: {wire}")
                if kind.wire not in self.wires(peer.allow):
                    raise RefusedError(f"{kind.wire} is not allowed in this integration")
                if kind is asked:
                    return self._answered(conn, name, kind, id, data)
                return self._said(conn, peer, kind, id, data, at)
        except RefusedError as e:
            self.peers.note(name, wire, str(e))
            raise

    def _said(self, conn, peer: Row, kind: Kind, id, data, at) -> tuple[dict, bool]:
        now = datetime.now(UTC)
        if not isinstance(id, str) or not 1 <= len(id) <= 255 or not id.isprintable():
            raise RefusedError(
                "id: 1 to 255 printable characters, your own, the same when you send it again"
            )
        if at is None:
            if kind.what == "event":
                raise RefusedError("at: say when it happened (ISO 8601, with a time zone)")
            at = now
        if at.tzinfo is None:
            raise RefusedError("at: needs a time zone")
        value = _parse(kind.data, data)
        plain = _plain(value)
        # An event waits for the worker; a question is answered below, in this transaction.
        later = kind.what == "event" and not peer.trial
        row_id = self.box.take(
            conn, peer.name, id, type=kind.wire, payload={"type": kind.wire, "data": plain},
            sent_at=at, trial=peer.trial, status="pending" if later else "done",
            handled_at=None if later else now,
        )  # fmt: skip
        if row_id is None:
            # Before the age check: a late repeat of what we already have is not a failure.
            old = self.box.taken(conn, peer.name, id)
            if old.type != kind.wire or old.payload.get("data", plain) != plain:
                raise RefusedError("id: already used for a different message")
            return (old.answer or ACCEPTED), True
        if at < now - kind.lives:
            raise RefusedError(f"at: too old, this is only useful for {kind.lives}")
        if at > now + AHEAD:
            raise RefusedError("at: in the future; check your clock")
        msg = Message(peer.name, id, kind, value, at)
        handler = (self._trial if peer.trial else self._on).get(kind.wire)
        if kind.what == "event":
            if peer.trial:
                if handler:
                    handler(conn, msg)
            else:  # who said it and where it is kept; what it says may be about people: `message`
                emit(conn, self.t, kind.wire, key=str(row_id), subject_id=row_id,
                     data={"integration": peer.name})  # fmt: skip
            return ACCEPTED, False
        if handler is None:
            raise RefusedError(
                f"{kind.wire} is not answered {'on trial' if peer.trial else 'here'}"
            )
        answer = kind.answer.model_validate(handler(conn, msg)).model_dump(mode="json")
        self.box.answered(conn, row_id, answer)
        return answer, False

    def _answered(self, conn, name: str, asked: Kind, re, data) -> tuple[dict, bool]:
        """The system's answer to something the Meydan App asked: `re` is that message's id."""
        now = datetime.now(UTC)
        q = self.box.said(conn, name, re)
        if q is None or q.type != asked.wire:
            raise RefusedError("re: nothing was asked with this id")
        plain = _plain(_parse(asked.answer, data))
        if q.status == "answered":
            if q.answer is not None and q.answer != plain:
                raise RefusedError("re: already answered differently")
            return ACCEPTED, True
        if q.status == "dropped" or q.at < now - asked.lives:
            raise RefusedError("re: too late, the question is closed")
        self.box.close(conn, q.seq, plain)
        wire = asked.wire + ANSWER
        heard = wire in self._on
        self.box.take(  # no system can use this id: a tab isn't printable
            conn, name, f"answer\t{q.seq}", type=wire, sent_at=now,
            payload={"type": wire, "re": re, "data": plain},
            status="pending" if heard else "done", handled_at=None if heard else now,
        )  # fmt: skip
        return ACCEPTED, False

    # --- from the Meydan App to the external system ---

    def send(
        self,
        conn: Connection,
        name: str,
        kind: Kind,
        data: BaseModel | None = None,
        *,
        id: str | None = None,
    ) -> str:
        """Say or ask something, in the caller's transaction: it goes if that commits. Returns its
        id; the same `id` again does nothing."""
        if kind.wire not in self.says:
            raise ValueError(f"{kind.wire} is not the Meydan App's to say")
        value = kind.data.model_validate(data if data is not None else {})
        id = id or f"msg_{uuid.uuid4().hex}"
        if kind.wire not in self.wires(self.peers.hold(conn, name).allow):
            raise RefusedError(f"{kind.wire} is not allowed in this integration")
        self.box.put(conn, name, id, type=kind.wire, data=_plain(value), at=datetime.now(UTC))
        return id

    def read(self, name: str, cursor: str | None, limit: int = BATCH) -> Page:
        """What the Meydan App said after `cursor`. Asking from a cursor says the system has what is
        before it. No cursor: from now on."""
        with self.engine.begin() as conn:
            peer = self.peers.hold(conn, name)
            if cursor is None:
                return Page([], str(self.box.last(conn, name)), False, False)
            if not (cursor.isascii() and cursor.isdigit() and len(cursor) <= 18):
                raise RefusedError("cursor: use the one you were given")
            rows, more = self.box.after(conn, name, int(cursor), max(1, min(limit, BATCH)))
        now, may = datetime.now(UTC), self.wires(peer.allow)

        def good(r: Row) -> bool:
            kind = self.says.get(r.type)  # None: the app stopped saying this
            return (
                kind is not None
                and r.type in may
                and r.at >= now - kind.lives
                and r.data is not None
                and r.status in ("waiting", "read")
            )

        out = [
            {"id": r.message_id, "type": r.type, "at": r.at.isoformat(), "data": r.data}
            for r in rows
            if good(r)
        ]
        missed = any(not good(r) and r.status != "answered" for r in rows)
        return Page(out, str(rows[-1].seq) if rows else cursor, missed, more)

    # --- for the bridge's worker ---

    def handler(self, wire: str) -> Callable[[Connection, Event], None] | None:
        f = self._on.get(wire)
        if f is None:
            return None
        answer = wire.endswith(ANSWER)
        kind = self.says[wire.removesuffix(ANSWER)] if answer else self.hears[wire]
        model = kind.answer if answer else kind.data

        def handle(conn: Connection, e: Event) -> None:
            if "data" not in e.payload:
                raise RefusedError("what it said was already forgotten")
            data = model.model_validate(e.payload["data"])
            f(conn, Message(e.connection, e.event_id, kind, data, e.sent_at, e.payload.get("re")))

        return handle

    def hold_for(self, conn: Connection, event: Event) -> None:
        self.peers.hold(conn, event.connection)

    def forget(self, keep: timedelta = timedelta(days=30)) -> int:
        """Empty what integrations' finished messages said (people's data) after `keep`."""
        c = self.t.connections
        with self.engine.begin() as conn:
            names = conn.scalars(select(c.c.name).where(c.c.allow.is_not(None))).all()
            return self.box.forget(conn, list(names), keep)

    # --- how they are doing ---

    def health(self, *, late: timedelta = timedelta(minutes=5)) -> list[Health]:
        """Every integration. Not ok: something waits, at either side, for longer than `late`; or
        something was given up on in the last day. Off or ended is ok: someone chose it."""
        c, now = self.t.connections, datetime.now(UTC)
        out = []
        with self.engine.connect() as conn:
            for p in conn.execute(select(c).where(c.c.allow.is_not(None)).order_by(c.c.name)):
                w = self.box.waiting(conn, p.name)
                on = p.status == "on"
                state = (
                    "ended" if p.ended_at else "off" if not on else "trial" if p.trial else "live"
                )

                def slow(since: datetime | None) -> bool:
                    return since is not None and now - since > late

                why = None
                if on and slow(w["unread"][1]):
                    why = "the external system has not come to read what was said to it"
                elif on and slow(w["to_handle"][1]):
                    why = "the Meydan App has not handled what the external system said"
                elif on and w["dead"][0]:
                    why = "something the external system said was given up on"
                out.append(
                    Health(
                        p.name, state, why is None, why, p.seen_at, w["to_handle"][0],
                        w["unread"][0], w["dead"][0], self.peers.refused(conn, p.name),
                    )
                )  # fmt: skip
        return out

"""Audience: whom something is for, named once, resolved at the moment it is needed
(docs/audience.md). Experimental.

An **audience** is a named question the app can ask its own data: "everyone taking part in this
event", "those who lost their first match", "those with nothing on between 14:00 and 16:00".
The app writes how it is answered (`resolve`); meydan gives every audience the same shape, so
the same code (a send, a count, a screen, an agent's tool) works with any of them.

An audience is never stored as a list. It is resolved when it is asked (people join and leave,
matches end), so a count shown a minute ago may differ from the people a send reaches. Whatever
acts on an audience keeps the people it acted on, as they were then.

    PARTICIPANTS = Audience(
        "app.event.participants",
        "Participants",
        resolve=participants,  # (conn, params) -> Iterable[Member]
        params=EventParams,  # a pydantic model: what the question needs
        description="Everyone registered for the event, paid or not.",
    )
    audiences = Audiences([PARTICIPANTS])
    people = audiences.members(conn, "app.event.participants", {"event_id": event_id})
    now = reachable(conn, tables, runtime.rules, people)  # who we may write to freely, now
    now.count("open"), now.count("closed"), now.count("never")

An audience may name what it knows about each person (**attributes**: status, team, level), each
member carrying its value in `data`. **Conditions** narrow it, as data a screen or an agent puts
together: values of one attribute are alternatives (or), conditions together must all hold (and).
`only` keeps the people someone picked by hand. `facets` counts each value, for choosing.

    audiences.members(conn, name, params, where=[Condition("team", ("none",))])
    audiences.facets(conn, name, params)  # [Facet(attribute, [(value, count), ...]), ...]
"""

import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import Connection

from meydan.runtime.reach import Reach, reach_many
from meydan.runtime.tables import RuntimeTables

Status = Literal["open", "closed", "never"]


@dataclass(frozen=True)
class Member:
    """One person in an audience: the actor, how to address them (`name`, e.g. a first name),
    and what the app needs about them where it acts (`data`, e.g. a registration's id)."""

    actor_id: uuid.UUID
    name: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)


Resolver = Callable[[Connection, Any], Iterable[Member]]


@dataclass(frozen=True)
class Value:
    """One value an attribute may have: `key` as members carry it in `data`, `label` for people."""

    key: str
    label: str


@dataclass(frozen=True)
class Attribute:
    """What an audience knows about each member, under `key` in their `data`: one value, or a
    list of them (someone in two groups). `values`: the known ones, in order; empty: whatever the
    members carry (free answers), each its own label."""

    key: str
    label: str
    values: tuple[Value, ...] = ()

    def label_of(self, key: str) -> str:
        return next((v.label for v in self.values if v.key == key), key)


Attributes = Sequence[Attribute] | Callable[[Connection, Any], Sequence[Attribute]]


@dataclass(frozen=True)
class Condition:
    """A member's `key` is one of `values` (or, with `negate`, none of them). Stored as data
    (`to_dict`, `from_dict`), e.g. with what was sent to whom."""

    key: str
    values: tuple[str, ...]
    negate: bool = False

    def matches(self, member: Member) -> bool:
        hit = bool(set(_keys(member.data.get(self.key))) & set(self.values))
        return hit != self.negate

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "values": list(self.values), "negate": self.negate}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Condition":
        return cls(str(d["key"]), tuple(str(v) for v in d.get("values") or ()),
                   bool(d.get("negate", False)))  # fmt: skip


def _keys(value: Any) -> list[str]:
    """A member's value(s) as keys: none, one, or a list of them."""
    if value is None:
        return []
    if isinstance(value, list | tuple | set | frozenset):
        return [str(v) for v in value]
    return [str(value)]


@dataclass(frozen=True)
class Facet:
    """An attribute and how many members have each value, known values first in their order."""

    attribute: Attribute
    counts: tuple[tuple[Value, int], ...]


@dataclass(frozen=True)
class Audience:
    """A named question about the app's people. `resolve(conn, params)` answers it: `params` is
    an instance of the `params` model (None when it takes none). `label` and `description` are
    for people and agents choosing one. `attributes`: what it knows about each member (a list,
    or `(conn, params) -> list` when they depend on the parameters, e.g. an event's own
    questions)."""

    name: str
    label: str
    resolve: Resolver
    params: type[BaseModel] | None = None
    description: str = ""
    attributes: Attributes = ()


class UnknownAudienceError(KeyError):
    pass


class Audiences:
    """The app's audiences, by name."""

    def __init__(self, audiences: Iterable[Audience]):
        self._by_name: dict[str, Audience] = {}
        for a in audiences:
            if a.name in self._by_name:
                raise ValueError(f"two audiences named {a.name!r}")
            self._by_name[a.name] = a

    def __iter__(self):
        return iter(self._by_name.values())

    def get(self, name: str) -> Audience:
        try:
            return self._by_name[name]
        except KeyError:
            raise UnknownAudienceError(name) from None

    @staticmethod
    def _checked(a: Audience, params: Mapping[str, Any] | BaseModel | None) -> Any:
        if a.params is None:
            if params:
                raise ValueError(f"audience {a.name!r} takes no parameters")
            return None
        return a.params.model_validate(
            params.model_dump() if isinstance(params, BaseModel) else (params or {})
        )

    @staticmethod
    def _attributes(conn: Connection, a: Audience, checked: Any) -> list[Attribute]:
        return list(a.attributes(conn, checked) if callable(a.attributes) else a.attributes)

    def attributes(
        self, conn: Connection, name: str, params: Mapping[str, Any] | BaseModel | None = None
    ) -> list[Attribute]:
        """What the audience knows about its members (for these parameters)."""
        a = self.get(name)
        return self._attributes(conn, a, self._checked(a, params))

    def members(
        self,
        conn: Connection,
        name: str,
        params: Mapping[str, Any] | BaseModel | None = None,
        *,
        where: Iterable[Condition] = (),
        only: Iterable[uuid.UUID] | None = None,
    ) -> list[Member]:
        """Who is in it now, each person once (the first time the app named them), in the app's
        order. `params` are checked against the audience's model (pydantic ValidationError).
        `where`: only those every condition holds for (ValueError on an attribute the audience
        doesn't have, or a value it doesn't know); `only`: only these people."""
        a = self.get(name)
        checked = self._checked(a, params)
        conditions = list(where)
        if conditions:
            known = {x.key: x for x in self._attributes(conn, a, checked)}
            for c in conditions:
                attr = known.get(c.key)
                if attr is None:
                    raise ValueError(f"audience {name!r} has no attribute {c.key!r}")
                if attr.values and (odd := set(c.values) - {v.key for v in attr.values}):
                    raise ValueError(f"{c.key!r} has no value {sorted(odd)!r}")
        picked = None if only is None else set(only)
        seen: set[uuid.UUID] = set()
        out = []
        for m in a.resolve(conn, checked):
            if m.actor_id in seen:
                continue
            seen.add(m.actor_id)
            if picked is not None and m.actor_id not in picked:
                continue
            if all(c.matches(m) for c in conditions):
                out.append(m)
        return out

    def facets(
        self,
        conn: Connection,
        name: str,
        params: Mapping[str, Any] | BaseModel | None = None,
        members: Sequence[Member] | None = None,
    ) -> list[Facet]:
        """How many of `members` (default: everyone in it now) have each value of each attribute:
        known values in their order (also those nobody has), then values only members carry."""
        a = self.get(name)
        checked = self._checked(a, params)
        people = members if members is not None else self.members(conn, name, params)
        out = []
        for attr in self._attributes(conn, a, checked):
            counts: dict[str, int] = {v.key: 0 for v in attr.values}
            for m in people:
                for k in _keys(m.data.get(attr.key)):
                    counts[k] = counts.get(k, 0) + 1
            values = {v.key: v for v in attr.values}
            out.append(Facet(attr, tuple(
                (values.get(k) or Value(k, k), n) for k, n in counts.items()
            )))  # fmt: skip
        return out


@dataclass(frozen=True)
class Reachable:
    """A member and where they are now (`reach`, None if they never wrote to us)."""

    member: Member
    reach: Reach | None

    @property
    def status(self) -> Status:
        """`open`: free-form messages reach them now (inside the reply window); `closed`: only
        what the channel allows outside it (a template); `never`: they never wrote to us."""
        if self.reach is None:
            return "never"
        return "open" if self.reach.window_open else "closed"


@dataclass(frozen=True)
class Reachability:
    people: tuple[Reachable, ...]

    def __iter__(self):
        return iter(self.people)

    def __len__(self) -> int:
        return len(self.people)

    def count(self, status: Status) -> int:
        return sum(1 for p in self.people if p.status == status)

    def only(self, status: Status) -> list[Reachable]:
        return [p for p in self.people if p.status == status]


def reachable(
    conn: Connection,
    t: RuntimeTables,
    rules: Any,
    members: Iterable[Member],
    *,
    channel: str | None = None,
) -> Reachability:
    """Where each member is now (one query): the conversation and address they last wrote from
    and whether their reply window is open. `rules`: the runtime's (`Runtime.rules`)."""
    people = list(members)
    where = reach_many(conn, t, rules, (m.actor_id for m in people), channel=channel)
    return Reachability(tuple(Reachable(m, where.get(m.actor_id)) for m in people))


__all__ = [
    "Attribute",
    "Audience",
    "Audiences",
    "Condition",
    "Facet",
    "Member",
    "Reachability",
    "Reachable",
    "UnknownAudienceError",
    "Value",
    "reachable",
]

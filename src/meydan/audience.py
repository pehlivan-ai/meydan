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
"""

import uuid
from collections.abc import Callable, Iterable, Mapping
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
class Audience:
    """A named question about the app's people. `resolve(conn, params)` answers it: `params` is
    an instance of the `params` model (None when it takes none). `label` and `description` are
    for people and agents choosing one."""

    name: str
    label: str
    resolve: Resolver
    params: type[BaseModel] | None = None
    description: str = ""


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

    def members(
        self, conn: Connection, name: str, params: Mapping[str, Any] | BaseModel | None = None
    ) -> list[Member]:
        """Who is in it now, each person once (the first time the app named them), in the app's
        order. `params` are checked against the audience's model (pydantic ValidationError)."""
        a = self.get(name)
        if a.params is None:
            if params:
                raise ValueError(f"audience {name!r} takes no parameters")
            checked = None
        else:
            checked = a.params.model_validate(
                params.model_dump() if isinstance(params, BaseModel) else (params or {})
            )
        seen: set[uuid.UUID] = set()
        out = []
        for m in a.resolve(conn, checked):
            if m.actor_id not in seen:
                seen.add(m.actor_id)
                out.append(m)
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
    "Audience",
    "Audiences",
    "Member",
    "Reachability",
    "Reachable",
    "UnknownAudienceError",
    "reachable",
]

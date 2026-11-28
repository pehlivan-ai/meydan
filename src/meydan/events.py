"""Organized events: something someone organizes for others (a concert, a conference, a race,
a festival), and its crew: the people who run it, each with roles (docs/events.md). Experimental.

An event is the app's own row (its table, its fields: a concert with a line-up, a conference
with tracks); meydan knows it by a reference "<type>:<id>" and gives what every
organized event has in common:

- **crew** and **roles**: the crew are the people tied to the event; each acts within their
  roles, as the app's kind defines them (an organizer; a stage manager, a door; a moderator, a
  judge). Roles are meydan.access assignments on the event's object (data first, OpenFGA
  follows), so the app's access model decides what each role may do. Every change is audited and
  becomes a domain event on the bus (`event.role.assigned`, `event.role.removed`).

Seams, documented and not built: **participation** (people or parties take part: a party's
subject is the event's reference, meydan.party), **tickets** (meydan.pay dues), and the
**program** (sub-events in time and place: sessions, sets, rounds; meydan.booking for the
places). What happens inside an event (its own operations: a running order, rounds and
results) is the app's.

Not to be confused with **domain events** (something happened in the system): those are
meydan.bus, which was called meydan.events until 0.56.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, insert, select

from meydan.bus import emit
from meydan.runtime.tables import RuntimeTables


@dataclass(frozen=True)
class Role:
    name: str  # as the access model has it: "organizer", "stage_manager"
    label: str  # as people read it, in the app's language


@dataclass(frozen=True)
class Kind:
    """One kind of organized event, as the app defines it."""

    name: str  # "app.concert": the app's name first, so kinds of different apps never clash
    object_type: str  # the access model's type for it: "concert"
    roles: Sequence[Role]  # the roles its crew may hold, most senior first

    def role(self, name: str) -> Role:
        for r in self.roles:
            if r.name == name:
                return r
        raise EventError("unknown_role")


@dataclass(frozen=True)
class Assignment:
    role: Role
    granted_by: uuid.UUID | None
    granted_at: datetime


@dataclass(frozen=True)
class CrewMember:
    """Someone tied to the event, with their roles there (most senior first)."""

    actor_id: uuid.UUID
    roles: tuple[Assignment, ...]

    def has(self, role: str) -> bool:
        return any(a.role.name == role for a in self.roles)


class EventError(Exception):
    """Why a change was refused: unknown_kind, unknown_role."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Events:
    """The app's kinds of organized events, their crews and roles. Built once (composition
    root)."""

    def __init__(self, tables: RuntimeTables, kinds: Mapping[str, Kind] | Sequence[Kind]):
        self.t = tables
        items = kinds.values() if isinstance(kinds, Mapping) else kinds
        self.kinds = {k.name: k for k in items}

    def kind(self, name: str) -> Kind:
        try:
            return self.kinds[name]
        except KeyError:
            raise EventError("unknown_kind") from None

    def ref(self, kind: str, event_id: uuid.UUID | str) -> str:
        """The event's object, as the access model and other primitives name it."""
        return f"{self.kind(kind).object_type}:{event_id}"

    def crew(self, conn: Connection, kind: str, event_id: uuid.UUID | str) -> list[CrewMember]:
        """Who runs it, each once with their roles: by their most senior role, then by when they
        were given it."""
        k = self.kind(kind)
        g = self.t.grants
        rows = conn.execute(
            select(g.c.actor_id, g.c.scope, g.c.granted_by, g.c.created_at)
            .where(g.c.object == self.ref(kind, event_id), g.c.revoked_at.is_(None),
                   g.c.scope.in_([r.name for r in k.roles]))
            .order_by(g.c.created_at)
        ).all()  # fmt: skip
        order = {r.name: i for i, r in enumerate(k.roles)}
        held: dict[uuid.UUID, list[Assignment]] = {}
        for r in rows:  # in the order given
            held.setdefault(r.actor_id, []).append(
                Assignment(k.role(r.scope), r.granted_by, r.created_at)
            )
        crew = [
            CrewMember(a, tuple(sorted(xs, key=lambda x: order[x.role.name])))
            for a, xs in held.items()
        ]
        return sorted(crew, key=lambda m: order[m.roles[0].role.name])  # stable: then by time

    def events_of(self, conn: Connection, kind: str, actor_id: uuid.UUID) -> list[tuple[str, Role]]:
        """The events of this kind someone is crew on: (event id, role), one per role."""
        from meydan.access import core as access  # extra "access" (OpenFGA)

        k = self.kind(kind)
        prefix = f"{k.object_type}:"
        names = {r.name for r in k.roles}
        return [
            (obj.removeprefix(prefix), k.role(role))
            for role, obj in access.roles_of(conn, self.t, actor_id)
            if obj.startswith(prefix) and role in names
        ]

    def assign_role(self, conn: Connection, kind: str, event_id: uuid.UUID | str,
                    actor_id: uuid.UUID, role: str, *, by: uuid.UUID | None) -> bool:  # fmt: skip
        """Give someone a role on the event (they join its crew). False if they had it."""
        from meydan.access import core as access  # extra "access" (OpenFGA)

        r = self.kind(kind).role(role)
        obj = self.ref(kind, event_id)
        if not access.assign(conn, self.t, actor_id, r.name, obj, granted_by=by):
            return False
        self._record(conn, "event.role.assigned", kind, obj, actor_id, r, by)
        return True

    def remove_role(self, conn: Connection, kind: str, event_id: uuid.UUID | str,
                    actor_id: uuid.UUID, role: str, *, by: uuid.UUID | None) -> bool:  # fmt: skip
        """Take a role away (without roles they leave the crew). False if they didn't have it."""
        from meydan.access import core as access  # extra "access" (OpenFGA)

        r = self.kind(kind).role(role)
        obj = self.ref(kind, event_id)
        if not access.unassign(conn, self.t, actor_id, r.name, obj):
            return False
        self._record(conn, "event.role.removed", kind, obj, actor_id, r, by)
        return True

    def _record(self, conn: Connection, fact: str, kind: str, obj: str, actor_id: uuid.UUID,
                role: Role, by: uuid.UUID | None) -> None:  # fmt: skip
        verb = fact.rsplit(".", 1)[1]
        if by is not None:  # None: an operator's CLI (no actor to audit)
            conn.execute(insert(self.t.audit).values(
                actor_id=by, action=f"event:role:{verb}:{role.name}"[:60], subject_id=actor_id,
            ))  # fmt: skip
        emit(conn, self.t, fact, subject_id=actor_id,
             data={"kind": kind, "event": obj, "role": role.name,
                   "by": str(by) if by else None})  # fmt: skip


__all__ = ["Assignment", "CrewMember", "EventError", "Events", "Kind", "Role"]

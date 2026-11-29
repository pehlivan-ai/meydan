"""Network: who is tied to whom, and how (docs/network.md). Experimental and optional: nothing in
meydan's core uses it; an app adds its table (`define_tables`) and builds a `Network` if it wants.

A **tie** is one directed, typed fact between two people: Ada invited Ben to something, Ben asked
to hear more about it, Ben said he isn't interested, Ada and Ben came together. Ties are
append-only: a later tie says what changed, nothing is edited or deleted, so the network is also
its own history.

A tie starts at a person (an actor) and ends at a person or, until that person writes to us, at an
address (the number Ada gave for Ben). Reads follow an address to whoever owns it now (identity
claims), so ties made before Ben wrote are his once his number is.

The kinds are the app's words ("invited", "interested", "not_interested", "came_with"); a tie
may name what it is about (`subject`, the app's reference: "event:<id>") and where it comes from
(`source`: "seat:<id>", "expectation:<id>"). meydan writes and reads ties; what they mean is the
app's: whom not to ask again, whom to suggest, who someone's people are. Those are the app's
queries over the network (`ties`, `tied`, `neighbors`), not rules built in here. A person's
circle and the growth loops are views of the same network.

    net = Network(tables, network_tables)
    net.tie(conn, ada, "invited", to=Address("tel", "+90555..."), subject="event:42")
    net.tie(conn, ben, "not_interested", to_actor=ada, subject="event:42")
    if net.tied(conn, kind="not_interested", from_actor=ben): ...   # the app's rule
"""

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    Connection,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    Table,
    Text,
    and_,
    exists,
    func,
    insert,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

import meydan.runtime  # noqa: F401 (first: meydan.bus and meydan.runtime import each other)
from meydan import data
from meydan.bus import emit
from meydan.channels.base import Address
from meydan.ids import uuid7
from meydan.runtime.identity import find, owner
from meydan.runtime.tables import RuntimeTables


@dataclass(frozen=True)
class Tie:
    id: uuid.UUID
    from_actor: uuid.UUID
    kind: str
    to_actor: uuid.UUID | None  # who it ends at now (an address followed to its owner)
    to: Address | None  # the address it was made to, when it was made to one
    subject: str | None
    source: str | None
    data: Mapping[str, Any]
    at: datetime


class NetworkError(Exception):
    """Why a tie can't be made: no_end (neither to_actor nor to), kind, self."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def define_tables(metadata: MetaData, *, prefix: str = "meydan_", name: str = "network_ties"
                  ) -> Table:  # fmt: skip
    """The ties, on the app's metadata; they refer to meydan's actors (which carry `prefix`)."""
    actors = f"{prefix}actors.id"
    ties = Table(
        name,
        metadata,
        Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7),
        Column("from_actor", UUID(as_uuid=True), ForeignKey(actors), nullable=False),
        Column("kind", Text, nullable=False),
        Column("to_actor", UUID(as_uuid=True), ForeignKey(actors)),
        Column("to_scheme", Text),
        Column("to_scope", Text),
        Column("to_value", Text),
        Column("subject", Text),
        Column("source", Text),
        Column("data", JSONB, nullable=False, server_default="{}"),
        Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        CheckConstraint("length(kind) BETWEEN 1 AND 60", name="kind"),
        CheckConstraint(
            "to_actor IS NOT NULL OR (to_scheme IS NOT NULL AND to_value IS NOT NULL)", name="end"
        ),  # fmt: skip
    )
    Index(f"ix_{name}_from", ties.c.from_actor, ties.c.kind)
    Index(f"ix_{name}_to", ties.c.to_actor, postgresql_where=ties.c.to_actor.is_not(None))
    Index(f"ix_{name}_to_address", ties.c.to_scheme, ties.c.to_value,
          postgresql_where=ties.c.to_value.is_not(None))  # fmt: skip
    Index(f"ix_{name}_subject", ties.c.kind, ties.c.subject)
    data.mark(ties, data.personal())  # who invited whom: about people
    return ties


class Network:
    """The app's network of people. Built once (composition root)."""

    def __init__(self, tables: RuntimeTables, ties: Table):
        self.t, self.ties_table = tables, ties

    # --- writing ------------------------------------------------------------------------------

    def tie(
        self,
        conn: Connection,
        from_actor: uuid.UUID,
        kind: str,
        *,
        to_actor: uuid.UUID | None = None,
        to: Address | None = None,
        subject: str | None = None,
        source: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> Tie:
        """Record one tie (append-only). `to`: an address, when the other person may not be known
        yet; if it already belongs to someone, the tie ends at them as well."""
        if not kind or len(kind) > 60:
            raise NetworkError("kind")
        if to_actor is None and to is None:
            raise NetworkError("no_end")
        if to_actor is None and to is not None:
            to_actor = self._owner(conn, to)
        if to_actor == from_actor:
            raise NetworkError("self")
        x = self.ties_table
        row = conn.execute(
            insert(x).values(
                id=uuid7(), from_actor=from_actor, kind=kind, to_actor=to_actor,
                to_scheme=to.scheme if to else None, to_scope=to.scope if to else None,
                to_value=to.value if to else None, subject=subject, source=source,
                data=dict(data or {}),
            ).returning(*x.c)
        ).one()  # fmt: skip
        emit(conn, self.t, "network.tied", subject_id=row.id,
             data={"kind": kind, "subject": subject, "from": str(from_actor),
                   "to": str(to_actor) if to_actor else None})  # fmt: skip
        return self._tie(conn, row)

    # --- reading ------------------------------------------------------------------------------

    def ties(
        self,
        conn: Connection,
        *,
        kind: str | Iterable[str] | None = None,
        from_actor: uuid.UUID | None = None,
        to_actor: uuid.UUID | None = None,
        to: Address | None = None,
        subject: str | None = None,
        since: datetime | None = None,
        limit: int | None = None,
    ) -> list[Tie]:
        """Ties matching all that is given, oldest first. `to_actor` also finds ties made to an
        address they own now; `to` also finds ties made to its owner."""
        x = self.ties_table
        q = select(x)
        if kind is not None:
            q = q.where(x.c.kind == kind if isinstance(kind, str) else x.c.kind.in_(list(kind)))
        if from_actor is not None:
            q = q.where(x.c.from_actor == from_actor)
        if to_actor is not None:
            q = q.where(or_(x.c.to_actor == to_actor, self._owned_by(to_actor)))
        if to is not None:
            at = x.c.to_value == to.value
            same = and_(x.c.to_scheme == to.scheme, x.c.to_scope == to.scope, at)
            who = self._owner(conn, to)
            q = q.where(or_(same, x.c.to_actor == who) if who else same)
        if subject is not None:
            q = q.where(x.c.subject == subject)
        if since is not None:
            q = q.where(x.c.created_at >= since)
        q = q.order_by(x.c.created_at, x.c.id)
        if limit is not None:
            q = q.limit(limit)
        return [self._tie(conn, r) for r in conn.execute(q).all()]

    def tied(self, conn: Connection, **match: Any) -> bool:
        """Whether any tie matches (the arguments of `ties`)."""
        return bool(self.ties(conn, limit=1, **match))

    def neighbors(self, conn: Connection, actor_id: uuid.UUID,
                  kind: str | Iterable[str] | None = None) -> set[uuid.UUID]:  # fmt: skip
        """The people tied to someone, in either direction (ties to an unknown address left out)."""
        out = {t.to_actor for t in self.ties(conn, kind=kind, from_actor=actor_id)}
        out |= {t.from_actor for t in self.ties(conn, kind=kind, to_actor=actor_id)}
        out.discard(None)
        out.discard(actor_id)
        return out  # type: ignore[return-value]

    # --- inside -------------------------------------------------------------------------------

    def _owner(self, conn: Connection, address: Address) -> uuid.UUID | None:
        identity = find(conn, self.t, address)
        return owner(conn, self.t, identity) if identity else None

    def _owned_by(self, actor_id: uuid.UUID):
        """A tie made to an address this actor owns now (an active, open claim)."""
        x, i, c = self.ties_table, self.t.identities, self.t.claims
        return and_(
            x.c.to_actor.is_(None),
            exists(
                select(1).select_from(i.join(c, c.c.identity_id == i.c.id)).where(
                    i.c.scheme == x.c.to_scheme, i.c.scope == x.c.to_scope,
                    i.c.value == x.c.to_value, c.c.actor_id == actor_id,
                    c.c.state == "active", c.c.valid_to.is_(None),
                )
            ),
        )  # fmt: skip

    def _tie(self, conn: Connection, r) -> Tie:
        to = Address(r.to_scheme, r.to_value, r.to_scope or "") if r.to_value else None
        to_actor = r.to_actor or (self._owner(conn, to) if to else None)
        return Tie(r.id, r.from_actor, r.kind, to_actor, to, r.subject, r.source, r.data or {},
                   r.created_at)  # fmt: skip


__all__ = ["Network", "NetworkError", "Tie", "define_tables"]

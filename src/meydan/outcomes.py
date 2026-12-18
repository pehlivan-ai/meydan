"""Outcomes: what something came to, for someone (docs/outcomes.md). Experimental.

An outcome holds for someone, and the same thing can be a different outcome for each one it
touches. The business's are **conversions** (a trial booked, a fee paid): the only outcomes
marketing may use. A person's are just as much outcomes (a child's
first lesson, a parent who found the right place), and so are those of anyone else the app
names. One fact can be several outcomes, one for each owner: the app says which facts make which
outcomes, meydan keeps each once and tells whoever cares.

- what: `Outcome(name, owner)`, `Conversion(name, owner, value=, currency=)`; `name` is the app's
  word, its name first ("app.enrolled") so names of different apps never clash;
- whose: `Owner.actor(actor_id)` (meydan's actors: a person, an agent, an org) or the app's own
  kind of owner (`Owner("app.student", "42")`). A conversion is never a person's;
- from what: `@outcomes.on("app.enrolled")` turns a fact of the bus into outcomes, or
  `outcomes.record(conn, ..., source=)` writes them where something happened;
- once: one outcome per (source, name, owner). A fact delivered again makes nothing new;
- then: each new outcome is the fact `outcome.reached` (subject: the outcome's id; data: its name
  and whether it is a conversion), for journeys, marketing or the app's own subscribers.

The rules of a fact run together and their outcomes are written in one transaction, with the
facts they announce: a fact's outcomes exist all together or not at all. The shape of deriving
records from facts (a policy per fact, written atomically with what makes it idempotent) is the
process application of event-sourcing libraries (eventsourcing's `ProcessApplication`), on
meydan's at-least-once bus: here the key that keeps it once is the outcome's own.
"""

import asyncio
import inspect
import logging
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Connection,
    DateTime,
    Engine,
    Index,
    MetaData,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID, insert

from meydan import data
from meydan.bus import DomainEvent, PermanentError, Subscriber, emit
from meydan.ids import uuid7

if TYPE_CHECKING:  # only a type here: importing it would run meydan.runtime
    from meydan.runtime.tables import RuntimeTables

log = logging.getLogger(__name__)

REACHED = "outcome.reached"  # the fact each new outcome is announced as
ACTOR = "actor"  # the owner kind of meydan's own actors


class OutcomeError(ValueError):
    """An outcome that can't be kept as it was given (a person's conversion, a value without
    its currency). A rule that makes one is a mistake in the app: its fact goes dead with this
    as the reason, it is not retried."""


@dataclass(frozen=True)
class Owner:
    """Whose an outcome is: one of meydan's actors, or anyone the app names in its own way."""

    kind: str  # "actor", or the app's own kind, its name first: "app.student"
    id: str

    def __post_init__(self):
        if self.kind != ACTOR and "." not in self.kind:
            raise OutcomeError(
                f"owner kind {self.kind!r}: use Owner.actor(...) or the app's own kind, its "
                'name first ("app.student")'
            )
        if not self.id:
            raise OutcomeError("an owner needs an id")
        if self.kind == ACTOR:
            try:
                uuid.UUID(self.id)
            except ValueError:
                raise OutcomeError(f"an actor's id is a UUID: {self.id!r}") from None

    @classmethod
    def actor(cls, actor_id: uuid.UUID | str) -> "Owner":
        """One of meydan's actors (a person, an agent, an org)."""
        return cls(ACTOR, str(actor_id))


@dataclass(frozen=True)
class Outcome:
    """Something its owner reached. `about`: whom it concerns, when that is someone else (the
    business's conversion is about the person who booked); `at`: when (default: the time of the
    fact it comes from, or now); `value` with its `currency`: what it was worth to its owner, if
    the app counts it."""

    name: str  # the app's word, its name first: "app.started_lessons"
    owner: Owner
    about: Owner | None = None
    at: datetime | None = None
    value: Decimal | None = None
    currency: str | None = None  # ISO 4217: "TRY", "EUR"
    data: dict[str, Any] = field(default_factory=dict, compare=False)  # small, the app's own

    conversion: ClassVar[bool] = False

    def __post_init__(self):
        if not 1 <= len(self.name) <= 100:
            raise OutcomeError(f"an outcome's name is 1 to 100 characters: {self.name!r}")
        if (self.value is None) != (self.currency is None):
            raise OutcomeError(f"{self.name}: a value goes with its currency, and only with one")
        if self.currency is not None and not (len(self.currency) == 3 and self.currency.isupper()):
            raise OutcomeError(f"{self.name}: currency is ISO 4217, three capitals: "
                               f"{self.currency!r}")  # fmt: skip
        if self.at is not None and self.at.tzinfo is None:
            raise OutcomeError(f"{self.name}: `at` must be timezone-aware")


@dataclass(frozen=True)
class Conversion(Outcome):
    """An outcome the business counts as its own: the only kind marketing may use. Its owner is
    the business (an org actor, or the app's own kind for it), never a person: a person's
    outcome can't go to an ad network by mistake, because it is never a conversion."""

    conversion: ClassVar[bool] = True


@dataclass(frozen=True)
class Recorded:
    """An outcome as it was kept."""

    id: uuid.UUID
    name: str
    owner: Owner
    about: Owner | None
    conversion: bool
    at: datetime
    value: Decimal | None
    currency: str | None
    source: str  # the fact it came from ("fact:<id>") or the app's key
    data: dict[str, Any]


@dataclass(frozen=True)
class OutcomeTables:
    outcomes: Table


def define_tables(metadata: MetaData, *, name: str = "outcomes") -> OutcomeTables:
    """The outcomes, on the app's metadata; the app's migrations create it (as with
    `meydan.party`). About people, so it never leaves the system (`meydan.data`: personal)."""
    outcomes = Table(
        name,
        metadata,
        Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7),
        Column("name", Text, nullable=False),
        Column("owner_kind", Text, nullable=False),
        Column("owner_id", Text, nullable=False),
        Column("about_kind", Text),  # whom it concerns, if not its owner
        Column("about_id", Text),
        Column("conversion", Boolean, nullable=False),
        Column("at", DateTime(timezone=True), nullable=False),
        Column("value", Numeric(12, 2)),
        Column("currency", Text),
        Column("source", Text, nullable=False),  # "fact:<uuid>" or the app's key
        Column("data", JSONB, nullable=False, server_default="{}"),
        Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        UniqueConstraint("source", "name", "owner_kind", "owner_id", name=f"uq_{name}_once"),
        CheckConstraint("length(name) BETWEEN 1 AND 100", name="name"),
        CheckConstraint("(value IS NULL) = (currency IS NULL)", name="value_currency"),
        CheckConstraint("(about_kind IS NULL) = (about_id IS NULL)", name="about"),
        CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency"),
    )
    Index(f"ix_{name}_owner", outcomes.c.owner_kind, outcomes.c.owner_id, outcomes.c.at)
    Index(f"ix_{name}_name", outcomes.c.name, outcomes.c.at)
    Index(f"ix_{name}_about", outcomes.c.about_kind, outcomes.c.about_id,
          postgresql_where=outcomes.c.about_id.is_not(None))  # fmt: skip
    data.classify((outcomes,), data.personal())  # what people reached
    return OutcomeTables(outcomes)


# (fact) or (fact, conn) -> the outcomes it makes: one, several (a list, yielded) or none
Rule = Callable[..., "Outcome | Iterable[Outcome] | None"]


@dataclass(frozen=True)
class _Rule:
    fn: Rule
    takes_conn: bool


class Outcomes:
    """The app's outcomes: the rules that make them from facts, and the outcomes kept.

    Register every rule before `subscribers()` (the runtime takes its subscribers when it is
    built): `Runtime(..., subscribers=outcomes.subscribers())`."""

    def __init__(
        self,
        engine: Engine,
        runtime: "RuntimeTables",
        tables: OutcomeTables,
        *,
        name: str = "outcomes",
        max_attempts: int = 8,
    ):
        self.engine, self.runtime, self.t = engine, runtime, tables.outcomes
        self.name, self.max_attempts = name, max_attempts
        self._rules: dict[str, list[_Rule]] = {}
        self._subscribed = False

    # ── from facts ────────────────────────────────────────────────────────────────────────────

    def on(self, *kinds: str) -> Callable[[Rule], Rule]:
        """`@outcomes.on("app.enrolled")`: this rule turns each such fact of the bus into
        outcomes. It gets the fact (`meydan.bus.DomainEvent`), and the transaction too if it
        takes a second argument (to look something up); it returns or yields the outcomes,
        none if the fact makes none. Several rules may take the same fact."""
        if not kinds:
            raise ValueError("on(): name the facts this rule turns into outcomes")
        if self._subscribed:
            raise RuntimeError(
                "a rule registered after subscribers(): the runtime would never give it a fact"
            )

        def register(fn: Rule) -> Rule:
            params = inspect.signature(fn).parameters
            rule = _Rule(fn, takes_conn=len(params) >= 2)
            for kind in kinds:
                self._rules.setdefault(kind, []).append(rule)
            return fn

        return register

    def subscribers(self) -> list[Subscriber]:
        """One subscriber for every fact a rule takes: a fact's outcomes are made together."""
        self._subscribed = True
        if not self._rules:
            return []
        kinds = tuple(sorted(self._rules))
        return [Subscriber(self.name, kinds, self._handle, max_attempts=self.max_attempts)]

    async def _handle(self, fact: DomainEvent) -> None:
        await asyncio.to_thread(self._derive, fact)

    def _derive(self, fact: DomainEvent) -> None:
        """A rule's mistake (an outcome that can't be kept, something that isn't one) is dead at
        once with the reason; anything else (the database, a lookup) is tried again."""
        try:
            with self.engine.begin() as conn:
                made: list[Outcome] = []
                for rule in self._rules.get(fact.kind, []):
                    out = rule.fn(fact, conn) if rule.takes_conn else rule.fn(fact)
                    for o in [out] if isinstance(out, Outcome) else out or ():
                        if not isinstance(o, Outcome):
                            raise OutcomeError(
                                f"{rule.fn.__qualname__} made {type(o).__name__}, not an Outcome"
                            )
                        made.append(o)
                self._write(conn, made, source=f"fact:{fact.id}", default_at=fact.at)
        except OutcomeError as e:
            raise PermanentError(str(e)) from e

    # ── where it happened ────────────────────────────────────────────────────────────────────

    def record(self, conn: Connection, *outcomes: Outcome, source: str) -> list[Recorded]:
        """Keep these outcomes in the caller's transaction, where they happened (a tool that
        books, a payment that came in). `source` is the app's key for what made them
        ("trial:<id>"): the same source, name and owner is kept once. Returns the new ones."""
        if not source or source.startswith("fact:"):
            raise OutcomeError("record(): give the app's own key for what made these outcomes")
        return self._write(conn, list(outcomes), source=source, default_at=None)

    def _write(
        self,
        conn: Connection,
        outcomes: Sequence[Outcome],
        *,
        source: str,
        default_at: datetime | None,
    ) -> list[Recorded]:
        if not outcomes:
            return []
        self._check_conversions(conn, outcomes)
        t = self.t
        rows = [
            {
                "id": uuid7(),
                "name": o.name,
                "owner_kind": o.owner.kind,
                "owner_id": o.owner.id,
                "about_kind": o.about.kind if o.about else None,
                "about_id": o.about.id if o.about else None,
                "conversion": o.conversion,
                "at": o.at or default_at or func.clock_timestamp(),
                "value": o.value,
                "currency": o.currency,
                "source": source,
                "data": o.data,
            }
            for o in outcomes
        ]
        new = conn.execute(
            insert(t)
            .values(rows)
            .on_conflict_do_nothing(constraint=f"uq_{t.name}_once")
            .returning(*t.c)
        ).all()
        for row in new:  # announced in the same transaction: no outcome goes unannounced
            emit(conn, self.runtime, REACHED, key=str(row.id), subject_id=row.id,
                 data={"name": row.name, "conversion": row.conversion})  # fmt: skip
        return [_recorded(r) for r in new]

    def _check_conversions(self, conn: Connection, outcomes: Sequence[Outcome]) -> None:
        """A conversion is the business's: never a person's (checked for meydan's actors; an
        app's own kind of owner is the app's to keep right)."""
        ids = {o.owner.id for o in outcomes if o.conversion and o.owner.kind == ACTOR}
        if not ids:
            return
        a = self.runtime.actors
        kinds = dict(conn.execute(
            select(a.c.id, a.c.kind).where(a.c.id.in_([uuid.UUID(i) for i in ids]))
        ).all())  # fmt: skip
        for i in ids:
            kind = kinds.get(uuid.UUID(i))
            if kind is None:
                raise OutcomeError(f"a conversion's owner is no actor: {i}")
            if kind == "person":
                raise OutcomeError(
                    f"a conversion is the business's, never a person's (actor {i}): make it an "
                    "Outcome of theirs, and the business's conversion separately"
                )

    # ── reading ──────────────────────────────────────────────────────────────────────────────

    def of(
        self, conn: Connection, owner: Owner, *, names: Iterable[str] | None = None
    ) -> list[Recorded]:
        """What this owner reached, oldest first (only these names, if given)."""
        t = self.t
        q = select(t).where(t.c.owner_kind == owner.kind, t.c.owner_id == owner.id)
        if names is not None:
            q = q.where(t.c.name.in_(list(names)))
        return [_recorded(r) for r in conn.execute(q.order_by(t.c.at, t.c.id)).all()]

    def get(self, conn: Connection, outcome_id: uuid.UUID) -> Recorded | None:
        """One outcome, by the id `outcome.reached` carries."""
        row = conn.execute(select(self.t).where(self.t.c.id == outcome_id)).one_or_none()
        return _recorded(row) if row else None

    def from_source(self, conn: Connection, source: str) -> list[Recorded]:
        """Every outcome one fact or one key of the app made, for every owner."""
        t = self.t
        rows = conn.execute(select(t).where(t.c.source == source).order_by(t.c.id)).all()
        return [_recorded(r) for r in rows]


def _recorded(row: Any) -> Recorded:
    return Recorded(
        id=row.id,
        name=row.name,
        owner=Owner(row.owner_kind, row.owner_id),
        about=Owner(row.about_kind, row.about_id) if row.about_kind else None,
        conversion=row.conversion,
        at=row.at,
        value=row.value,
        currency=row.currency,
        source=row.source,
        data=row.data,
    )

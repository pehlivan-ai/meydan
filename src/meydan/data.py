"""Data classes: what each table holds, and what of it may leave the system (docs/simulation.md).

Every table is one of four classes:

- **personal**: about people (who they are, what they wrote, what they did). Never crosses; at
  most its counts do, when the app says so.
- **catalog**: what the app tells anyone who asks (its events, places, rules, its own words). May
  cross to an audience (`sim`), but only when the app marks it.
- **operational**: how the system runs (deliveries, usage, our own endpoints). Stays.
- **secret**: keys, tokens, codes. Never crosses, never counted.

A class lives on the table it describes, in `Table.info` (SQLAlchemy's own place for it), so it is
written once, next to the columns, and moves with the table whatever the app names it:

    from meydan import data

    facts = Table("facts", md, ..., info=data.catalog(sim=True))
    events = Table("events", md, ..., info=data.catalog(sim=True, where="visibility = 'public'"))
    registrations = Table("registrations", md, ..., info=data.personal(sim=data.counts("event_id")))
    # ORM: __table_args__ = {"info": data.catalog(sim=True)}

A column inside a shared table can be held back: `Column(..., info=data.personal())` (or any class
but catalog: a key into a table that stays) is left out (written as NULL) when the table crosses.

Nothing crosses by default. `plan(metadata, "sim")` says what would cross to an audience and
refuses (`DataError`) a plan that could carry a person out: a shared row that points at a table
that does not cross, through a column that is not held back. `unclassified(metadata)` lists the
tables nobody classed; `assert_classified` fails on them, so a new table cannot slip through.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Column, MetaData, Table

KEY = "meydan.data"
CLASSES = ("personal", "catalog", "operational", "secret")
AUDIENCES = ("sim",)


class DataError(Exception):
    """A classification that would let data leave the system, or no classification at all."""


@dataclass(frozen=True)
class Counts:
    """What of a personal table may cross: the number of rows per `by` columns, nothing else."""

    by: tuple[str, ...]


@dataclass(frozen=True)
class Mark:
    kind: str
    share: frozenset[str] = frozenset()  # audiences the rows cross to (catalog only)
    where: str | None = None  # SQL filter on the rows that cross
    counts: Counts | None = None  # personal only: counts cross instead of rows

    def __post_init__(self) -> None:
        if self.kind not in CLASSES:
            raise DataError(f"unknown data class {self.kind!r}")
        unknown = self.share - set(AUDIENCES)
        if unknown:
            raise DataError(f"unknown audience {sorted(unknown)}")
        if self.share and self.kind != "catalog":
            raise DataError(f"only catalog rows may cross, not {self.kind}")
        if self.counts and self.kind != "personal":
            raise DataError("counts are for personal tables")


def _audiences(sim: bool) -> frozenset[str]:
    return frozenset({"sim"}) if sim else frozenset()


def catalog(*, sim: bool = False, where: str | None = None) -> dict[str, Mark]:
    """What the app tells anyone who asks; `sim=True`: its rows cross into simulations."""
    return {KEY: Mark("catalog", _audiences(sim), where)}


def personal(*, sim: Counts | None = None) -> dict[str, Mark]:
    """About people. `sim=counts(...)`: a simulation gets the number of rows, never a row."""
    return {KEY: Mark("personal", counts=sim)}


def operational() -> dict[str, Mark]:
    return {KEY: Mark("operational")}


def secret() -> dict[str, Mark]:
    return {KEY: Mark("secret")}


def counts(*by: str) -> Counts:
    return Counts(tuple(by))


def mark(item: Table | Column, info: dict[str, Mark]) -> None:
    """Class a table or column after it was made (for tables defined elsewhere)."""
    item.info.update(info)


def mark_of(item: Table | Column) -> Mark | None:
    value: Any = item.info.get(KEY)
    return value if isinstance(value, Mark) else None


def unclassified(metadata: MetaData) -> list[str]:
    return sorted(name for name, t in metadata.tables.items() if mark_of(t) is None)


def assert_classified(metadata: MetaData) -> None:
    missing = unclassified(metadata)
    if missing:
        raise DataError(
            "tables without a data class (meydan.data: personal, catalog, operational, "
            f"secret): {', '.join(missing)}"
        )


@dataclass(frozen=True)
class Copy:
    """A table whose rows cross: which columns, which rows."""

    table: str
    columns: tuple[str, ...]
    held_back: tuple[str, ...]  # written as NULL
    where: str | None


@dataclass(frozen=True)
class Plan:
    audience: str
    copies: tuple[Copy, ...] = ()
    counts: tuple[tuple[str, Counts], ...] = ()
    stays: tuple[str, ...] = field(default=())

    def describe(self) -> str:
        lines = [f"to {self.audience}:"]
        for c in self.copies:
            held = f" (held back: {', '.join(c.held_back)})" if c.held_back else ""
            rows = f" where {c.where}" if c.where else ""
            lines.append(f"  rows   {c.table}{rows}{held}")
        lines += [f"  counts {t} by {', '.join(n.by)}" for t, n in self.counts]
        lines.append(f"  stays  {len(self.stays)} tables")
        return "\n".join(lines)


def _held_back(column: Column) -> bool:
    """A column marked anything but catalog stays behind when its table crosses."""
    m = mark_of(column)
    return m is not None and m.kind != "catalog"


def plan(metadata: MetaData, audience: str) -> Plan:
    """What would cross to `audience`. Refuses unclassified tables and any shared column that
    points at a table that does not cross (a person could come along), unless it is held back."""
    if audience not in AUDIENCES:
        raise DataError(f"unknown audience {audience!r}")
    assert_classified(metadata)
    shared = {
        n
        for n, t in metadata.tables.items()
        if audience in (m := mark_of(t)).share  # type: ignore[union-attr]
    }
    copies: list[Copy] = []
    problems: list[str] = []
    for name in sorted(shared):
        table = metadata.tables[name]
        held = {c.name for c in table.columns if _held_back(c)}
        for fk in table.foreign_keys:
            target = fk.column.table.name
            if target in shared or fk.parent.name in held:
                continue
            if not fk.parent.nullable:
                problems.append(f"{name}.{fk.parent.name} -> {target} (not shared, not nullable)")
            else:
                problems.append(
                    f"{name}.{fk.parent.name} -> {target} (not shared: hold the column back "
                    "with info=data.personal(), or share the table)"
                )
        for col in table.columns:
            if col.name in held and not col.nullable:
                problems.append(f"{name}.{col.name} is held back but not nullable")
        copies.append(
            Copy(
                name,
                tuple(c.name for c in table.columns if c.name not in held),
                tuple(sorted(held)),
                mark_of(table).where,  # type: ignore[union-attr]
            )
        )
    if problems:
        raise DataError("would carry data out to " + audience + ": " + "; ".join(problems))
    counted = tuple(
        (n, m.counts)
        for n, t in sorted(metadata.tables.items())
        if (m := mark_of(t)) and m.counts is not None
    )
    stays = tuple(sorted(set(metadata.tables) - shared - {n for n, _ in counted}))
    return Plan(audience, tuple(copies), counted, stays)


def classify(tables: Iterable[Table], info: dict[str, Mark]) -> None:
    """Give several tables the same class."""
    for t in tables:
        mark(t, info)


__all__ = [
    "AUDIENCES",
    "CLASSES",
    "Copy",
    "Counts",
    "DataError",
    "Mark",
    "Plan",
    "assert_classified",
    "catalog",
    "classify",
    "counts",
    "grants",
    "mark",
    "mark_of",
    "operational",
    "personal",
    "plan",
    "secret",
    "unclassified",
]


def grants(plan: Plan, metadata: MetaData, role: str) -> list[str]:
    """The SQL that lets `role` read exactly what `plan` lets cross, and nothing else: SELECT on
    the copied columns (held-back ones not granted), and on a counted table only its `by`
    columns. Run by a database owner; the database then holds the plan even if code does not."""
    if not role.replace("_", "").isalnum():
        raise DataError(f"a role name is [a-z0-9_]: {role!r}")

    def cols(names: Iterable[str]) -> str:
        return ", ".join(f'"{n}"' for n in names)

    out = [f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{role}"']
    for c in plan.copies:
        out.append(f'GRANT SELECT ({cols(c.columns)}) ON "{c.table}" TO "{role}"')
    for name, n in plan.counts:
        out.append(f'GRANT SELECT ({cols(n.by)}) ON "{name}" TO "{role}"')
    return out

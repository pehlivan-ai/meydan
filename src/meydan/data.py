"""Data classes: what each table holds, and what of it may leave the system (docs/simulation.md).

Every table is one of four classes:

- **personal**: about people (who they are, what they wrote, what they did). Never crosses; at
  most its counts do, when the app says so.
- **catalog**: what the app tells anyone who asks (its events, places, rules, its own words). May
  cross to an audience (`sim`), but only when the app marks it.
- **operational**: how the system runs (deliveries, usage, our own endpoints, how an event is
  paid). Stays; at most its counts cross, when the app says so (the app sets up a stand-in).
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
    counts: Counts | None = None  # personal or operational: counts cross instead of rows

    def __post_init__(self) -> None:
        if self.kind not in CLASSES:
            raise DataError(f"unknown data class {self.kind!r}")
        unknown = self.share - set(AUDIENCES)
        if unknown:
            raise DataError(f"unknown audience {sorted(unknown)}")
        if self.share and self.kind != "catalog":
            raise DataError(f"only catalog rows may cross, not {self.kind}")
        if self.counts and self.kind not in ("personal", "operational"):
            raise DataError("counts are for personal and operational tables")


def _audiences(sim: bool) -> frozenset[str]:
    return frozenset({"sim"}) if sim else frozenset()


def catalog(*, sim: bool = False, where: str | None = None) -> dict[str, Mark]:
    """What the app tells anyone who asks; `sim=True`: its rows cross into simulations."""
    return {KEY: Mark("catalog", _audiences(sim), where)}


def personal(*, sim: Counts | None = None) -> dict[str, Mark]:
    """About people. `sim=counts(...)`: a simulation gets the number of rows, never a row."""
    return {KEY: Mark("personal", counts=sim)}


def operational(*, sim: Counts | None = None) -> dict[str, Mark]:
    """How the system runs. `sim=counts(...)`: a simulation gets the number of rows per `by`
    columns (e.g. which events are paid, by provider: the app sets up a stand-in), never a row."""
    return {KEY: Mark("operational", counts=sim)}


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


_SYSTEM = "('pg_catalog', 'information_schema', 'pg_toast')"
_RELATIONS = "c.relkind IN ('r', 'v', 'm', 'p', 'f')"  # tables, views, partitions, foreign tables

_ATTRS = """
SELECT rolsuper, rolbypassrls, rolcreaterole, rolreplication FROM pg_roles WHERE rolname = :r
"""
_MEMBER_OF = """
SELECT g.rolname FROM pg_auth_members m
JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
WHERE u.rolname = :r
"""
_OWNS = f"""
SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = :r) AND n.nspname NOT IN {_SYSTEM}
"""
_READS = f"""
SELECT n.nspname, c.relname, a.attname FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE {_RELATIONS} AND n.nspname NOT IN {_SYSTEM}
  AND has_column_privilege(:r, c.oid, a.attnum, 'SELECT')
"""
_WRITES = f"""
SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE {_RELATIONS} AND n.nspname NOT IN {_SYSTEM}
  AND has_table_privilege(:r, c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
"""
_DEFINERS = f"""
SELECT n.nspname, p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.prosecdef AND n.nspname NOT IN {_SYSTEM} AND has_function_privilege(:r, p.oid, 'EXECUTE')
"""


def audit(conn: Any, plan: Plan, role: str, schema: str = "public") -> list[str]:
    """What `role` can actually do on the database `conn` is connected to, asked of Postgres
    itself, against what `plan` allows. Empty: the role reads exactly the plan and nothing else.

    Postgres refuses by default; a role reads more only through one of these, so each is asked:
    being a superuser (or bypassing row security, or making roles), owning a relation, being a
    member of another role (pg_read_all_data among them), a privilege on a table or column
    (granted to it or to PUBLIC: has_column_privilege counts both), or a SECURITY DEFINER
    function it may run. Run it after `grants` and before every run that reads through the role."""
    from sqlalchemy import text as sql

    r = {"r": role}
    attrs = conn.execute(sql(_ATTRS), r).first()
    if attrs is None:
        return [f"no role {role!r}"]
    names = ("superuser", "bypassrls", "createrole", "replication")
    problems = [f"{role} is {name}" for name, on in zip(names, attrs, strict=True) if on]
    problems += [f"{role} is a member of {g}" for (g,) in conn.execute(sql(_MEMBER_OF), r)]
    problems += [f"{role} owns {n}.{t}" for n, t in conn.execute(sql(_OWNS), r)]

    allowed = {(schema, c.table, col) for c in plan.copies for col in c.columns}
    allowed |= {(schema, t, col) for t, n in plan.counts for col in n.by}
    readable = {tuple(row) for row in conn.execute(sql(_READS), r)}
    problems += [
        f"{role} can read {'.'.join(x)} (not in the plan)" for x in sorted(readable - allowed)
    ]
    problems += [
        f"{role} cannot read {'.'.join(x)} (in the plan: run grants)"
        for x in sorted(allowed - readable)
    ]
    problems += [f"{role} can write {n}.{t}" for n, t in conn.execute(sql(_WRITES), r)]
    problems += [
        f"{role} may run {n}.{f}, a SECURITY DEFINER function"
        for n, f in conn.execute(sql(_DEFINERS), r)
    ]
    return problems


def assert_audited(conn: Any, plan: Plan, role: str, schema: str = "public") -> None:
    """Fails loudly when `role` can do more (or less) than `plan` allows (see `audit`)."""
    problems = audit(conn, plan, role, schema)
    if problems:
        raise DataError(f"the {role} role does not match the plan: " + "; ".join(problems))


_PASSWORD = r"[A-Za-z0-9_-]{24,}"


def _role_name(role: str) -> str:
    if not role.replace("_", "").isalnum() or not role.islower():
        raise DataError(f"a role name is [a-z0-9_]: {role!r}")
    return role


def sync_role(
    conn: Any, plan: Plan, metadata: MetaData, role: str, *, createdb: bool = False
) -> None:
    """Make `role` read exactly `plan`, then audit it: the one step an app runs as the database's
    owner on every deploy (after its migrations), so a class changed in code is held by Postgres
    on the next deploy, with nothing to remember. The role is made without a sign-in (NOLOGIN):
    it exists and is audited, but nobody can connect as it until `open_role`. Never a superuser,
    never making roles; `createdb` only where sandboxes are made on the same server. Raises
    `DataError` when the audit finds more (or less) than the plan, which should stop the deploy."""
    from sqlalchemy import text as sql

    r = _role_name(role)
    if conn.execute(sql("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": r}).first() is None:
        conn.execute(sql(f'CREATE ROLE "{r}" NOLOGIN'))
    db = "CREATEDB" if createdb else "NOCREATEDB"
    conn.execute(sql(f'ALTER ROLE "{r}" NOSUPERUSER NOCREATEROLE NOBYPASSRLS NOREPLICATION {db}'))
    for statement in grants(plan, metadata, r):
        conn.execute(sql(statement))
    assert_audited(conn, plan, r)


def open_role(conn: Any, plan: Plan, role: str, password: str, minutes: int = 60) -> Any:
    """Let `role` sign in with `password` for `minutes` (Postgres's VALID UNTIL: after that the
    password no longer works, whether or not anyone closes it). Audited first: only a role that
    reads exactly `plan` is opened. The password is made by whoever connects (random, 24+ of
    [A-Za-z0-9_-]) and kept nowhere: a run opens, reads, closes. Returns when it expires."""
    import re
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text as sql

    r = _role_name(role)
    if not re.fullmatch(_PASSWORD, password):
        raise DataError("a role's password is 24+ random characters from [A-Za-z0-9_-]")
    if not 1 <= minutes <= 24 * 60:
        raise DataError("a role opens for 1 minute to 24 hours")
    assert_audited(conn, plan, r)
    until = datetime.now(UTC) + timedelta(minutes=minutes)
    # DDL takes no bind parameters; the password and time are checked/made above
    conn.execute(
        sql(f"ALTER ROLE \"{r}\" LOGIN PASSWORD '{password}' VALID UNTIL '{until.isoformat()}'")
    )
    return until


def close_role(conn: Any, role: str) -> None:
    """No more signing in as `role` (its password gone). Sessions already open run to their end."""
    from sqlalchemy import text as sql

    conn.execute(sql(f'ALTER ROLE "{_role_name(role)}" NOLOGIN PASSWORD NULL'))


__all__ = [
    "AUDIENCES",
    "CLASSES",
    "Copy",
    "Counts",
    "DataError",
    "Mark",
    "Plan",
    "assert_audited",
    "assert_classified",
    "audit",
    "catalog",
    "classify",
    "close_role",
    "counts",
    "grants",
    "mark",
    "mark_of",
    "open_role",
    "operational",
    "personal",
    "plan",
    "secret",
    "sync_role",
    "unclassified",
]


def grants(plan: Plan, metadata: MetaData, role: str) -> list[str]:
    """The SQL that lets `role` read exactly what `plan` lets cross, and nothing else: SELECT on
    the copied columns (held-back ones not granted), and on a counted table only its `by`
    columns. Run by a database owner; the database then holds the plan even if code does not."""
    role = _role_name(role)

    def cols(names: Iterable[str]) -> str:
        return ", ".join(f'"{n}"' for n in names)

    out = [f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{role}"']
    for c in plan.copies:
        out.append(f'GRANT SELECT ({cols(c.columns)}) ON "{c.table}" TO "{role}"')
    for name, n in plan.counts:
        out.append(f'GRANT SELECT ({cols(n.by)}) ON "{name}" TO "{role}"')
    return out

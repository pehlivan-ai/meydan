"""Simulation: a throwaway world for one run (docs/simulation.md, `sandbox`). Proposed; the first
parts: the database and what may cross into it.

A sandbox is a database of its own on the same Postgres server, made for one run and dropped after
it. The app builds its schema there (its migrations, or `metadata.create_all`), then `fill` copies
what its data classes let cross (meydan.data): marked catalog rows, and for personal tables only
their counts, which the app turns into synthetic people. Nothing else reaches it.

    with Sandbox(admin_url) as box:                      # CREATE DATABASE sim_<random>
        build(box.url)                                   # the app's migrations
        counts = fill(plan(metadata, "sim"), source, box.engine)
        make_people(box.engine, counts)                  # the app's generator
        ...                                              # personas talk to the agent here
                                                         # DROP DATABASE on the way out

The source is read only: `fill` runs SELECTs in a read-only transaction.
"""

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, MetaData, Table, create_engine, func, select, text
from sqlalchemy.engine import make_url

from meydan.data import Plan

NAME = re.compile(r"^sim_[a-z0-9_]{1,40}$")


class SandboxError(Exception):
    pass


class Sandbox:
    """A database made for one run on the server `admin_url` points at, dropped on exit.

    `admin_url` is any database on that server whose user may CREATE DATABASE; it is only used
    to create and drop the sandbox."""

    def __init__(self, admin_url: str, name: str | None = None):
        self.name = name or f"sim_{secrets.token_hex(4)}"
        if not NAME.match(self.name):
            raise SandboxError(f"a sandbox's name is sim_ and [a-z0-9_]: {self.name!r}")
        self._admin = make_url(admin_url)
        self.url = self._admin.set(database=self.name).render_as_string(hide_password=False)
        self._engine: Engine | None = None

    def _ddl(self, sql: str) -> None:
        admin = create_engine(self._admin, isolation_level="AUTOCOMMIT")
        try:
            with admin.connect() as c:
                c.execute(text(sql))
        finally:
            admin.dispose()

    def create(self) -> "Sandbox":
        self._ddl(f'CREATE DATABASE "{self.name}"')
        return self

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            self._engine = create_engine(self.url)
        return self._engine

    def drop(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
        self._ddl(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)')

    def __enter__(self) -> "Sandbox":
        return self.create()

    def __exit__(self, *exc: object) -> None:
        self.drop()


@dataclass(frozen=True)
class Count:
    """One group of a personal table: the values of its `by` columns, and how many rows."""

    table: str
    key: dict[str, Any]
    n: int


def fill(plan: Plan, metadata: MetaData, source: Engine, target: Engine) -> list[Count]:
    """Copy what `plan` lets cross from `source` into `target` (whose schema already exists), in
    foreign-key order; held-back columns are left out (NULL). Returns the counts of the personal
    tables the plan names, for the app to make synthetic rows from. The source is only read."""
    copies = {c.table: c for c in plan.copies}
    ordered = [t for t in metadata.sorted_tables if t.name in copies]
    out: list[Count] = []
    with source.connect() as src, target.begin() as dst:
        src.execute(text("SET TRANSACTION READ ONLY"))
        for table in reversed(ordered):  # the sandbox's copy is exactly the source's (seeds go)
            dst.execute(table.delete())
        for table in ordered:
            c = copies[table.name]
            cols = [table.c[n] for n in c.columns]
            q = select(*cols)
            if c.where:
                q = q.where(text(c.where))
            rows = [dict(r._mapping) for r in src.execute(q)]
            if rows:
                dst.execute(table.insert(), rows)
        for name, counts in plan.counts:
            table: Table = metadata.tables[name]
            by = [table.c[n] for n in counts.by]
            q = select(*by, func.count().label("n")).group_by(*by)
            for r in src.execute(q):
                m = dict(r._mapping)
                n = m.pop("n")
                out.append(Count(name, m, n))
        src.rollback()
    return out


Builder = Callable[[str], None]


__all__ = ["Builder", "Count", "Sandbox", "SandboxError", "fill"]

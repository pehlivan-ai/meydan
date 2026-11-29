"""meydan.sim: a sandbox database for one run; only marked catalog rows cross, people as counts.

A real Postgres whose user may create databases. Test data is fake: this is a public repository.
"""

import pytest
from conftest import URL, unavailable
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
    text,
)

from meydan import data
from meydan.sim import Count, Sandbox, SandboxError, fill


def schema() -> MetaData:
    md = MetaData()
    Table("simt_people", md, Column("id", Integer, primary_key=True), Column("name", String),
          info=data.personal())  # fmt: skip
    Table(
        "simt_events", md,
        Column("id", Integer, primary_key=True),
        Column("name", String),
        Column("visibility", String),
        Column("updated_by", Integer, ForeignKey("simt_people.id"), info=data.personal()),
        info=data.catalog(sim=True, where="visibility = 'public'"),
    )  # fmt: skip
    Table(
        "simt_facts", md,
        Column("id", Integer, primary_key=True),
        Column("event_id", Integer, ForeignKey("simt_events.id")),
        Column("body", String),
        info=data.catalog(sim=True),
    )  # fmt: skip
    Table(
        "simt_entries", md,
        Column("id", Integer, primary_key=True),
        Column("event_id", Integer, ForeignKey("simt_events.id")),
        Column("person_id", Integer, ForeignKey("simt_people.id")),
        Column("status", String),
        info=data.personal(sim=data.counts("event_id", "status")),
    )  # fmt: skip
    return md


@pytest.fixture
def source():
    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception as e:
        unavailable(f"no Postgres test database: {e}")
    md = schema()
    md.drop_all(engine)
    md.create_all(engine)
    t = md.tables
    with engine.begin() as c:
        c.execute(t["simt_people"].insert(), [{"id": 1, "name": "Ada"}, {"id": 2, "name": "Ben"}])
        c.execute(t["simt_events"].insert(), [
            {"id": 10, "name": "Open Cup", "visibility": "public", "updated_by": 1},
            {"id": 11, "name": "Preview Cup", "visibility": "testers", "updated_by": 1},
        ])  # fmt: skip
        c.execute(t["simt_facts"].insert(), [
            {"id": 100, "event_id": 10, "body": "No level needed."},
        ])  # fmt: skip
        c.execute(t["simt_entries"].insert(), [
            {"id": 1, "event_id": 10, "person_id": 1, "status": "registered"},
            {"id": 2, "event_id": 10, "person_id": 2, "status": "registered"},
            {"id": 3, "event_id": 10, "person_id": 2, "status": "alternate"},
        ])  # fmt: skip
    yield engine, md
    md.drop_all(engine)
    engine.dispose()


def test_a_sandbox_gets_the_marked_catalog_and_counts_never_a_person(source):
    engine, md = source
    with Sandbox(URL) as box:
        md.create_all(box.engine)
        counts = fill(data.plan(md, "sim"), md, engine, box.engine)
        t = md.tables
        with box.engine.connect() as c:
            events = c.execute(select(t["simt_events"])).mappings().all()
            assert [(e["id"], e["name"], e["updated_by"]) for e in events] == [
                (10, "Open Cup", None)  # the preview event stays; who edited it is held back
            ]
            assert c.execute(select(t["simt_facts"].c.body)).scalars().all() == ["No level needed."]
            assert c.execute(select(t["simt_people"])).all() == []
            assert c.execute(select(t["simt_entries"])).all() == []
        assert sorted(counts, key=lambda x: x.key["status"]) == [
            Count("simt_entries", {"event_id": 10, "status": "alternate"}, 1),
            Count("simt_entries", {"event_id": 10, "status": "registered"}, 2),
        ]
        name = box.name
    with engine.connect() as c:  # dropped on the way out
        assert c.scalar(text("select 1 from pg_database where datname = :n"), {"n": name}) is None


def test_a_sandbox_name_cannot_be_anything():
    with pytest.raises(SandboxError):
        Sandbox(URL, name='padelon"; drop database x; --')
    with pytest.raises(SandboxError):
        Sandbox(URL, name="prod")

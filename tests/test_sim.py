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
from sqlalchemy.pool import NullPool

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
    with pytest.raises(SandboxError):
        Sandbox(URL, purpose="prod")
    assert Sandbox(URL).name.startswith("sim_")  # named for what it is for
    assert Sandbox(URL, purpose="dev").name.startswith("dev_")


def test_the_sim_role_reads_what_the_plan_allows_and_the_database_refuses_the_rest(source):
    """The plan held by Postgres itself (data.grants): a role that can fill a sandbox and cannot
    read a person, whatever the code does."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ProgrammingError

    engine, md = source
    plan = data.plan(md, "sim")
    with engine.begin() as c:
        c.execute(text("DROP ROLE IF EXISTS simt_reader"))
        c.execute(text("CREATE ROLE simt_reader LOGIN PASSWORD 'simt' CREATEDB"))
        for sql in data.grants(plan, md, "simt_reader"):
            c.execute(text(sql))
    as_role = make_url(URL).set(username="simt_reader", password="simt")
    reader = create_engine(as_role)
    try:
        with Sandbox(as_role.render_as_string(hide_password=False)) as box:
            md.create_all(box.engine)
            counts = fill(plan, md, reader, box.engine)
            assert sum(k.n for k in counts) == 3
        with reader.connect() as c, pytest.raises(ProgrammingError, match="permission denied"):
            c.execute(text("select name from simt_people"))
        with reader.connect() as c, pytest.raises(ProgrammingError, match="permission denied"):
            c.execute(text("select person_id from simt_entries"))
        with reader.connect() as c, pytest.raises(ProgrammingError, match="permission denied"):
            c.execute(text("select updated_by from simt_events"))  # held back: not granted
    finally:
        reader.dispose()
        with engine.begin() as c:
            c.execute(text("DROP OWNED BY simt_reader"))
            c.execute(text("DROP ROLE simt_reader"))


def test_the_audit_finds_every_other_way_a_role_could_read(source):
    """Postgres refuses by default; a role reads more only through a few doors, and the audit
    asks Postgres about each: a grant to PUBLIC, a role membership, a SECURITY DEFINER function,
    a write privilege. Clean after grants; each door opened is found, closed is gone."""
    engine, md = source
    plan = data.plan(md, "sim")
    role = "simt_auditee"
    doors = {
        "GRANT SELECT ON simt_people TO PUBLIC": "can read public.simt_people.name",
        f"GRANT pg_read_all_data TO {role}": "is a member of pg_read_all_data",
        f"GRANT INSERT ON simt_facts TO {role}": "can write public.simt_facts",
        "CREATE FUNCTION simt_leak() RETURNS text LANGUAGE sql SECURITY DEFINER "
        "AS 'select name from simt_people limit 1'": "may run public.simt_leak",
    }
    closers = {
        "GRANT SELECT ON simt_people TO PUBLIC": "REVOKE SELECT ON simt_people FROM PUBLIC",
        f"GRANT pg_read_all_data TO {role}": f"REVOKE pg_read_all_data FROM {role}",
        f"GRANT INSERT ON simt_facts TO {role}": f"REVOKE INSERT ON simt_facts FROM {role}",
        "CREATE FUNCTION simt_leak() RETURNS text LANGUAGE sql SECURITY DEFINER "
        "AS 'select name from simt_people limit 1'": "DROP FUNCTION simt_leak()",
    }
    with engine.begin() as c:
        c.execute(text(f"DROP ROLE IF EXISTS {role}"))
        c.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'simt' CREATEDB"))
        for sql in data.grants(plan, md, role):
            c.execute(text(sql))
    try:
        with engine.connect() as c:
            assert data.audit(c, plan, role) == []
        for opener, found in doors.items():
            with engine.begin() as c:
                c.execute(text(opener))
            with engine.connect() as c:
                problems = data.audit(c, plan, role)
                assert any(found in p for p in problems), (opener, problems)
                with pytest.raises(data.DataError, match="does not match the plan"):
                    data.assert_audited(c, plan, role)
            with engine.begin() as c:
                c.execute(text(closers[opener]))
            with engine.connect() as c:
                assert data.audit(c, plan, role) == [], opener
    finally:
        with engine.begin() as c:
            c.execute(text("DROP FUNCTION IF EXISTS simt_leak()"))
            c.execute(text("REVOKE SELECT ON simt_people FROM PUBLIC"))
            c.execute(text(f"DROP OWNED BY {role}"))
            c.execute(text(f"DROP ROLE {role}"))


def test_a_role_synced_on_deploy_signs_in_only_while_open(source):
    """sync_role (an app's deploy, as the owner): the role exists, reads exactly the plan, and
    cannot sign in. open_role: a password made by whoever connects, for a while; close_role ends
    it, and VALID UNTIL ends it anyway."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError, ProgrammingError

    engine, md = source
    plan = data.plan(md, "sim")
    role, password = "simt_synced", "simt-0123456789abcdefghijklm"
    as_role = make_url(URL).set(username=role, password=password)

    def connect():
        reader = create_engine(as_role, poolclass=NullPool)
        return reader.connect()

    with engine.begin() as c:
        c.execute(text(f"DROP ROLE IF EXISTS {role}"))
    try:
        for _ in range(2):  # a second deploy changes nothing
            with engine.begin() as c:
                data.sync_role(c, plan, md, role)
        with pytest.raises(OperationalError):  # made without a sign-in
            connect()
        with engine.begin() as c:
            with pytest.raises(data.DataError):
                data.open_role(c, plan, role, "short")
            data.open_role(c, plan, role, password, minutes=5)
        with connect() as c:
            assert c.scalar(text("select count(*) from simt_facts")) == 1
            with pytest.raises(ProgrammingError, match="permission denied"):
                c.execute(text("select name from simt_people"))
        with engine.begin() as c:
            data.close_role(c, role)
        with pytest.raises(OperationalError):
            connect()
        with engine.begin() as c:
            data.open_role(c, plan, role, password, minutes=5)
            c.execute(text(f"ALTER ROLE {role} VALID UNTIL '2000-01-01'"))  # time has passed
        with pytest.raises(OperationalError):
            connect()
        with engine.begin() as c:  # a door opened by hand: opening refuses
            c.execute(text(f"GRANT SELECT ON simt_people TO {role}"))
        with engine.begin() as c, pytest.raises(data.DataError, match="simt_people"):
            data.open_role(c, plan, role, password)
    finally:
        with engine.begin() as c:
            c.execute(text(f"DROP OWNED BY {role}"))
            c.execute(text(f"DROP ROLE {role}"))


def test_catch_up_brings_an_older_schema_to_this_meydan_in_a_sandbox_only(source):
    from meydan.runtime import define_tables
    from meydan.sim import catch_up

    with Sandbox(URL) as box:
        md = MetaData()
        tables = define_tables(md)
        md.create_all(box.engine)
        with box.engine.begin() as c:  # as an app's migrations for an older meydan left it
            c.execute(text("ALTER TABLE meydan_inbox DROP COLUMN reply_after"))
            c.execute(text("ALTER TABLE meydan_inbox DROP COLUMN hold_reason"))
        changed = catch_up(box.engine, [tables.inbox, tables.turns])
        assert changed == ["meydan_inbox.reply_after", "meydan_inbox.hold_reason"]
        assert catch_up(box.engine, [tables.inbox, tables.turns]) == []  # nothing left to do
    with pytest.raises(SandboxError):  # never a database that is not a sandbox
        catch_up(create_engine(URL), [tables.inbox])

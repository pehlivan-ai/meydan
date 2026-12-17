"""meydan.facts: what an agent knows, kept as data people edit; every change kept as a version.
A real Postgres. The app here is a club with classes. Test data is fake: this is a public
repository.
"""

import pytest
from conftest import URL, unavailable
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine, select, text

from meydan import facts as fx
from meydan.auth import AuthConfig, grant, issue_service_key
from meydan.auth.web import Auth
from meydan.runtime import define_tables
from meydan.runtime.identity import new_actor


@pytest.fixture
def world():
    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception as e:
        unavailable(f"no Postgres test database: {e}")
    md = MetaData()
    t = define_tables(md)
    tables = fx.define_tables(md)
    md.drop_all(engine)
    md.create_all(engine)
    yield engine, t, fx.Facts(t, tables)
    md.drop_all(engine)
    engine.dispose()


def test_what_the_agent_reads_is_the_subjects_facts_in_the_order_asked(world):
    engine, t, facts = world
    with engine.begin() as conn:
        facts.put(conn, "class:pilates", "level", "Beginners welcome.", position=1)
        facts.put(conn, "class:pilates", "age", "From 16.", position=0)
        facts.put(conn, "club:main", "parking", "There is parking.",
                  say_when="when they ask how to come")  # fmt: skip
        facts.put(conn, "class:yoga", "age", "From 12.")
        read = facts.of(conn, ["club:main", "class:pilates"])
    assert [(f.subject, f.topic) for f in read] == [
        ("club:main", "parking"), ("class:pilates", "age"), ("class:pilates", "level")
    ]  # fmt: skip
    assert read[0].say_when == "when they ask how to come" and read[1].say_when is None


def test_a_change_is_kept_with_who_made_it_and_saying_the_same_again_writes_nothing(world):
    engine, t, facts = world
    with engine.begin() as conn:
        ada = new_actor(conn, t, "person", "Ada")
        assert facts.put(conn, "class:pilates", "age", "From 16.", by=ada)
        assert not facts.put(conn, "class:pilates", "age", "  From 16. ", by=ada)  # the same
        assert facts.put(conn, "class:pilates", "age", "From 15.", by=ada)
        assert facts.remove(conn, "class:pilates", "age", by=ada)
        assert not facts.remove(conn, "class:pilates", "age", by=ada)
        history = facts.history(conn, "class:pilates", "age")
        audited = conn.scalars(select(t.audit.c.action).order_by(t.audit.c.at)).all()
    assert [(v.says, v.removed, v.by) for v in history] == [
        (None, True, ada), ("From 15.", False, ada), ("From 16.", False, ada)
    ]  # fmt: skip
    assert audited == ["fact:put:class:pilates/age"] * 2 + ["fact:remove:class:pilates/age"]


def test_a_fact_without_its_reference_or_words_is_refused(world):
    engine, t, facts = world
    with engine.begin() as conn:
        for subject, topic, says, reason in [
            ("pilates", "age", "x", "subject"),  # not kind:key
            ("class:pilates", " ", "x", "topic"),
            ("class:pilates", "age", "   ", "says"),
            ("class:pilates", "age", "x" * 2001, "says"),
        ]:
            with pytest.raises(fx.FactError) as e:
                facts.put(conn, subject, topic, says)
            assert e.value.reason == reason


def test_the_teams_screen_reads_with_its_scope_and_writes_only_with_the_writing_one(world):
    engine, t, facts = world
    auth = Auth(engine, t, AuthConfig(audience="ops"))
    with engine.begin() as conn:
        _, reader = issue_service_key(conn, t, "screen", {"facts:read"}, audience="ops")
        editor, writer = issue_service_key(conn, t, "editor", {"facts:read"}, audience="ops")
        grant(conn, t, editor, "facts:write")
    app = FastAPI()
    app.include_router(fx.routes(facts, engine, auth), prefix="/facts")
    client = TestClient(app)
    body = {"says": "Beginners welcome.", "say_when": "when they say they never did it"}
    as_ = lambda key: {"Authorization": f"Bearer {key}"}  # noqa: E731
    assert (
        client.put("/facts/class:pilates/level", json=body, headers=as_(reader)).status_code == 403
    )
    assert (
        client.put("/facts/class:pilates/level", json=body, headers=as_(writer)).status_code == 204
    )
    listed = client.get("/facts", params={"subject": "class:pilates"}, headers=as_(reader)).json()
    assert listed == [{"subject": "class:pilates", "topic": "level", "says": "Beginners welcome.",
                       "say_when": "when they say they never did it"}]  # fmt: skip
    assert client.put("/facts/pilates/level", json=body, headers=as_(writer)).status_code == 422
    assert client.delete("/facts/class:pilates/level", headers=as_(writer)).status_code == 204
    assert client.delete("/facts/class:pilates/level", headers=as_(writer)).status_code == 404
    history = client.get("/facts/class:pilates/history", headers=as_(reader)).json()
    assert [h["removed"] for h in history] == [True, False]

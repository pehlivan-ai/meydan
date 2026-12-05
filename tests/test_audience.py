"""meydan.audience: a named question about the app's people, resolved when asked; who of them we
may write to freely now.

A real Postgres; the runtime's own tables. Test data is fake: this is a public repository.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import URL, msg, receive, runtime, unavailable
from pydantic import BaseModel, ValidationError
from sqlalchemy import MetaData, create_engine, select, text, update

from meydan.audience import Audience, Audiences, Member, UnknownAudienceError, reachable
from meydan.runtime import define_tables
from meydan.runtime.identity import new_actor


class EventParams(BaseModel):
    event_id: int


@pytest.fixture
def w():
    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception as e:
        unavailable(f"no Postgres test database: {e}")
    md = MetaData()
    t = define_tables(md)
    md.drop_all(engine)
    md.create_all(engine)

    async def handler(turn):
        return []

    rt = runtime((engine, t), handler)
    yield engine, t, rt
    md.drop_all(engine)
    engine.dispose()


def writes(rt, t, sender: str, at: datetime) -> uuid.UUID:
    """Someone writes to us at `at` (the inbox keeps the database's time: set back here); their
    actor."""
    mid = f"m-{sender}-{at.timestamp()}"
    receive(rt, [msg(mid, "merhaba", at, sender=sender)])
    with rt.engine.begin() as c:
        i, cl = t.inbox, t.claims
        c.execute(update(i).where(i.c.message_id == mid).values(received_at=at))
        return c.scalar(
            select(cl.c.actor_id)
            .join(i, i.c.sender_identity_id == cl.c.identity_id)
            .where(i.c.sender == sender)
            .limit(1)
        )


def roster(ids):
    """An audience over a fixed list: who takes part in event 1 (one of them named twice)."""

    def resolve(conn, p: EventParams):
        assert isinstance(p, EventParams)
        if p.event_id != 1:
            return []
        return [Member(ids[0], "Ada", {"seat": 1}), Member(ids[1], "Ben"),
                Member(ids[0], "Ada again"), Member(ids[2], "Deniz")]  # fmt: skip

    return Audience("test.participants", "Participants", resolve, params=EventParams)


def test_members_are_each_person_once_in_the_apps_order():
    ids = [uuid.uuid4() for _ in range(3)]
    audiences = Audiences([roster(ids)])
    people = audiences.members(None, "test.participants", {"event_id": 1})
    assert [m.actor_id for m in people] == ids
    assert people[0].name == "Ada" and people[0].data == {"seat": 1}
    assert audiences.members(None, "test.participants", EventParams(event_id=2)) == []


def test_parameters_are_checked_and_names_must_exist():
    ids = [uuid.uuid4() for _ in range(3)]
    plain = Audience("test.everyone", "Everyone", lambda conn, p: [Member(ids[0])])
    audiences = Audiences([roster(ids), plain])
    with pytest.raises(ValidationError):
        audiences.members(None, "test.participants", {"event_id": "not a number"})
    with pytest.raises(ValueError, match="no parameters"):
        audiences.members(None, "test.everyone", {"event_id": 1})
    assert [m.actor_id for m in audiences.members(None, "test.everyone")] == [ids[0]]
    with pytest.raises(UnknownAudienceError):
        audiences.members(None, "test.nobody")
    with pytest.raises(ValueError, match="two audiences"):
        Audiences([plain, plain])
    assert [a.name for a in audiences] == ["test.participants", "test.everyone"]


def test_reachable_says_who_we_may_write_to_freely_now(w):
    engine, t, rt = w
    now = datetime.now(UTC)
    recent = writes(rt, t, "+905550000301", now - timedelta(hours=2))
    stale = writes(rt, t, "+905550000302", now - timedelta(days=2))
    with engine.begin() as c:
        silent = new_actor(c, t, "person", "Silent")
    members = [Member(recent, "Ada"), Member(stale, "Ben"), Member(silent, "Deniz")]
    with engine.connect() as c:
        r = reachable(c, t, rt.rules, members)
    assert [p.status for p in r] == ["open", "closed", "never"]
    assert (r.count("open"), r.count("closed"), r.count("never"), len(r)) == (1, 1, 1, 3)
    assert r.only("open")[0].reach.sender == "+905550000301"
    assert r.only("closed")[0].reach.conversation_id is not None


def test_reachable_uses_their_latest_message(w):
    engine, t, rt = w
    now = datetime.now(UTC)
    ada = writes(rt, t, "+905550000303", now - timedelta(days=3))
    writes(rt, t, "+905550000303", now - timedelta(minutes=5))
    with engine.connect() as c:
        r = reachable(c, t, rt.rules, [Member(ada)])
        assert [p.status for p in r] == ["open"]
        assert reachable(c, t, rt.rules, []).people == ()

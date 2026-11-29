"""meydan.network: ties between people, append-only; an address followed to its owner.

A real Postgres. Test data is fake: this is a public repository.
"""

import pytest
from conftest import URL, unavailable
from sqlalchemy import MetaData, create_engine, select, text

from meydan import network as nw
from meydan.channels.base import Address
from meydan.runtime import define_tables
from meydan.runtime.identity import claim, new_actor, resolve

PHONE = Address("tel", "+905550000201")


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
    ties = nw.define_tables(md)
    md.drop_all(engine)
    md.create_all(engine)
    yield engine, t, nw.Network(t, ties)
    md.drop_all(engine)
    engine.dispose()


def test_a_tie_to_an_address_becomes_theirs_once_they_own_it(world):
    engine, t, net = world
    with engine.begin() as conn:
        ada = new_actor(conn, t, "person", "Ada")
        tie = net.tie(conn, ada, "invited", to=PHONE, subject="event:1", source="seat:9")
        assert tie.to_actor is None and tie.to == PHONE
        assert net.ties(conn, to=PHONE)[0].id == tie.id
        ben = new_actor(conn, t, "person", "Ben")
        claim(conn, t, resolve(conn, t, PHONE), ben, "test")
        # read later: the address leads to Ben
        [seen] = net.ties(conn, to_actor=ben)
        assert seen.id == tie.id and seen.to_actor == ben
        assert net.neighbors(conn, ada) == {ben}
        assert net.neighbors(conn, ben) == {ada}


def test_a_tie_to_a_known_address_ends_at_its_owner_and_is_found_both_ways(world):
    engine, t, net = world
    with engine.begin() as conn:
        ada, ben = new_actor(conn, t, "person"), new_actor(conn, t, "person")
        claim(conn, t, resolve(conn, t, PHONE), ben, "test")
        tie = net.tie(conn, ada, "invited", to=PHONE)
        assert tie.to_actor == ben
        assert [x.id for x in net.ties(conn, to=PHONE)] == [tie.id]
        assert [x.id for x in net.ties(conn, to_actor=ben)] == [tie.id]


def test_reads_filter_by_kind_subject_and_direction(world):
    engine, t, net = world
    with engine.begin() as conn:
        ada, ben, can = (new_actor(conn, t, "person") for _ in range(3))
        net.tie(conn, ada, "invited", to_actor=ben, subject="event:1")
        net.tie(conn, ben, "interested", to_actor=ada, subject="event:1")
        net.tie(conn, can, "not_interested", to_actor=ada, subject="event:2")
        assert net.tied(conn, kind="not_interested", from_actor=can)
        assert not net.tied(conn, kind="not_interested", from_actor=ben)
        assert [x.kind for x in net.ties(conn, subject="event:1")] == ["invited", "interested"]
        assert len(net.ties(conn, kind=["interested", "not_interested"], to_actor=ada)) == 2
        assert net.neighbors(conn, ada, kind="invited") == {ben}


def test_ties_are_facts_on_the_bus_and_refuse_what_makes_no_sense(world):
    engine, t, net = world
    with engine.begin() as conn:
        ada = new_actor(conn, t, "person")
        tie = net.tie(conn, ada, "invited", to=PHONE)
        fact = conn.execute(select(t.events).where(t.events.c.subject_id == tie.id)).one()
        assert fact.kind == "network.tied" and fact.data["kind"] == "invited"
        for kwargs, reason in [({}, "no_end"), ({"to_actor": ada}, "self")]:
            with pytest.raises(nw.NetworkError) as e:
                net.tie(conn, ada, "invited", **kwargs)
            assert e.value.reason == reason
        with pytest.raises(nw.NetworkError):
            net.tie(conn, ada, "", to=PHONE)

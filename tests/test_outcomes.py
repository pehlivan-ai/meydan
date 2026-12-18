"""meydan.outcomes: an outcome holds for someone. One fact becomes the outcomes of several
owners, together and once; a conversion is the business's and never a person's; each new outcome
is announced on the bus."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import MetaData, func, insert, select

from meydan import data
from meydan.bus import Bus, Subscriber, emit
from meydan.outcomes import (
    REACHED,
    Conversion,
    Outcome,
    OutcomeError,
    Outcomes,
    Owner,
    define_tables,
)


@pytest.fixture
def world(db):
    engine, rt = db
    md = MetaData()
    ot = define_tables(md)
    md.drop_all(engine)
    md.create_all(engine)
    with engine.begin() as c:
        business, parent = (
            c.scalar(insert(rt.actors).values(kind=k).returning(rt.actors.c.id))
            for k in ("org", "person")
        )
    yield engine, rt, ot, business, parent
    md.drop_all(engine)


def announced(engine, rt):
    e = rt.events
    with engine.connect() as c:
        return (
            c.execute(select(e.c.data).where(e.c.kind == REACHED).order_by(e.c.at)).scalars().all()
        )


def bus_with(engine, rt, outcomes, *more):
    ev = Bus(engine, rt, [*outcomes.subscribers(), *more])
    ev.register()
    return ev


async def test_one_fact_is_the_outcomes_of_several_owners_together_and_once(world):
    engine, rt, ot, business, parent = world
    outcomes = Outcomes(engine, rt, ot)

    @outcomes.on("app.enrolled")
    def enrolled(fact):
        yield Conversion("app.enrolled", Owner.actor(business), about=Owner.actor(parent),
                         value=Decimal("1500.00"),
                         currency="TRY")  # fmt: skip
        yield Outcome("app.started_lessons", Owner("app.student", fact.data["student"]))
        yield Outcome("app.found_a_place", Owner.actor(parent))

    ev = bus_with(engine, rt, outcomes)
    with engine.begin() as c:
        fid = emit(c, rt, "app.enrolled", data={"student": "s-1"})
    assert await ev.drain_once() == 1

    with engine.connect() as c:
        made = outcomes.from_source(c, f"fact:{fid}")
    assert {(o.name, o.owner.kind, o.conversion) for o in made} == {
        ("app.enrolled", "actor", True),
        ("app.started_lessons", "app.student", False),
        ("app.found_a_place", "actor", False),
    }
    conv = next(o for o in made if o.conversion)
    assert conv.value == Decimal("1500.00") and conv.currency == "TRY"
    assert conv.about == Owner.actor(parent)  # the business's, about the person who enrolled
    with engine.connect() as c:
        assert outcomes.get(c, conv.id) == conv
    assert all(o.at.tzinfo is not None for o in made)  # the fact's time
    assert sorted(d["name"] for d in announced(engine, rt)) == sorted(o.name for o in made)

    # The bus delivers at least once: the same fact again makes nothing new, announces nothing.
    outcomes._derive(next(iter(_facts(engine, rt, fid))))
    with engine.connect() as c:
        assert len(outcomes.from_source(c, f"fact:{fid}")) == 3
    assert len(announced(engine, rt)) == 3


def _facts(engine, rt, fid):
    """The fact as a subscriber gets it, to hand it over again (a redelivery)."""
    from meydan.bus import DomainEvent

    e = rt.events
    with engine.connect() as c:
        r = c.execute(select(e).where(e.c.id == fid)).one()
    yield DomainEvent(r.id, r.kind, r.key, r.subject_id, r.channel, r.data, r.at, 2, r.id)


async def test_a_conversion_is_never_a_persons_and_the_fact_goes_dead_with_the_reason(world):
    engine, rt, ot, business, parent = world
    outcomes = Outcomes(engine, rt, ot)

    @outcomes.on("app.enrolled")
    def wrong(fact):
        return [Outcome("app.found_a_place", Owner.actor(parent)),
                Conversion("app.enrolled", Owner.actor(parent))]  # fmt: skip

    ev = bus_with(engine, rt, outcomes)
    with engine.begin() as c:
        fid = emit(c, rt, "app.enrolled")
    await ev.drain_once()

    d = rt.event_deliveries
    with engine.connect() as c:
        status, error = c.execute(
            select(d.c.status, d.c.last_error).where(d.c.event_id == fid)
        ).one()
        assert outcomes.from_source(c, f"fact:{fid}") == []  # none of them: together or not at all
    assert status == "dead" and "never a person's" in error


async def test_a_rule_can_look_something_up_and_may_make_one_or_none(world):
    engine, rt, ot, business, parent = world
    outcomes = Outcomes(engine, rt, ot)

    @outcomes.on("app.trial_booked")
    def booked(fact, conn):  # a second argument: the transaction, to look something up
        kind = conn.scalar(select(rt.actors.c.kind).where(rt.actors.c.id == business))
        return Conversion("app.trial_booked", Owner.actor(business), data={"by": kind})

    @outcomes.on("app.trial_booked", "app.asked")
    def nothing(fact):
        return None

    ev = bus_with(engine, rt, outcomes)
    with engine.begin() as c:
        fid = emit(c, rt, "app.trial_booked")
        emit(c, rt, "app.asked")
    await ev.drain_once()
    with engine.connect() as c:
        [one] = outcomes.from_source(c, f"fact:{fid}")
    assert one.name == "app.trial_booked" and one.data == {"by": "org"}


def test_recorded_where_it_happened_once_per_source_and_read_by_owner(world):
    engine, rt, ot, business, parent = world
    outcomes = Outcomes(engine, rt, ot)
    me = Owner.actor(parent)
    with engine.begin() as c:
        first = outcomes.record(c, Outcome("app.first_lesson", me), source="lesson:1")
        again = outcomes.record(c, Outcome("app.first_lesson", me), source="lesson:1")
        outcomes.record(c, Conversion("app.paid", Owner.actor(business), value=Decimal("10"),
                                      currency="EUR"), source="payment:1")  # fmt: skip
    assert len(first) == 1 and again == []  # the same source, name and owner: once
    with engine.begin() as c:  # one with its time, one without (now), in one write
        when = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
        both = outcomes.record(c, Outcome("app.stage", me, at=when), Outcome("app.bow", me),
                               source="show:1")  # fmt: skip
    assert {o.name: o.at == when for o in both} == {"app.stage": True, "app.bow": False}
    with engine.connect() as c:
        assert [o.name for o in outcomes.of(c, me)] == ["app.stage", "app.first_lesson", "app.bow"]
        assert outcomes.of(c, me, names=["app.paid"]) == []
        assert c.scalar(select(func.count()).select_from(rt.events)) == 4  # each announced
    with pytest.raises(OutcomeError, match="own key"), engine.begin() as c:
        outcomes.record(c, Outcome("app.x", me), source="fact:not-yours")


def test_what_cannot_be_kept_is_refused_when_it_is_made():
    me = Owner("app.member", "7")
    with pytest.raises(OutcomeError, match="with its currency"):
        Outcome("app.paid", me, value=Decimal("5"))
    with pytest.raises(OutcomeError, match="ISO 4217"):
        Conversion("app.paid", me, value=Decimal("5"), currency="try")
    with pytest.raises(OutcomeError, match="name first"):
        Owner("student", "7")
    with pytest.raises(OutcomeError, match="is a UUID"):
        Owner.actor("not-an-id")  # a mistake, not something to retry
    with pytest.raises(OutcomeError, match="timezone-aware"):
        Outcome("app.x", me, at=datetime(2026, 1, 1))


def test_rules_come_before_the_runtime_takes_its_subscribers(db):
    engine, rt = db
    outcomes = Outcomes(engine, rt, define_tables(MetaData()))
    assert outcomes.subscribers() == []  # no rules, no subscriber
    with pytest.raises(RuntimeError, match="after subscribers"):
        outcomes.on("app.late")(lambda fact: None)


def test_outcomes_are_personal_data():
    t = define_tables(MetaData()).outcomes
    assert data.mark_of(t).kind == "personal"


async def test_whoever_cares_hears_each_new_outcome(world):
    engine, rt, ot, business, parent = world
    outcomes = Outcomes(engine, rt, ot)
    heard = []

    async def marketing(fact):
        heard.append(fact.data)

    @outcomes.on("app.enrolled")
    def enrolled(fact):
        return [Conversion("app.enrolled", Owner.actor(business)),
                Outcome("app.found_a_place", Owner.actor(parent))]  # fmt: skip

    ev = bus_with(engine, rt, outcomes, Subscriber("marketing", (REACHED,), marketing))
    with engine.begin() as c:
        emit(c, rt, "app.enrolled")
    await ev.drain_once()  # the outcomes are made and announced
    await ev.drain_once()  # the announcements are heard
    assert sorted((d["name"], d["conversion"]) for d in heard) == [
        ("app.enrolled", True),
        ("app.found_a_place", False),
    ]

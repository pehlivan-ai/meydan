"""meydan.marketing: the ad click a message carried is kept with the person; the business's
conversion about them goes back to Meta once, with that click and nothing else about them; it
waits while Meta is not set up, and is let go when it is too old or has no click."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from conftest import URL, msg, receive, runtime, unavailable
from sqlalchemy import MetaData, create_engine, insert, select, text

from meydan import data
from meydan.bus import Bus
from meydan.channels.base import Inbound
from meydan.marketing import (
    Clicks,
    MetaConversions,
    Signals,
    define_tables,
    whatsapp_referral,
)
from meydan.outcomes import Conversion, Outcome, Outcomes, Owner
from meydan.outcomes import define_tables as outcome_tables
from meydan.runtime import define_tables as define_runtime

CLICK = "ARAk-fake-click-id"
REFERRAL = {
    "source_type": "ad",
    "source_id": "1200000000000001",
    "source_url": "https://fb.me/fake",
    "headline": "A fake ad",
    "ctwa_clid": CLICK,
}


async def nothing(*_a, **_k):
    return None


class Meta:
    """Meta's endpoint, as far as the tests need it: what it got, and what it answers."""

    def __init__(self, *answers: httpx.Response):
        self.got: list[httpx.Request] = []
        self.answers = list(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.got.append(request)
        if self.answers:
            return self.answers.pop(0)
        return httpx.Response(200, json={"events_received": 1, "fbtrace_id": "trace-1"})


@pytest.fixture
def world():
    """meydan's tables with marketing's and outcomes' beside them (clicks refer to the inbox)."""
    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception as e:
        unavailable(f"no Postgres test database: {e}")
    md = MetaData()
    rt = define_runtime(md)
    mt, ot = define_tables(md), outcome_tables(md)
    md.drop_all(engine)
    md.create_all(engine)
    with engine.begin() as c:
        business = c.scalar(insert(rt.actors).values(kind="org").returning(rt.actors.c.id))
    yield engine, rt, mt, ot, business
    md.drop_all(engine)
    engine.dispose()


def arrive(world, referral, at=None):
    """A message from someone, from an ad (or not): kept in the inbox, announced as ingested."""
    rt = runtime(world[:2], nothing)
    at = at or datetime.now(UTC) - timedelta(minutes=5)
    m = msg("wamid.1", "Merhaba", at)
    payload = {"id": "wamid.1", **({"referral": referral} if referral else {})}
    receive(rt, [Inbound(m.channel, m.message_id, m.to, m.sender, at, m.kind, m.text, payload)])
    with rt.engine.connect() as c:
        i = rt.t.inbox
        return c.execute(select(i.c.id, i.c.sender_identity_id)).one()


def parts(world, meta=None, **network):
    engine, rt, mt, ot, business = world
    outcomes = Outcomes(engine, rt, ot)
    clicks = Clicks(engine, rt, mt)
    kw = dict(dataset_id="1", access_token="fake-token", whatsapp_business_account_id="2")
    net = MetaConversions(**(kw | network), client=httpx.AsyncClient(
        transport=httpx.MockTransport(meta or Meta())))  # fmt: skip
    send = {"app.trial_booked": "LeadSubmitted", "app.enrolled": "Purchase"}
    signals = Signals(engine, outcomes, clicks, mt, net, delay_s=0, send=send)
    bus = Bus(engine, rt, [*clicks.subscribers(), *signals.subscribers()])
    bus.register()
    return outcomes, clicks, signals, bus


def person_of(world, identity_id):
    from meydan.runtime import identity

    engine, rt = world[:2]
    with engine.connect() as c:
        return identity.owner(c, rt, identity_id)


def test_a_whatsapp_referral_is_read_and_a_plain_message_has_none():
    click = whatsapp_referral({"referral": REFERRAL})
    assert click.click_id == CLICK and click.source_id == "1200000000000001"
    assert click.network == "meta" and click.source_type == "ad"
    assert whatsapp_referral({"text": {"body": "hi"}}) is None
    assert whatsapp_referral(None) is None


async def test_a_conversion_goes_to_meta_once_with_the_click_and_nothing_else_about_them(world):
    engine, rt, mt, ot, business = world
    meta = Meta()
    outcomes, clicks, signals, bus = parts(world, meta)
    inbox_id, identity_id = arrive(world, REFERRAL)
    await bus.drain_once()  # the click is kept with the person
    person = person_of(world, identity_id)
    with engine.connect() as c:
        kept = clicks.last(c, person, before=datetime.now(UTC), within=timedelta(days=7))
    assert kept.click.click_id == CLICK and kept.actor_id == person

    with engine.begin() as c:
        [conv] = outcomes.record(
            c,
            Conversion("app.trial_booked", Owner.actor(business), about=Owner.actor(person)),
            Outcome("app.trial_day_set", Owner.actor(person)),  # theirs: it never goes
            source="trial:1",
        )[:1]
    await bus.drain_once()
    await bus.drain_once()

    [request] = meta.got
    assert request.url.path == "/v25.0/1/events"
    assert request.headers["Authorization"] == "Bearer fake-token"
    assert "fake-token" not in str(request.url)
    [event] = json.loads(request.content)["data"]
    assert event["event_name"] == "LeadSubmitted" and event["event_id"] == str(conv.id)
    assert event["action_source"] == "business_messaging"
    assert event["messaging_channel"] == "whatsapp"
    assert event["user_data"] == {"whatsapp_business_account_id": "2", "ctwa_clid": CLICK}
    with engine.connect() as c:
        row = signals.of(c, conv.id)
    assert row.state == "sent" and row.response["fbtrace_id"] == "trace-1"

    await signals.handle(conv.id)  # again: nothing more goes
    assert len(meta.got) == 1


async def test_it_waits_while_meta_is_not_set_up_and_goes_once_it_is(world):
    engine, rt, mt, ot, business = world
    meta = Meta()
    outcomes, clicks, signals, _ = parts(world, meta, dataset_id=None)
    _, identity_id = arrive(world, REFERRAL)
    await _drain_clicks(clicks, world)
    person = person_of(world, identity_id)
    with engine.begin() as c:
        [conv] = outcomes.record(
            c,
            Conversion(
                "app.enrolled",
                Owner.actor(business),
                about=Owner.actor(person),
                value=Decimal("1500"),
                currency="TRY",
            ),  # fmt: skip
            source="enrolment:1",
        )
    later = await signals.handle(conv.id)
    assert later is not None and later.seconds == signals.wait_s and meta.got == []
    with engine.connect() as c:
        assert signals.of(c, conv.id) is None  # nothing decided: it waits

    signals.network.dataset_id = "1"  # the dataset is there now
    assert await signals.handle(conv.id) is None
    [event] = json.loads(meta.got[0].content)["data"]
    assert event["event_name"] == "Purchase"
    assert event["custom_data"] == {"currency": "TRY", "value": 1500.0}


async def _drain_clicks(clicks, world):
    engine, rt = world[:2]
    i = rt.inbox
    with engine.connect() as c:
        for (inbox_id,) in c.execute(select(i.c.id)).all():
            clicks.keep(inbox_id)


async def test_no_click_no_person_or_too_old_is_let_go_with_the_reason(world):
    engine, rt, mt, ot, business = world
    meta = Meta()
    outcomes, clicks, signals, _ = parts(world, meta)
    _, identity_id = arrive(world, None)  # came from no ad
    await _drain_clicks(clicks, world)
    person = person_of(world, identity_id)
    with engine.begin() as c:
        [no_click] = outcomes.record(
            c, Conversion("app.trial_booked", Owner.actor(business), about=Owner.actor(person)),
            source="trial:2")  # fmt: skip
        [no_one] = outcomes.record(
            c, Conversion("app.trial_booked", Owner.actor(business)), source="trial:3"
        )
    await signals.handle(no_click.id)
    await signals.handle(no_one.id)
    with engine.connect() as c:
        assert signals.of(c, no_click.id).state == "skipped"
        assert "no ad click" in signals.of(c, no_click.id).reason
        assert signals.of(c, no_one.id).state == "skipped"
    assert meta.got == []


async def test_what_takes_longer_than_a_week_still_goes_with_its_click(world):
    """Booked the day of the click, attended ten days later: the event is fresh, the click old."""
    engine, rt, mt, ot, business = world
    meta = Meta()
    outcomes, clicks, signals, _ = parts(world, meta)
    _, identity_id = arrive(world, REFERRAL)
    await _drain_clicks(clicks, world)
    person = person_of(world, identity_id)
    attended = datetime.now(UTC) + timedelta(days=10)
    with engine.begin() as c:
        [conv] = outcomes.record(
            c, Conversion("app.trial_booked", Owner.actor(business), about=Owner.actor(person),
                          at=attended), source="attended:1")  # fmt: skip
        assert clicks.last(c, person, before=attended, within=timedelta(days=7)) is None
    signals.now = lambda: attended + timedelta(hours=1)
    await signals.handle(conv.id)
    with engine.connect() as c:
        assert signals.of(c, conv.id).state == "sent"
    assert len(meta.got) == 1


async def test_too_old_for_meta_expires(world):
    engine, rt, mt, ot, business = world
    outcomes, clicks, signals, _ = parts(world)
    _, identity_id = arrive(world, REFERRAL)
    await _drain_clicks(clicks, world)
    person = person_of(world, identity_id)
    with engine.begin() as c:
        [conv] = outcomes.record(
            c, Conversion("app.trial_booked", Owner.actor(business), about=Owner.actor(person)),
            source="trial:4")  # fmt: skip
    signals.now = lambda: datetime.now(UTC) + timedelta(days=8)
    await signals.handle(conv.id)
    with engine.connect() as c:
        assert signals.of(c, conv.id).state == "expired"


async def test_a_refusal_is_kept_and_dead_a_hiccup_is_tried_again(world):
    from meydan.bus import PermanentError
    from meydan.marketing import SignalError

    engine, rt, mt, ot, business = world
    refused = httpx.Response(400, json={"error": {"code": 100, "error_subcode": 2804066,
                                                  "message": "Invalid event"}})  # fmt: skip
    hiccup = httpx.Response(503, json={"error": {"code": 2, "message": "busy"}})
    outcomes, clicks, signals, _ = parts(world, Meta(hiccup, refused))
    _, identity_id = arrive(world, REFERRAL)
    await _drain_clicks(clicks, world)
    person = person_of(world, identity_id)
    with engine.begin() as c:
        [conv] = outcomes.record(
            c, Conversion("app.trial_booked", Owner.actor(business), about=Owner.actor(person)),
            source="trial:5")  # fmt: skip
    with pytest.raises(SignalError) as busy:
        await signals.handle(conv.id)
    assert busy.value.retryable
    with pytest.raises(PermanentError, match="2804066"):
        await signals.handle(conv.id)
    with engine.connect() as c:
        assert signals.of(c, conv.id).state == "failed"


def test_an_event_meta_would_refuse_fails_at_start(world):
    engine, rt, mt, ot, business = world
    net = MetaConversions(dataset_id="1", access_token="t", whatsapp_business_account_id="2")
    with pytest.raises(ValueError, match="Schedule"):
        Signals(engine, Outcomes(engine, rt, ot), Clicks(engine, rt, mt), mt, net,
                send={"app.trial_booked": "Schedule"})  # fmt: skip


def test_clicks_and_signals_are_personal_data():
    mt = define_tables(MetaData())
    assert {data.mark_of(t).kind for t in (mt.clicks, mt.signals)} == {"personal"}

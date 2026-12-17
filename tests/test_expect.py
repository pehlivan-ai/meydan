"""Expectations: what we wait for, completed once by a matching answer (runtime.expect).
Real Postgres 18 (see test_runtime.py). Fake numbers and ids only."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import T0, FakeChannel, msg, receive
from sqlalchemy import select, update
from test_interactions import who

from meydan.channels.base import Address, Outbound
from meydan.observe.query import interactions
from meydan.runtime import Runtime, RuntimeConfig
from meydan.runtime.expect import (
    Expectations,
    Handler,
    NotCompletedError,
    PendingError,
    Replies,
    ask,
    cancel,
    complete_by_key,
    expect,
    get,
)
from meydan.runtime.identity import new_actor

PHONE, OTHER = "+905550000001", "+905550000009"
ENDPOINT = Address("wa-pnid", "222")


def setup(db, **handler):
    """A runtime whose 'invite' answers are recorded in `seen`."""
    seen: dict[str, list] = {"answer": [], "close": []}

    def on_answer(conn, exp, routed):
        seen["answer"].append((exp.answer, routed.actor_id))
        return [Outbound.text_message(f"ok {exp.answer}")]

    def on_close(conn, exp):
        seen["close"].append(exp.state)

    engine, tables = db
    expectations = Expectations(
        tables,
        {"invite": Handler(on_answer, on_close, Replies(not_yours="değil", expired="doldu"))},
    )
    cfg = RuntimeConfig(debounce_s=0, max_wait_s=0, chars_per_second=1e9, presence="instant")
    rt = Runtime(engine, tables, FakeChannel(), lambda turn: [], cfg, expect=expectations)
    return rt, expectations, seen


async def asked(rt, key=None, on_pending="refuse", ttl=timedelta(days=7)):
    """Ask PHONE (accept/decline) and send it; returns the expectation and its button payloads."""
    with rt.engine.begin() as c:
        exp = ask(
            c, rt, kind="invite", channel="whatsapp", endpoint=ENDPOINT,
            address=Address("tel", PHONE), name="Ada", options=("accept", "decline"), ttl=ttl,
            message=lambda b: Outbound.template_message(
                "invite", "tr", buttons=(b["accept"], b["decline"])
            ),
            data={"role": "admin"}, key=key, on_pending=on_pending,
        )  # fmt: skip
    await rt.send_once()
    o = rt.t.outbox
    with rt.engine.connect() as c:
        row = c.execute(select(o).where(o.c.turn_id == exp.turn_id)).one()
    return exp, row


def press(rt, mid, button, wamid, sender=PHONE):
    m = replace(msg(mid, "Kabul", T0, sender=sender), kind="button", reply_to=wamid)
    m = replace(m, payload={"id": mid, "button": {"payload": button, "text": "Kabul"}})
    receive(rt, [m])
    o = rt.t.outbox
    with rt.engine.connect() as c:
        return c.scalars(select(o.c.message["text"].astext).order_by(o.c.created_at.desc())).first()


async def test_ask_sends_buttons_with_its_token_and_follows_the_message(db):
    rt, _, _ = setup(db)
    exp, row = await asked(rt)
    accept, decline = row.message["buttons"]
    assert accept.startswith("expect:") and accept.endswith(":accept")
    assert decline.split(":")[1] == accept.split(":")[1]  # one token, two options
    assert row.ref == f"expect:{exp.id}" and exp.state == "pending"
    with rt.engine.connect() as c:
        assert get(c, rt.t, exp.id).turn_id == row.turn_id
        [x] = interactions(c, rt.t, who(rt, "ops"), ref=f"expect:{exp.id}")
    assert x.template == "invite"


async def test_the_owner_answers_once(db):
    rt, _, seen = setup(db)
    exp, row = await asked(rt)
    accept, decline = row.message["buttons"]
    assert press(rt, "in1", accept, row.channel_message_id) == "ok accept"
    assert press(rt, "in2", decline, row.channel_message_id) == "This was already answered."
    assert [a for a, _ in seen["answer"]] == ["accept"]  # the app acted once
    with rt.engine.connect() as c:
        done = get(c, rt.t, exp.id)
    assert done.state == "answered" and done.answer == "accept" and done.answered_by is not None


async def test_someone_else_cannot_answer(db):
    rt, _, seen = setup(db)
    receive(rt, [msg("w0", "selam", T0, sender=PHONE)])  # PHONE is a known person
    exp, row = await asked(rt)
    assert press(rt, "in1", row.message["buttons"][0], row.channel_message_id, OTHER) == "değil"
    with rt.engine.connect() as c:
        assert get(c, rt.t, exp.id).state == "pending" and seen["answer"] == []


async def test_expired_cancelled_and_borrowed_tokens(db):
    rt, _, seen = setup(db)
    exp, row = await asked(rt)
    e = rt.t.expectations
    with rt.engine.begin() as c:
        c.execute(update(e).values(expires_at=T0))  # long past
    assert press(rt, "in1", row.message["buttons"][0], row.channel_message_id) == "doldu"
    assert seen["close"] == ["expired"]
    exp2, row2 = await asked(rt)
    with rt.engine.begin() as c:
        assert cancel(c, rt.t, exp2.id)
    assert press(rt, "in2", row2.message["buttons"][0], row2.channel_message_id) == (
        "This was cancelled."
    )
    exp3, row3 = await asked(rt)
    # The right token pressed on another message of ours: not this expectation's message.
    got = press(rt, "in3", row3.message["buttons"][0], row2.channel_message_id)
    assert got == "This is no longer valid."
    assert press(rt, "in4", "expect:nope:accept", None) == "This is no longer valid."


def test_a_closed_expectation_cancels_its_message_not_sent_yet(db):
    """An ask that can't be answered any more is not sent: cancelled before the sender takes it."""
    rt, _, _ = setup(db)
    with rt.engine.begin() as c:
        exp = ask(
            c, rt, kind="invite", channel="whatsapp", endpoint=ENDPOINT,
            address=Address("tel", PHONE), name="Ada", options=("accept", "decline"),
            ttl=timedelta(days=7), message=lambda b: Outbound.template_message(
                "invite", "tr", buttons=(b["accept"], b["decline"])
            ),
        )  # fmt: skip
        assert cancel(c, rt.t, exp.id)
    o = rt.t.outbox
    with rt.engine.connect() as c:
        row = c.execute(select(o).where(o.c.ref == f"expect:{exp.id}")).one()
    assert row.status == "cancelled" and "cancelled" in row.last_error


async def test_an_answer_while_its_question_is_being_sent_waits_for_nobody(db):
    """The sender holds the question's row until it has recorded the send. An answer that waited
    for that row, holding the conversation's, deadlocked with it."""
    rt, _, seen = setup(db)
    buttons: dict[str, str] = {}
    pressing: list[asyncio.Task] = []
    send = rt.channel.send

    async def pressed_while_sending(from_number, to, message):
        if not pressing:
            pressing.append(asyncio.create_task(
                asyncio.to_thread(press, rt, "in1", buttons["accept"], None)
            ))  # fmt: skip
            await asyncio.wait(pressing, timeout=2)
        return await send(from_number, to, message)

    rt.channel.send = pressed_while_sending

    def message(b):
        buttons.update(b)
        return Outbound.template_message("invite", "tr", buttons=(b["accept"], b["decline"]))

    with rt.engine.begin() as c:
        exp = ask(
            c, rt, kind="invite", channel="whatsapp", endpoint=ENDPOINT,
            address=Address("tel", PHONE), name="Ada", options=("accept", "decline"),
            ttl=timedelta(days=7), message=message,
        )  # fmt: skip
    await rt.send_once()
    await pressing[0]
    o = rt.t.outbox
    with rt.engine.connect() as c:
        assert get(c, rt.t, exp.id).state == "answered"
        rows = c.execute(select(o.c.ref, o.c.status).order_by(o.c.id)).all()
    assert [r.status for r in rows] == ["sent", "sent"]  # the question, then what its answer says
    assert rows[0].ref == f"expect:{exp.id}" and len(rt.channel.sent) == 2  # each went once
    assert [a for a, _ in seen["answer"]] == ["accept"]


async def test_on_pending_refuse_resend_allow(db):
    rt, _, _ = setup(db)
    first, row = await asked(rt, key="admin:+905550000001")
    with pytest.raises(PendingError) as e:
        await asked(rt, key="admin:+905550000001")
    assert e.value.expectation_id == first.id
    again, row2 = await asked(rt, key="admin:+905550000001", on_pending="resend")
    assert again.id == first.id  # the same thing, asked again
    # The first message's buttons carry the old token: it no longer works.
    assert press(rt, "in1", row.message["buttons"][0], row.channel_message_id) == (
        "This is no longer valid."
    )
    other, _ = await asked(rt, key="admin:+905550000001", on_pending="allow")
    assert other.id != first.id


async def test_sweep_closes_overdue_and_undeliverable(db):
    rt, expectations, seen = setup(db)
    late, _ = await asked(rt)
    lost, lost_row = await asked(rt)
    e, o = rt.t.expectations, rt.t.outbox
    with rt.engine.begin() as c:
        c.execute(update(e).where(e.c.id == late.id).values(expires_at=T0))
        c.execute(update(o).where(o.c.id == lost_row.id).values(status="dead"))
    assert expectations.sweep_once(rt.engine) == 2
    assert sorted(seen["close"]) == ["expired", "undeliverable"]
    assert expectations.sweep_once(rt.engine) == 0  # closed once
    with rt.engine.connect() as c:
        assert get(c, rt.t, lost.id).state == "undeliverable"


def test_expect_without_sending(db):
    engine, t = db
    with engine.begin() as c:
        exp, token = expect(
            c, t, kind="rsvp", channel="whatsapp", options=("yes", "no"), ttl=timedelta(hours=1)
        )
        assert exp.identity_id is None and len(token) > 10


def test_something_we_owe_is_completed_by_its_key_from_our_side(db):
    """A thing owed to someone (a card the agent may send at a good moment): the agent's tool
    or the team completes it by its key, no token; once; the sweep would run the fallback."""
    engine, t = db
    with engine.begin() as c:
        actor = new_actor(c, t, "person")
        exp, _ = expect(
            c, t, kind="card", channel="whatsapp", options=("sent",), ttl=timedelta(minutes=5),
            key="booking:1",
        )  # fmt: skip
        done = complete_by_key(c, t, kind="card", key="booking:1", answer="sent", by=actor)
        assert (done.id, done.state, done.answer, done.answered_by) == (
            exp.id,
            "answered",
            "sent",
            actor,
        )
        with pytest.raises(NotCompletedError) as again:
            complete_by_key(c, t, kind="card", key="booking:1", answer="sent")
        assert again.value.reason == "unknown"  # none live any more
        with pytest.raises(NotCompletedError) as other:
            complete_by_key(c, t, kind="other", key="booking:1", answer="sent")
        assert other.value.reason == "unknown"


async def test_what_waits_on_their_answer_is_in_the_agents_view(db):
    """The agent never guesses whether it asked something: a question asked of this person with
    buttons, unanswered and in time, is in its turn's view (meydan.agent.waiting)."""
    from meydan.agent import waiting  # noqa: PLC0415

    rt, _, _ = setup(db)
    receive(rt, [msg("w9", "hello", T0, sender=PHONE)])  # they wrote: an actor, an active claim
    exp, _ = await asked(rt)
    cl, i = rt.t.claims, rt.t.identities
    with rt.engine.connect() as c:
        actor = c.scalar(select(cl.c.actor_id).join(i, i.c.id == cl.c.identity_id)
                         .where(i.c.value == PHONE))  # fmt: skip
        lines = waiting(c, rt.t, actor)
    assert lines[0] == "Waiting now:" and "Asked them, waiting for their tap" in lines[1]
    assert "invite" in lines[1]
    with rt.engine.begin() as c:
        cancel(c, rt.t, exp.id)
        assert waiting(c, rt.t, actor) == []  # answered or closed: nothing waits


async def test_an_answer_the_agent_answers_is_recorded_and_reaches_its_turn(db):
    """on_answer returning None: the press is recorded as the answer, no reply is made for it,
    and the agent answers it as any message (its turn runs)."""
    rt, _, _ = setup(db)
    got: list[str] = []
    rt.expect.handlers["invite"] = Handler(lambda conn, exp, routed: got.append(exp.answer))
    exp, row = await asked(rt)
    press(rt, "in1", row.message["buttons"][0], row.channel_message_id)
    i = rt.t.inbox
    with rt.engine.connect() as c:
        assert get(c, rt.t, exp.id).answer == "accept" and got == ["accept"]
        processed = c.scalar(select(i.c.processed_at).where(i.c.message_id == "in1"))
    assert processed is None  # a turn will run for it


async def test_buttons_in_the_apps_own_message_are_known_by_its_turn(db):
    """An app sends the buttons in a message with its own ref (to follow its reads), and records
    the turn on the expectation: a press answering that message is the answer."""
    from meydan.runtime.expect import asked_in

    rt, _, seen = setup(db)
    exp, row = await asked(rt)
    with rt.engine.begin() as c:  # the app's own ref on the message, the turn not recorded
        c.execute(update(rt.t.outbox).where(rt.t.outbox.c.id == row.id).values(ref="app:42"))
        c.execute(update(rt.t.expectations).where(rt.t.expectations.c.id == exp.id)
                  .values(turn_id=None))  # fmt: skip
    accept = row.message["buttons"][0]
    assert press(rt, "in1", accept, row.channel_message_id) == "This is no longer valid."
    with rt.engine.connect() as c:
        assert get(c, rt.t, exp.id).state == "pending"  # not known by its ref alone
    with rt.engine.begin() as c:
        asked_in(c, rt.t, exp.id, row.turn_id)
    assert press(rt, "in2", accept, row.channel_message_id) == "ok accept"
    with rt.engine.connect() as c:
        assert get(c, rt.t, exp.id).state == "answered"

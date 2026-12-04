"""Messages that wait for the person's reply window (`enqueue(wait="window")`) and messages with a
`not_after`: held out of the line until the person next writes, then sent, oldest first; inside
the window they go at once; past `not_after` they are cancelled, never sent late."""

from datetime import UTC, datetime, timedelta

from conftest import T0, FakeChannel, msg, receive, runtime
from sqlalchemy import select, update

from meydan.channels.base import Address, Inbound, Outbound, TemplateUpdate
from meydan.runtime import templates


async def nothing(turn):
    return []


WORDS = Outbound.text_message("The day's programme: 10:00 opening, 11:00 group games.", ref="w")


def wrote_long_ago(rt):
    """Someone who wrote two days ago: their reply window is closed."""
    receive(rt, [msg("in1", "hi", T0)])
    with rt.engine.begin() as c:
        i = rt.t.inbox
        c.execute(update(i).values(received_at=datetime.now(UTC) - timedelta(days=2)))


def conversation(rt):
    with rt.engine.connect() as c:
        return c.scalar(select(rt.t.inbox.c.conversation_id))


def queue(rt, *messages, **kw):
    with rt.engine.begin() as c:
        rt.enqueue(c, channel="whatsapp", conversation_id=conversation(rt), from_number="222",
                   to="+905550000001", messages=list(messages), **kw)  # fmt: skip


def outbox(rt):
    with rt.engine.connect() as c:
        o = rt.t.outbox
        return c.execute(select(o.c.ref, o.c.status, o.c.wait).order_by(o.c.id)).all()


async def test_closed_window_words_wait_and_go_when_they_next_write(db):
    channel = FakeChannel()
    rt = runtime(db, nothing, channel)
    wrote_long_ago(rt)
    queue(rt, WORDS, wait="window")
    await rt.send_once()
    assert outbox(rt) == [("w", "held", "window")] and channel.sent == []

    receive(rt, [msg("in2", "Bilgilendirmeyi göster", datetime.now(UTC))])
    assert outbox(rt) == [("w", "pending", None)]
    await rt.send_once()
    assert [s for _, s, _ in outbox(rt)] == ["sent"]
    assert channel.sent[-1][2].startswith("The day's programme")


async def test_inside_the_window_they_go_at_once(db):
    channel = FakeChannel()
    rt = runtime(db, nothing, channel)
    receive(rt, [msg("in1", "hi", datetime.now(UTC))])
    queue(rt, WORDS, wait="window")
    assert outbox(rt) == [("w", "pending", None)]
    await rt.send_once()
    assert [s for _, s, _ in outbox(rt)] == ["sent"]


async def test_a_waiting_message_never_blocks_what_comes_after_it(db):
    channel = FakeChannel()
    rt = runtime(db, nothing, channel)
    wrote_long_ago(rt)
    queue(rt, WORDS, wait="window")
    queue(rt, Outbound.template_message("invite", "tr", name="Ada", ref="t"))
    await rt.send_once()
    assert [(r, s) for r, s, _ in outbox(rt)] == [("w", "held"), ("t", "sent")]


async def test_past_not_after_it_is_cancelled_waiting_or_on_release(db):
    rt = runtime(db, nothing, FakeChannel())
    wrote_long_ago(rt)
    soon = datetime.now(UTC) + timedelta(hours=1)
    queue(rt, WORDS, wait="window", not_after=soon)
    queue(rt, Outbound.text_message("other", ref="o"), wait="window", not_after=soon)
    with rt.engine.begin() as c:  # an hour passes for the first one
        o = rt.t.outbox
        c.execute(update(o).where(o.c.ref == "w").values(not_after=datetime.now(UTC)))
    await rt.send_once()  # the sender's sweep
    assert [(r, s) for r, s, _ in outbox(rt)] == [("w", "cancelled"), ("o", "held")]

    with rt.engine.begin() as c:  # the second one too, then they write
        c.execute(update(o).where(o.c.ref == "o").values(not_after=datetime.now(UTC)))
    receive(rt, [msg("in2", "hello", datetime.now(UTC))])
    assert [(r, s) for r, s, _ in outbox(rt)] == [("w", "cancelled"), ("o", "cancelled")]


async def test_a_template_held_in_review_is_cancelled_past_not_after(db):
    rt = runtime(db, nothing, FakeChannel())
    wrote_long_ago(rt)
    with rt.engine.begin() as c:
        templates.record(c, rt.t, TemplateUpdate("whatsapp", "waba", "invite", "tr", T0,
                                                 status="PENDING"))  # fmt: skip
    queue(rt, Outbound.template_message("invite", "tr", name="Ada", ref="t"),
          not_after=datetime.now(UTC) + timedelta(minutes=5))  # fmt: skip
    await rt.send_once()
    assert outbox(rt)[0][1] == "held"
    with rt.engine.begin() as c:
        o = rt.t.outbox
        c.execute(update(o).values(not_after=datetime.now(UTC)))
    await rt.send_once()
    assert outbox(rt)[0][1] == "cancelled"


async def test_a_reaction_or_someone_else_writing_releases_nothing(db):
    rt = runtime(db, nothing, FakeChannel())
    wrote_long_ago(rt)
    queue(rt, WORDS, wait="window")
    reaction = Inbound("whatsapp", "r1", Address("wa-pnid", "222"), Address("tel", "+905550000001"),
                       datetime.now(UTC), "reaction", "👍", {"id": "r1"})  # fmt: skip
    receive(rt, [reaction, msg("x1", "hi", datetime.now(UTC), sender="+905550000099")])
    assert outbox(rt) == [("w", "held", "window")]


def test_wait_is_one_of_the_known_reasons(db):
    import pytest

    rt = runtime(db, nothing, FakeChannel())
    wrote_long_ago(rt)
    with pytest.raises(ValueError):
        queue(rt, WORDS, wait="tomorrow")

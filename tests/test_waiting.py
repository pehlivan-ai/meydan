"""A person nobody answered is told to the team, whatever the reason; and who answers in each
state of a conversation, for each thing that can happen in it."""

from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeChannel, msg, receive, runtime
from sqlalchemy import func, select, text, update

from meydan import notify, operator
from meydan.channels.base import Outbound
from meydan.handoff import AGENT, Handoff, hand_off
from meydan.runtime.waiting import WAITING, given_up_unanswered, waiting

NOW = datetime.now(UTC)
ANNA = "+15550005001"
TEN = timedelta(minutes=10)


async def echo(turn):
    return [Outbound.text_message(f"re: {turn.text}")]


def conversation(rt):
    with rt.engine.connect() as c:
        return c.scalar(select(rt.t.conversations.c.id))


def ago(rt, minutes):
    """Everything unanswered arrived this long ago."""
    i, at = rt.t.inbox, func.clock_timestamp() - timedelta(minutes=minutes)
    with rt.engine.begin() as c:
        c.execute(update(i).where(i.c.processed_at.is_(None)).values(received_at=at))


def told(rt):
    e = rt.t.events
    with rt.engine.connect() as c:
        return list(c.scalars(select(e.c.data).where(e.c.kind == WAITING).order_by(e.c.at)))


async def test_a_conversation_someone_forgot_is_told_once(db):
    rt = runtime(db, echo, FakeChannel(), waiting_after=TEN)
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    assert rt.tell_waiting_once() == 0  # answered
    with rt.engine.begin() as c:
        operator.takeover(c, rt.t, conversation(rt), "ada")
    receive(rt, [msg("a2", "what does it cost?", NOW, sender=ANNA)])
    await rt.work_once()
    assert rt.tell_waiting_once() == 0  # not ten minutes yet
    ago(rt, 11)
    assert rt.tell_waiting_once() == 1
    assert [(d["messages"], d["held_by"]) for d in told(rt)] == [(1, "ada")]
    receive(rt, [msg("a3", "hello?", NOW, sender=ANNA)])
    assert rt.tell_waiting_once() == 0  # the same wait
    with rt.engine.begin() as c:
        ada = operator.staff_actor(c, rt.t, "crm:user/7", "Ada")
        operator.send(c, rt, conversation(rt), "It is 50.", ada, taken_by="ada")
        assert waiting(c, rt.t) == []
    receive(rt, [msg("a4", "thanks, and for two?", NOW, sender=ANNA)])
    ago(rt, 11)
    assert rt.tell_waiting_once() == 1  # another wait


async def test_given_back_the_agent_has_its_own_time_and_is_told_on_again(db):
    rt = runtime(db, echo, FakeChannel(), waiting_after=TEN)
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    with rt.engine.begin() as c:
        operator.takeover(c, rt.t, conversation(rt), "ada")
    ago(rt, 30)
    assert rt.tell_waiting_once() == 1
    with rt.engine.begin() as c:
        operator.handback(c, rt.t, conversation(rt))
    assert rt.tell_waiting_once() == 0  # the agent has it since just now
    h = rt.t.operator_holds
    with rt.engine.begin() as c:
        c.execute(update(h).values(until=func.clock_timestamp() - timedelta(minutes=11)))
    assert rt.tell_waiting_once() == 1 and [d["held_by"] for d in told(rt)] == ["ada", None]


async def test_a_handoff_with_a_wait_is_not_waiting_one_without_is(db):
    for kind, n in ((Handoff("timed", wait="1h", silent=True), 0), (Handoff("full"), 1)):
        rt = runtime(db, echo, FakeChannel(), waiting_after=TEN)
        receive(rt, [msg(f"b{n}", "hello", NOW, sender=f"{ANNA}{n}")])
        with rt.engine.begin() as c:
            conv = c.scalar(select(rt.t.inbox.c.conversation_id)
                            .where(rt.t.inbox.c.message_id == f"b{n}"))  # fmt: skip
            hand_off(kind, conn=c, tables=rt.t, conversation_id=conv)
        ago(rt, 30)
        with rt.engine.connect() as c:
            assert len(waiting(c, rt.t, TEN, conversation_id=conv)) == n


async def test_a_turn_given_up_leaves_them_waiting(db):
    async def broken(turn):
        raise RuntimeError("a bug")

    rt = runtime(db, broken, FakeChannel(), waiting_after=timedelta(0), max_turn_attempts=1)
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    with rt.engine.connect() as c:
        [w] = waiting(c, rt.t)
    assert (w.held_by, w.said, w.messages) == (None, "hello", 1)
    assert rt.tell_waiting_once() == 1 and rt.tell_waiting_once() == 0


async def test_a_reply_is_looked_for_only_where_a_turn_gave_up(db):
    """Asked again and again, so what it costs must not grow with every message ever answered."""
    rt = runtime(db, echo, FakeChannel())
    for n in range(20):
        receive(rt, [msg(f"a{n}", "hello", NOW, sender=ANNA)])
        await rt.work_once()
    i = rt.t.inbox
    with rt.engine.begin() as c:
        first = c.scalar(select(i.c.id).order_by(i.c.id).limit(1))
        c.execute(update(i).where(i.c.id == first).values(error="gave up, error: x"))
        q = select(i.c.id).where(i.c.processed_at.is_(None) | given_up_unanswered(rt.t))
        sql = q.compile(c, compile_kwargs={"literal_binds": True})
        plan = c.execute(text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(sql).replace(":", "\\:")))
        scan = plan.scalar()[0]["Plan"]

    def looked(node):
        mine = node["Actual Loops"] if node.get("Parent Relationship") == "SubPlan" else 0
        return mine + sum(looked(p) for p in node.get("Plans", []))

    assert looked(scan) == 1


async def test_not_watched_unless_asked(db):
    rt = runtime(db, echo, FakeChannel())
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    ago(rt, 60)
    assert rt.tell_waiting_once() == 0 and told(rt) == []


async def test_the_teams_phones_hear_it_unless_answered_meanwhile(db):
    engine, t = db
    rt = runtime(db, echo, FakeChannel(), waiting_after=TEN)
    rings = notify.when_waiting(engine, t, kind="waits", title=lambda w: "Waits")
    with engine.begin() as c:
        notify.subscribe(c, t, "ada", endpoint="https://push.example/1", p256dh="p", auth="a")
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    ago(rt, 11)

    class Fact:
        subject_id = conversation(rt)

    await rings.handle(Fact)
    await rt.work_once()  # answered
    await rings.handle(Fact)
    n = t.notifications
    with engine.connect() as c:
        rang = c.scalars(select(n.c.payload["notification"]["body"].astext)).all()
    assert rang == ["hello"]
    # While a person has it, `when_taken_over` rings: this one may be told not to.
    quiet = notify.when_waiting(engine, t, kind="waits", taken_over=False)
    with engine.begin() as c:
        operator.takeover(c, t, Fact.subject_id, "ada")
    receive(rt, [msg("a2", "and for two?", NOW, sender=ANNA)])
    await quiet.handle(Fact)
    with engine.connect() as c:
        assert len(c.scalars(select(n.c.id)).all()) == 1


# ── Who answers ──────────────────────────────────────────────────────────────────────────────
# Every state a conversation can be in, and everything that can happen to it. The agent asks to
# hand off at every turn it can (the worst case). What must hold in each: who has the conversation
# after it, and whether the agent answered. A new state or event is a new row or column here.

TIMED = Handoff("timed", wait="10m", silent=True)
FULL = Handoff("full")  # its reply goes: "a person has this"
STATES = ("agent", "timed", "full", "person", "person_30m")
EVENTS = {
    # event: {state: (who has it, what the agent said last)}; "handed" is its reply to a handoff
    "they write": {
        "agent": (AGENT, None),
        "timed": (AGENT, None),
        "full": (AGENT, "handed"),
        "person": ("ada", None),
        "person_30m": ("ada", None),
    },
    "the time ends": {"timed": (None, "answered"), "person_30m": (None, "answered")},
    "given back": {
        "timed": (None, "answered"),
        "full": (None, "handed"),  # it was told that a person has it: nothing waits
        "person": (None, "answered"),
        "person_30m": (None, "answered"),
    },
    "the team writes": {
        "agent": ("bora", None),
        "timed": ("bora", None),
        "full": ("bora", "handed"),
        "person": ("bora", None),
        "person_30m": ("bora", None),
    },
    "the team writes, they write, given back": {
        "agent": (None, "answered"),
        "timed": (None, "answered"),
        "full": (AGENT, "handed"),  # only a person may answer it, and the person is told so
        "person": (None, "answered"),
        "person_30m": (None, "answered"),
    },
}
CELLS = [(s, e, w) for e, row in EVENTS.items() for s, w in row.items()]


@pytest.mark.parametrize(
    ("state", "event", "expected"), CELLS, ids=[f"{s}: {e}" for s, e, _ in CELLS]
)
async def test_who_answers(db, state, event, expected):
    kind = FULL if state == "full" else TIMED

    async def agent(turn):
        if turn.text == "hello":
            return [Outbound.text_message("hi")]
        return [Outbound.text_message("handed" if hand_off(kind) else "answered")]

    rt = runtime(db, agent, FakeChannel())
    receive(rt, [msg("a0", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    conv, h = conversation(rt), rt.t.operator_holds

    def by_team():
        with rt.engine.begin() as c:
            bora = operator.staff_actor(c, rt.t, "crm:user/8", "Bora")
            operator.send(c, rt, conv, "From the team.", bora, taken_by="bora")

    def give_back():
        with rt.engine.begin() as c:
            operator.handback(c, rt.t, conv)

    if state.startswith("person"):
        with rt.engine.begin() as c:
            operator.takeover(c, rt.t, conv, "ada", timedelta(minutes=30) if "_" in state else None)
    if state != "agent" or event != "they write":
        receive(rt, [msg("a1", "a question", datetime.now(UTC), sender=ANNA)])
        if state != "agent":
            await rt.work_once()
            while await rt.send_once():  # what the agent said went, before anything else happens
                pass
    match event:
        case "they write":
            receive(rt, [msg("a2", "another", datetime.now(UTC), sender=ANNA)])
        case "the time ends":
            with rt.engine.begin() as c:
                c.execute(update(h).values(until=func.clock_timestamp()))
        case "given back":
            give_back()
        case "the team writes":
            by_team()
        case _:
            by_team()
            receive(rt, [msg("a2", "another", datetime.now(UTC), sender=ANNA)])
            await rt.work_once()
            give_back()
    await rt.work_once()
    o = rt.t.outbox
    with rt.engine.connect() as c:
        hold = operator.takeover_of(c, rt.t, conv)
        waits = waiting(c, rt.t)
        went = [
            text
            for text in c.scalars(
                select(o.c.message["text"].astext)
                .where(o.c.author == "agent", o.c.status.not_in(("superseded", "cancelled")))
                .order_by(o.c.created_at, o.c.id)
            )
            if text != "hi"
        ]
    assert (hold.taken_by if hold else None, went[-1] if went else None) == expected
    # Nobody waits without someone having them: the agent answers, or a hold says who must.
    assert not waits or hold is not None

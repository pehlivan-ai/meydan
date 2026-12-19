"""The agent hands a conversation to a person (meydan.handoff), for a time or until given back."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeChannel, msg, receive, runtime
from sqlalchemy import func, select, update

from meydan import notify, operator
from meydan.channels.base import Outbound
from meydan.handoff import AGENT, Handoff, hand_off, handoff_tool
from meydan.observe import current_turn
from meydan.tools import ToolContext

NOW = datetime.now(UTC)
ANNA = "+15550004001"

UNSURE = Handoff("unsure", wait="10m", silent=True)
REFUND = Handoff("refund", wait="2h")
URGENT = Handoff("urgent", "they describe something that can't wait")


class Agent:
    """Hands every turn off as told, and says what it was given."""

    def __init__(self, *asks):
        self.asks, self.turns, self.made = list(asks), [], []

    async def __call__(self, turn):
        self.turns.append(turn)
        for kind, note in self.asks:
            self.made.append(hand_off(kind, note))
        return [Outbound.text_message(f"re: {turn.text}")]


@pytest.fixture
def world(db):
    def build(*asks, **parts):
        agent = Agent(*asks)
        rt = runtime(db, agent, FakeChannel())
        for name, value in parts.items():
            setattr(rt, name, value)
        return rt, agent

    return build


def conversation(rt):
    with rt.engine.connect() as c:
        return c.scalar(select(rt.t.conversations.c.id))


def held(rt):
    with rt.engine.connect() as c:
        return operator.takeover_of(c, rt.t, conversation(rt))


def said(rt):
    o = rt.t.outbox
    with rt.engine.connect() as c:
        rows = select(o.c.author, o.c.message["text"].astext, o.c.status)
        return [tuple(r) for r in c.execute(rows.order_by(o.c.created_at, o.c.id))]


def time_is_up(rt):
    h, cv = rt.t.operator_holds, rt.t.conversations
    with rt.engine.begin() as c:
        c.execute(update(h).values(until=func.clock_timestamp()))
        c.execute(update(cv).where(cv.c.follow_up_at.is_not(None))
                  .values(follow_up_at=func.clock_timestamp()))  # fmt: skip


async def test_silent_the_reply_stays_and_the_message_waits_for_a_person(world):
    rt, agent = world((UNSURE, "do they deliver?"))
    receive(rt, [msg("a1", "do you deliver?", NOW, sender=ANNA)])
    await rt.work_once()
    hold = held(rt)
    assert (hold.taken_by, hold.handoff, hold.note) == (AGENT, "unsure", "do they deliver?")
    assert timedelta(minutes=9) < hold.until - datetime.now(UTC) <= timedelta(minutes=10)
    assert said(rt) == [("agent", "re: do you deliver?", "superseded")]  # kept, never sent
    await rt.work_once()
    assert len(agent.turns) == 1 and rt.health().ok  # waiting on purpose


async def test_nobody_came_and_the_agent_goes_on_once(world):
    rt, agent = world((UNSURE, "do they deliver?"))
    receive(rt, [msg("a1", "do you deliver?", NOW, sender=ANNA)])
    await rt.work_once()
    time_is_up(rt)
    assert rt.health().ok  # what waited through a hold is not late
    await rt.work_once()
    back = agent.turns[1]
    assert (back.handed_off.name, back.handed_off.note) == ("unsure", "do they deliver?")
    assert back.unsent == ["re: do you deliver?"]  # what she was going to say
    assert agent.made == [True, False]  # asked again for the same message: not handed off
    assert held(rt) is None and said(rt)[-1] == ("agent", "re: do you deliver?", "pending")
    # Another question later is another handoff.
    receive(rt, [msg("a2", "and at night?", NOW, sender=ANNA)])
    await rt.work_once()
    assert agent.turns[2].handed_off is None and held(rt).handoff == "unsure"


async def test_what_arrives_while_it_waits_waits_with_it_and_had_its_time(world):
    rt, agent = world((UNSURE, ""))
    receive(rt, [msg("a1", "do you deliver?", NOW, sender=ANNA)])
    await rt.work_once()
    receive(rt, [msg("a2", "anyone?", NOW + timedelta(seconds=5), sender=ANNA)])
    await rt.work_once()
    assert len(agent.turns) == 1
    time_is_up(rt)
    await rt.work_once()
    assert [m.text for m in agent.turns[1].messages] == ["do you deliver?", "anyone?"]
    assert agent.made[-1] is False


async def test_a_person_answers_and_the_agent_never_does(world):
    rt, agent = world((UNSURE, "do they deliver?"))
    receive(rt, [msg("a1", "do you deliver?", NOW, sender=ANNA)])
    await rt.work_once()
    conv = conversation(rt)
    with rt.engine.begin() as c:
        ada = operator.staff_actor(c, rt.t, "crm:user/7", "Ada")
        operator.send(c, rt, conv, "We do.", ada, taken_by="ada")
    assert (held(rt).taken_by, held(rt).handoff) == ("ada", None)
    time_is_up(rt)
    await rt.work_once()
    assert len(agent.turns) == 1 and said(rt)[-1][:2] == ("staff", "We do.")
    receive(rt, [msg("a2", "and at night?", NOW, sender=ANNA)])
    await rt.work_once()
    assert agent.turns[1].handed_off is None  # answered: not told that nobody came


async def test_not_silent_the_reply_goes_then_the_agent_looks_again(world):
    rt, agent = world((REFUND, "order 42"))
    receive(rt, [msg("a1", "my money back", NOW, sender=ANNA)])
    await rt.work_once()
    assert said(rt) == [("agent", "re: my money back", "pending")]
    await rt.send_once()
    assert held(rt).handoff == "refund"
    await rt.work_once()
    assert len(agent.turns) == 1  # not before the time is up
    time_is_up(rt)
    await rt.work_once()
    again = agent.turns[1]
    assert not again.messages and again.handed_off.note == "order 42"
    assert agent.made == [True, False]
    time_is_up(rt)
    await rt.work_once()
    assert len(agent.turns) == 2  # once


async def test_a_person_wrote_so_the_agent_does_not_look_again(world):
    rt, agent = world((REFUND, "order 42"))
    receive(rt, [msg("a1", "my money back", NOW, sender=ANNA)])
    await rt.work_once()
    with rt.engine.begin() as c:
        ada = operator.staff_actor(c, rt.t, "crm:user/7", "Ada")
        operator.send(c, rt, conversation(rt), "Done.", ada)
    time_is_up(rt)
    await rt.work_once()
    assert len(agent.turns) == 1


async def test_without_a_wait_it_is_theirs_until_given_back(world):
    rt, agent = world((URGENT, "a fall"))
    receive(rt, [msg("a1", "he fell", NOW, sender=ANNA)])
    await rt.work_once()
    assert held(rt).until is None
    receive(rt, [msg("a2", "hello?", NOW, sender=ANNA)])
    await rt.work_once()
    assert len(agent.turns) == 1
    with rt.engine.begin() as c:
        # Anyone on the team takes it without `replace`, and gives it back without writing.
        assert operator.takeover(c, rt.t, conversation(rt), "ada").handoff == "urgent"
    with rt.engine.begin() as c:
        assert operator.handback(c, rt.t, conversation(rt))
    await rt.work_once()
    assert agent.turns[1].handed_off.name == "urgent" and agent.made == [True, False]


async def test_they_write_while_it_is_handed_off_and_the_reply_still_goes(world):
    """A turn that hands off is not superseded: the next one would be told it was done."""
    rt, agent = world((REFUND, ""))

    async def meanwhile(turn):
        receive(rt, [msg("a2", "wait", NOW + timedelta(seconds=1), sender=ANNA)])
        return await agent(turn)

    rt.handler = meanwhile
    receive(rt, [msg("a1", "my money back", NOW, sender=ANNA)])
    await rt.work_once()
    assert said(rt) == [("agent", "re: my money back", "pending")]
    assert held(rt).handoff == "refund"


async def test_a_persons_takeover_while_the_agent_thinks_wins(world):
    rt, agent = world((UNSURE, ""))

    async def taken(turn):
        with rt.engine.begin() as c:
            operator.takeover(c, rt.t, turn.conversation_id, "ada")
        return await agent(turn)

    rt.handler = taken
    receive(rt, [msg("a1", "do you deliver?", NOW, sender=ANNA)])
    await rt.work_once()
    assert (held(rt).taken_by, held(rt).handoff) == ("ada", None) and said(rt) == []


async def test_a_takeover_in_progress_never_deadlocks_with_a_handoff(world):
    """The turn took over its unsent reply (locked until it commits) and hands off, while a person
    is taking the conversation and waits for that row. Neither waits for the other for good."""
    rt, agent = world()
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()  # its reply is still unsent
    agent.asks = [(UNSURE, "")]
    started = asyncio.Event()

    def take():
        with rt.engine.begin() as c:
            operator.takeover(c, rt.t, conversation(rt), "ada")

    async def slow(turn):
        started.taking = asyncio.create_task(asyncio.to_thread(take))
        await asyncio.sleep(0.5)
        return await agent(turn)

    rt.handler = slow
    receive(rt, [msg("a2", "do you deliver?", NOW, sender=ANNA)])
    await asyncio.wait_for(rt.work_once(), 10)
    await asyncio.wait_for(started.taking, 10)
    assert held(rt).taken_by == "ada"


async def test_outside_a_turn_in_the_callers_transaction(world):
    rt, agent = world()
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    conv = conversation(rt)
    with rt.engine.begin() as c:
        assert hand_off(REFUND, "paid twice", conn=c, tables=rt.t, conversation_id=conv)
    assert held(rt).note == "paid twice"
    with rt.engine.begin() as c:
        operator.takeover(c, rt.t, conv, "ada")
        assert not hand_off(URGENT, conn=c, tables=rt.t, conversation_id=conv)  # a person has it
    with pytest.raises(TypeError, match="together"):
        hand_off(REFUND, conversation_id=conv)
    assert current_turn() is None and hand_off(REFUND)  # an eval: nothing happens


async def test_two_in_one_turn_are_one_the_longer(world):
    rt, _ = world((UNSURE, "delivery"), (REFUND, "order 42"), (UNSURE, "delivery"))
    receive(rt, [msg("a1", "two things", NOW, sender=ANNA)])
    await rt.work_once()
    assert (held(rt).handoff, held(rt).note) == ("refund", "delivery · order 42")


async def test_the_teams_phones_hear_it_and_every_message_after_it(world, db):
    engine, t = db
    rt, _ = world((UNSURE, "do they deliver?"))
    rings = notify.when_handed_off(
        engine, t, kind="handoff", url=lambda h: f"/inbox/{h.subject_id}"
    )
    from meydan.bus import Bus
    from meydan.runtime import ingest

    rt.bus = Bus(engine, t, [*ingest.builtin(rt), rings])
    rt.on_receive.append(notify.when_taken_over(t, kind="taken"))
    with engine.begin() as c:
        notify.subscribe(c, t, "ada", endpoint="https://push.example/1", p256dh="p", auth="a")
    await rt.bus_once()
    receive(rt, [msg("a1", "do you deliver?", NOW, sender=ANNA)])
    await rt.work_once()
    for _ in range(3):
        await rt.bus_once()
    receive(rt, [msg("a2", "anyone?", NOW, sender=ANNA)])
    with engine.connect() as c:
        n, d = t.notifications, t.notify_deliveries
        rang = c.execute(
            select(n.c.kind, n.c.payload["notification"]["title"].astext,
                   n.c.payload["notification"]["body"].astext)
            .join(d, d.c.notification_id == n.c.id).order_by(n.c.created_at)
        ).all()  # fmt: skip
    assert [tuple(r) for r in rang] == [
        ("handoff", "unsure", "do they deliver?"),
        ("taken", ANNA, "anyone?"),
    ]


def test_a_handoff_the_agent_chooses_says_when():
    with pytest.raises(ValueError, match="none: \\['refund'\\]"):
        handoff_tool(URGENT, REFUND)
    with pytest.raises(ValueError, match="its own name"):
        handoff_tool(URGENT, URGENT)
    with pytest.raises(ValueError, match="at least one"):
        handoff_tool()
    with pytest.raises(ValueError):
        Handoff("soon", wait="a while")
    with pytest.raises(ValueError):
        Handoff("")
    with pytest.raises(ValueError, match="silent needs a wait"):
        Handoff("quiet for good", silent=True)


def test_the_agent_chooses_from_the_apps_list_and_nothing_else():
    from meydan.agent import _no_context, assert_tool_described, tool

    chooses = handoff_tool(URGENT, Handoff("bargain", "they bargain over a big order", wait="30m"))
    assert_tool_described(chooses)
    built = tool(chooses, _no_context)
    assert built.function_schema.json_schema["properties"]["kind"]["enum"] == ["urgent", "bargain"]
    assert "they bargain over a big order" in built.description
    assert chooses(ToolContext(None), "urgent", "a fall").handed_off


def test_the_agent_is_told_nobody_came():
    from types import SimpleNamespace

    from meydan.agent import handler
    from meydan.handoff import HandedOff

    h = handler(None)
    turn = SimpleNamespace(messages=(), why="handed off: refund", actor_id=None,
                           handed_off=HandedOff("refund", "order 42"))  # fmt: skip
    assert "a person (refund: order 42) and nobody wrote" in h.prompt(turn)
    turn.messages = (msg("a1", "my money back", NOW),)
    turn.why, turn.done = None, ["note_refund"]
    said = h.prompt(turn)
    assert "reply to them now" in said and "(a person had it); not again: note_refund" in said


async def test_outside_a_turn_the_agent_looks_again_when_the_time_is_up(world):
    rt, agent = world()
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    with rt.engine.begin() as c:
        hand_off(REFUND, "paid twice", conn=c, tables=rt.t, conversation_id=conversation(rt))
    await rt.work_once()
    assert len(agent.turns) == 1
    time_is_up(rt)
    await rt.work_once()
    assert not agent.turns[1].messages and agent.turns[1].handed_off.note == "paid twice"


async def test_code_hands_off_before_the_agent_runs(world):
    """The docs' second check for what must not be missed: in the turn handler."""
    rt, agent = world()

    async def handle(turn):
        if "fell" in turn.text:
            hand_off(URGENT, note=turn.text)
            return [Outbound.text_message("A person sees this.")]
        return await agent(turn)

    rt.handler = handle
    receive(rt, [msg("a1", "he fell", NOW, sender=ANNA)])
    await rt.work_once()
    assert agent.turns == [] and held(rt).note == "he fell"
    assert said(rt) == [("agent", "A person sees this.", "pending")]


async def test_what_a_person_gave_back_is_not_handed_to_them_again(world):
    """Live, 2026-12-19: a person took it, wrote, the customer wrote again, and the person gave it
    back for the agent to answer. Eight seconds later the agent handed it off again, silently."""
    rt, agent = world((UNSURE, "how often is it?"))
    receive(rt, [msg("a1", "how often is it?", NOW, sender=ANNA)])
    await rt.work_once()
    conv = conversation(rt)
    with rt.engine.begin() as c:
        operator.takeover(c, rt.t, conv, "ada")
    with rt.engine.begin() as c:
        ada = operator.staff_actor(c, rt.t, "crm:user/7", "Ada")
        operator.send(c, rt, conv, "Of course.", ada, taken_by="ada")
    receive(rt, [msg("a2", "what does it cost?", datetime.now(UTC), sender=ANNA)])
    await rt.work_once()
    assert len(agent.turns) == 1  # Ada has it
    with rt.engine.begin() as c:
        operator.handback(c, rt.t, conv)
    await rt.work_once()
    assert agent.made == [True, False]
    assert held(rt) is None and said(rt)[-1] == ("agent", "re: what does it cost?", "pending")


async def test_what_waited_may_still_need_a_person_for_good(world):
    rt, agent = world((UNSURE, ""))
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    time_is_up(rt)
    agent.asks = [(URGENT, "a fall")]
    await rt.work_once()
    assert (held(rt).handoff, held(rt).until) == ("urgent", None)

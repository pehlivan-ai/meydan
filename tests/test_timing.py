"""meydan.timing: send or wait after each message, the person's and the agent's own, through the
runtime's hold and follow-up."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import pytest
from conftest import FakeChannel, msg, receive
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from meydan.channels.base import Outbound
from meydan.observe import acted
from meydan.rules import DEFAULT
from meydan.runtime import Runtime, RuntimeConfig, Turn, follow_up
from meydan.timing import (
    NEWER,
    Kind,
    Line,
    Moment,
    Send,
    Timing,
    describe,
    duration,
    follow_up_after,
    kinds,
    no_answer,
    reply_after,
)

# Messages written now: the reply window runs from when they wrote (meydan.runtime.reach).
NOW = datetime.now(UTC)

# The tests' ways to wait: docs/timing.md's example and a no_answer.
WAITS = [
    reply_after("opening", "30s", "only a greeting"),
    reply_after("fixing", "20s", "a typo"),
    reply_after("in_pieces", "2m", "in pieces"),
    follow_up_after("their_move", "1h", "the next step is theirs"),
    follow_up_after("named_time", "1h", "they named a time"),
    no_answer("nothing", "a thanks"),
]
DECISION = Timing("test", WAITS).decision

turns: list[Turn] = []


async def echo(turn: Turn):
    turns.append(turn)
    if not turn.messages:
        return [Outbound.text_message(f"following up: {turn.why}")]
    return [Outbound.text_message(f"got: {turn.text}")]


def send(reason="done"):
    return DECISION(reason=reason, next=Send(action="send"))


def wait(kind, reason="", until=None):
    return DECISION.model_validate(
        {"reason": reason, "next": {"action": "wait", "kind": kind, "until": until}}
    )


def by_last_line(asked: list[Moment] | None = None):
    async def decide(moment: Moment, decision):
        if asked is not None:
            asked.append(moment)
        last = moment.lines[-1]
        if last.who == "agent":
            return wait("their_move", "we offered a slot") if "?" in last.text else wait("nothing")
        if last.text.endswith("?"):
            return send("a question")
        if last.text == "thanks":
            return wait("nothing", "a thanks")
        if last.text == "I'll look tonight":
            # The next 20:00: this test also runs in the evening, when today's has passed.
            tonight = moment.now.replace(hour=20, minute=0)
            late = tonight <= moment.now + timedelta(minutes=1)
            return wait("named_time", "they named a time", tonight + timedelta(days=late))
        return wait("in_pieces", "mid-sentence")

    return decide


def setup(db, decide, rules=None, **options) -> Runtime:
    turns.clear()
    engine, tables = db
    timed = Timing(decide, WAITS, timeout_s=0.5, tz="Europe/Istanbul", **options)
    cfg = RuntimeConfig(debounce_s=0, chars_per_second=1e9, presence="instant", retry_wait_s=0)
    return Runtime(engine, tables, FakeChannel(), echo, cfg, rules=rules, timing=timed)


async def step(rt) -> None:
    for _ in range(3):
        await rt.bus_once()
        await rt.work_once()
        while await rt.send_once():
            pass


def sent(rt) -> list[str]:
    return [text for _, _, text in rt.channel.sent]


def conversation(rt):
    cv = rt.t.conversations
    with rt.engine.connect() as c:
        return c.execute(select(cv.c.id, cv.c.follow_up_at, cv.c.follow_up_why)).one()


def wipe(rt) -> None:
    """A clean slate for the next round in one test."""
    with rt.engine.begin() as c:
        for table in reversed(rt.t.inbox.metadata.sorted_tables):
            c.execute(table.delete())


def time_passes(rt, seconds: float) -> None:
    """Time passes, as far as the system can tell: what came arrived that much earlier, and what
    waits on the bus is due. Time moves only when a test says so, never with the machine's speed
    (pytest's own "flaky tests": a test relying on uncontrolled state, here the wall clock)."""
    i, d = rt.t.inbox, rt.t.event_deliveries
    with rt.engine.begin() as c:
        c.execute(update(i).values(received_at=i.c.received_at - timedelta(seconds=seconds)))
        c.execute(update(d).where(d.c.status == "pending")
                  .values(next_at=func.clock_timestamp() - timedelta(seconds=1)))  # fmt: skip


def due_now(rt) -> None:
    cv = rt.t.conversations
    with rt.engine.begin() as c:
        c.execute(update(cv).values(follow_up_at=datetime.now(ZoneInfo("UTC")) - timedelta(1)))


async def test_a_fragment_waits_and_the_question_after_it_is_answered_with_both(db):
    rt = setup(db, by_last_line())
    receive(rt, [msg("w1", "so about saturday", NOW)])
    await step(rt)
    assert sent(rt) == []
    receive(rt, [msg("w2", "is court 5 free?", NOW + timedelta(seconds=4))])
    await step(rt)
    assert sent(rt)[0] == "got: so about saturday\nis court 5 free?"
    assert turns[0].why == "send: a question"
    i = rt.t.inbox
    with rt.engine.connect() as c:
        first = c.execute(select(i.c.received_at, i.c.reply_after).where(i.c.message_id == "w1"))
        received_at, after = first.one()
    assert after - received_at == timedelta(minutes=2)  # in_pieces


async def test_nothing_to_answer_opens_no_turn(db):
    rt = setup(db, by_last_line())
    receive(rt, [msg("w1", "thanks", NOW)])
    await step(rt)
    assert sent(rt) == [] and turns == []


async def test_after_the_agent_wrote_only_a_kind_whose_next_step_is_theirs_looks_again(db):
    async def still_writing(moment: Moment, decision):
        if moment.lines[-1].who == "agent":
            return wait("opening", "a greeting")  # a "still writing" kind: no follow-up here
        return send("a question")

    rt = setup(db, still_writing)
    receive(rt, [msg("w1", "court 5?", NOW)])
    await step(rt)
    assert sent(rt) == ["got: court 5?"]
    _, at, why = conversation(rt)
    assert at is None and why is None


async def test_when_the_next_step_is_theirs_the_agent_answers_now_and_looks_again_then(db):
    rt = setup(db, by_last_line())
    receive(rt, [msg("w1", "I'll look tonight", NOW)])
    await step(rt)
    assert sent(rt) == ["got: I'll look tonight"]  # "ok": now, not tonight
    assert turns[0].why.startswith("send (named_time): ")
    _, at, why = conversation(rt)  # kept after our reply: their message chose it
    assert why == "follow up (named_time): they named a time"
    local = at.astimezone(ZoneInfo("Europe/Istanbul"))
    assert (local.hour, local.minute) == (20, 0) or at - turns[0].messages[0].sent_at < timedelta(
        days=1
    )  # past 20:00 already: now, at the least


async def test_after_our_reply_a_follow_up_runs_if_they_do_not_answer_once(db):
    rt = setup(db, by_last_line())
    receive(rt, [msg("w1", "any court free on saturday?", NOW)])
    await step(rt)  # answered; our reply has a "?"
    turns.clear()

    async def offer(turn):
        return [Outbound.text_message("Court 5 at 10, shall I book it?")]

    rt.handler = offer
    receive(rt, [msg("w2", "which one?", NOW + timedelta(seconds=5))])
    await step(rt)
    _, at, why = conversation(rt)
    assert at is not None and why == "follow up (their_move): we offered a slot"
    rt.handler = echo
    due_now(rt)
    await step(rt)
    assert turns[-1].messages == () and turns[-1].why == why
    assert sent(rt)[-1] == f"following up: {why}"
    assert conversation(rt).follow_up_at is None  # one follow-up in a row, by default


async def test_a_message_before_the_follow_up_drops_it(db):
    rt = setup(db, by_last_line())

    async def offer(turn):
        return [Outbound.text_message("Shall I book it?")]

    rt.handler = offer
    receive(rt, [msg("w1", "court 5?", NOW)])
    await step(rt)
    assert conversation(rt).follow_up_at is not None
    receive(rt, [msg("w2", "so", NOW + timedelta(seconds=30))])
    assert conversation(rt).follow_up_at is None


async def test_a_message_during_a_follow_up_takes_over_even_after_it_acted(db):
    rt = setup(db, by_last_line())
    told = []

    async def offer(turn):
        return [Outbound.text_message("Shall I book it?")]

    rt.handler = offer
    receive(rt, [msg("w1", "court 5?", NOW)])
    await step(rt)

    async def follow_up_then_answer(turn):
        if not turn.messages:
            receive(rt, [msg("w2", "is 6 free?", NOW + timedelta(minutes=5))])
            acted("hold_court")
            return [Outbound.text_message("I kept court 5 for you.")]
        told.append((list(turn.done), list(turn.unsent)))
        return [Outbound.text_message(f"got: {turn.text}")]

    rt.handler = follow_up_then_answer
    due_now(rt)
    await rt.work_once()
    tu = rt.t.turns
    with rt.engine.connect() as c:
        last = c.scalars(select(tu.c.status).order_by(tu.c.started_at.desc())).first()
    assert last == "superseded" and "I kept court 5 for you." not in sent(rt)
    await step(rt)  # their message's turn: told what the follow-up did and was going to say
    assert told == [(["hold_court"], ["I kept court 5 for you."])]
    assert sent(rt)[-1] == "got: is 6 free?"


async def test_a_failing_or_late_decider_answers_now_and_sets_no_follow_up(db, caplog):
    async def broken(moment, decision):
        raise RuntimeError("model down")

    async def late(moment, decision):
        await asyncio.sleep(5)

    for decide in (broken, late):
        rt = setup(db, decide)

        async def offer(turn):
            return [Outbound.text_message("Shall I book it?")]

        rt.handler = offer
        receive(rt, [msg(f"w-{decide.__name__}", "so", NOW)])
        await step(rt)
        assert sent(rt) == ["Shall I book it?"]
        assert conversation(rt).follow_up_at is None
        wipe(rt)
    assert "falling back" in caplog.text


async def test_a_channel_whose_messages_are_whole_is_not_asked(db):
    asked: list[Moment] = []
    rt = setup(db, by_last_line(asked), rules=DEFAULT.but(whatsapp={"in_pieces": False}))
    receive(rt, [msg("w1", "so", NOW)])
    await rt.bus_once()
    await rt.work_once()
    assert asked == [] and turns[0].why == "whole"


async def test_the_decision_carries_its_times_and_is_checked():
    assert Timing("test", WAITS).kinds == {
        "opening": Kind(timedelta(seconds=30), follow_up=False),
        "fixing": Kind(timedelta(seconds=20), follow_up=False),
        "in_pieces": Kind(timedelta(minutes=2), follow_up=False),
        "their_move": Kind(timedelta(hours=1), follow_up=True),
        "named_time": Kind(timedelta(hours=1), follow_up=True),
        "nothing": Kind(None, follow_up=False),
    }
    schema = DECISION.model_json_schema()
    assert list(schema["properties"]) == ["reason", "next"]  # the reason is written first
    options = schema["$defs"]["Wait"]["properties"]["kind"]["anyOf"]
    assert {"const": "fixing", "reply_after": "20s", "description": "a typo"}.items() <= options[
        1
    ].items()
    assert duration("1h30m") == timedelta(minutes=90)
    with pytest.raises(ValueError, match="not a reply_after"):
        duration("2 minutes")

    class Bare(BaseModel):
        action: Literal["wait"]
        kind: Literal["soon"]

    class NoTimes(BaseModel):
        reason: str
        next: Send | Bare = Field(discriminator="action")

    with pytest.raises(ValueError, match="'soon' needs one of reply_after, follow_up_after"):
        kinds(NoTimes)

    class Mine(BaseModel):
        action: Literal["wait"]
        kind: Annotated[
            Literal["soon"], Field(description="soon", json_schema_extra={"reply_after": "5m"})
        ]

    class MyDecision(BaseModel):
        reason: str
        next: Send | Mine = Field(discriminator="action")

    assert kinds(MyDecision) == {"soon": Kind(timedelta(minutes=5), follow_up=False)}


async def test_the_model_reads_the_lines_whose_they_are_and_the_time():
    now = datetime(2026, 12, 2, 18, 30, tzinfo=ZoneInfo("Europe/Istanbul"))
    m = Moment((Line("person", "court 5?", 0.0), Line("agent", "Shall I book it?", 4.0)),
               "whatsapp", now)  # fmt: skip
    text = describe(m)
    assert "Now: Wednesday 2026-12-02 18:30 +0300" in text
    assert "- (+4.0s) agent: 'Shall I book it?'" in text
    assert m.last_from == "agent"


async def test_there_is_no_default_and_one_knob_scales_every_wait():
    for nothing in (None, []):
        with pytest.raises(TypeError, match="ways to wait"):
            Timing("test", nothing)  # the app says which ways it waits
    t = Timing("test", WAITS)  # a model's name: its decider is made from it
    assert callable(t.decide) and t.kinds["opening"].after == timedelta(seconds=30)
    patient = Timing("test", WAITS, patience="patient")
    assert patient.kinds["in_pieces"].after == timedelta(minutes=4)
    assert patient.kinds["their_move"].after == timedelta(hours=2)
    assert Timing("test", WAITS, patience="quick").kinds["fixing"].after == timedelta(seconds=10)
    assert patient.kinds["nothing"].after is None
    with pytest.raises(ValueError, match="patience"):
        Timing("test", WAITS, patience="eager")  # type: ignore[arg-type]


async def test_an_app_writes_its_own_ways_to_wait_in_plain_words():
    mine = Timing("test", [
        reply_after("pieces", "90s", "they are still writing"),
        follow_up_after("asked", "3h", "we asked them something"),
    ] + [no_answer("done", "the conversation is over")])  # fmt: skip
    assert mine.kinds == {
        "pieces": Kind(timedelta(seconds=90), follow_up=False),
        "asked": Kind(timedelta(hours=3), follow_up=True),
        "done": Kind(None, follow_up=False),
    }
    d = mine.decision
    assert d.model_validate({"reason": "x", "next": {"action": "wait", "kind": "asked"}})
    with pytest.raises(ValueError):  # the model can only choose what the app declared
        d.model_validate({"reason": "x", "next": {"action": "wait", "kind": "opening"}})
    assert "fixing" not in Timing("test", [w for w in WAITS if w.name != "fixing"]).kinds
    with pytest.raises(ValueError, match="not a reply_after"):
        Timing("test", [reply_after("soon", "later", "x")])
    with pytest.raises(ValueError, match="its own name"):
        Timing("test", [no_answer("x", "a"), no_answer("x", "b")])


async def test_operations_set_it_from_the_environment(monkeypatch):
    for name in ("TIMING", "TIMING_PATIENCE", "TIMING_FOLLOW_UPS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir("/")  # no .env here
    t = Timing.from_env("test", WAITS, timeout_s=3)
    assert (t.patience, t.follow_ups, t.timeout_s) == ("normal", 1, 3)
    t = Timing.from_env("test", WAITS, follow_ups=0, patience="quick")  # unset: the app's stands
    assert (t.patience, t.follow_ups) == ("quick", 0)
    monkeypatch.setenv("TIMING", "off")
    assert Timing.from_env("test", WAITS) is None
    monkeypatch.setenv("TIMING", "on")
    monkeypatch.setenv("TIMING_PATIENCE", "patient")
    monkeypatch.setenv("TIMING_FOLLOW_UPS", "0")
    t = Timing.from_env("test", WAITS, follow_ups=3)  # what operations set comes first
    assert (t.patience, t.follow_ups) == ("patient", 0)


async def test_without_follow_ups_a_time_they_name_is_answered_and_never_looked_at_again(db):
    rt = setup(db, by_last_line(), follow_ups=0)
    receive(rt, [msg("w1", "I'll look tonight", NOW)])
    await step(rt)
    assert sent(rt) == ["got: I'll look tonight"]
    assert conversation(rt).follow_up_at is None


async def test_a_quiet_look_sends_nothing_and_sets_the_next_look_it_asked_for(db):
    """meydan.agent.Quiet: a follow-up turn that sends nothing and says when to look again keeps
    the conversation's follow-up at that time instead of dropping it."""
    from meydan.observe.context import current_turn  # noqa: PLC0415

    rt = setup(db, by_last_line())
    receive(rt, [msg("w1", "any court free on saturday?", NOW)])
    await step(rt)
    later = datetime.now(ZoneInfo("UTC")) + timedelta(hours=2)

    async def quiet(turn):
        current_turn().look_again = (later, "looking again (quiet before: they'll think)")
        current_turn().quiet = "they'll think"
        return []

    before = len(sent(rt))
    rt.handler = quiet
    with rt.engine.begin() as c:
        follow_up(c, rt.t, conversation(rt).id, datetime.now(ZoneInfo("UTC")), "we offered")
    await step(rt)
    _, at, why = conversation(rt)
    assert len(sent(rt)) == before and at == later and why.startswith("looking again")
    ev = rt.t.events
    with rt.engine.connect() as c:
        [data] = c.scalars(select(ev.c.data).where(ev.c.kind == "turn.quiet")).all()
    assert data["why"] == "they'll think" and data["next"] == later.isoformat()


async def test_a_burst_is_decided_once_for_its_newest_message_after_it_settles(db):
    """ "selam doktorlar için" "ne" "var" in a second: no decision while it may go on; then one,
    for the newest, which sees all three; the older ones join it (no model call each)."""
    asked: list[Moment] = []
    # Far longer than any step takes: it settles when the test says time passed, not when a slow
    # runner happens to take 0.4 s (it did, on CI, 2026-12-17 and 2026-12-18).
    rt = setup(db, by_last_line(asked), settle_s=60)
    t0 = datetime.now(ZoneInfo("UTC"))
    receive(rt, [msg("b1", "selam doktorlar için", t0), msg("b2", "ne", t0),
                 msg("b3", "var?", t0)])  # fmt: skip
    await step(rt)
    assert asked == [] and sent(rt) == []  # not settled yet
    time_passes(rt, 61)
    await step(rt)
    theirs = [m for m in asked if m.lines[-1].who == "person"]  # (after it: our reply's)
    assert len(theirs) == 1 and [x.text for x in theirs[0].lines][-3:] == [
        "selam doktorlar için",
        "ne",
        "var?",
    ]
    i = rt.t.inbox
    with rt.engine.connect() as c:
        holds = dict(c.execute(select(i.c.text, i.c.hold_reason)).all())
    assert holds["selam doktorlar için"] == holds["ne"] == NEWER
    assert holds["var?"].startswith("send")
    assert len(sent(rt)) == 1  # one answer to the whole thought


def test_the_apps_notes_follow_the_deciders_instructions():
    """An app says what its people's language does ("için" may end a Turkish sentence)."""
    seen = {}

    def model(messages, info):
        seen["instructions"] = info.instructions
        raise RuntimeError("enough")

    from pydantic_ai.models.function import FunctionModel  # noqa: PLC0415

    timed = Timing(FunctionModel(model), WAITS, notes="Turkish: a sentence may end with için.")
    with pytest.raises(RuntimeError):
        asyncio.run(timed.decide(Moment((), "whatsapp", datetime.now(UTC), timedelta(0)),
                                 timed.decision))  # fmt: skip
    assert seen["instructions"].endswith("Turkish: a sentence may end with için.")


async def test_a_message_that_comes_while_deciding_takes_the_decision_over(db):
    """The decision for "naptın abi" is on its way when "keyifler nasıl" comes: it is not
    written; the older one joins the newer, whose own decision counts."""
    rt = None

    async def decide(moment: Moment, decision):
        if moment.lines[-1].text == "naptın abi":
            receive(rt, [msg("r2", "keyifler nasıl?", datetime.now(UTC))])
        return send("whole")

    rt = setup(db, decide)
    receive(rt, [msg("r1", "naptın abi", datetime.now(UTC))])
    await step(rt)
    i = rt.t.inbox
    with rt.engine.connect() as c:
        holds = dict(c.execute(select(i.c.text, i.c.hold_reason)).all())
    assert holds["naptın abi"] == NEWER and holds["keyifler nasıl?"].startswith("send")


async def test_a_follow_up_decided_while_they_answer_is_not_written(db):
    """Dev sim, 2026-12-03: after our question, the decision to look again in an hour was still
    on its way when they answered; written after their answer, it outlived the next reply. A
    follow-up belongs to the newest line: one decided from an older moment is not written."""
    rt = None

    async def decide(moment: Moment, decision):
        last = moment.lines[-1]
        if last.who == "agent" and last.text.startswith("Court 5"):
            receive(rt, [msg("a2", "yes please", datetime.now(UTC))])  # they answer meanwhile
            return wait("their_move", "we offered a slot")
        if last.who == "agent":
            return send("nothing more")  # after our answer to "yes please": no follow-up
        return send("a whole thought")

    rt = setup(db, decide)

    async def offer(turn):
        if turn.text == "any court?":
            return [Outbound.text_message("Court 5 at 10, shall I book it?")]
        return [Outbound.text_message("Booked.")]

    rt.handler = offer
    receive(rt, [msg("a1", "any court?", datetime.now(UTC))])
    await step(rt)
    await step(rt)
    assert sent(rt)[-1] == "Booked."
    assert conversation(rt).follow_up_at is None  # the hour after "shall I book it?" is gone


async def test_what_a_reply_could_not_send_is_told_to_the_next_turn(db):
    """Dev sim, 2026-12-02: the pay card resolved to nothing and was left out; the agent said
    it was in the chat. The next turn is told what the last reply could not send."""
    from meydan.observe.context import current_turn  # noqa: PLC0415

    rt = setup(db, by_last_line())

    async def card_left_out(turn):
        turns.append(turn)
        if turn.text == "send the card?":
            current_turn().left_out.append("pay_link")
        return [Outbound.text_message("Here it is.")]

    rt.handler = card_left_out
    receive(rt, [msg("l1", "send the card?", NOW)])
    await step(rt)
    receive(rt, [msg("l2", "where is it?", NOW + timedelta(seconds=30))])
    await step(rt)
    assert tuple(turns[0].left_out) == () and tuple(turns[-1].left_out) == ("pay_link",)

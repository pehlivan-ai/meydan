"""The Pydantic AI adapter: a meydan tool as an agent's tool, a transcript as its history.
No model is called: Pydantic AI's test model calls every tool once."""

import asyncio
import threading
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel

from meydan.agent import LOOK_AGAIN_MIN, Quiet, as_tool, handler, history
from meydan.channels.base import Address, Inbound, Outbound
from meydan.clock import TR, Clock
from meydan.observe import TurnContext, turn_scope
from meydan.reply import Reply
from meydan.runtime import Turn
from meydan.runtime.conversation import Said
from meydan.tools import ToolContext, ToolError, reads

ACTOR = uuid.uuid4()
T0 = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)


def said(direction: str, text: str) -> Said:
    return Said(T0, direction, None, text)


def join_list(ctx: ToolContext, day: str, guests: int = 1) -> dict:
    """Put the person on the list for a day."""
    if guests > 4:
        raise ToolError("at most four guests")
    ctx.session.append((ctx.actor_id, day, guests))
    return {"joined": day}


def run_with(**call_args):
    """An agent with the tool, run once by the test model, which calls it with `call_args`."""
    calls, closed = [], []

    @contextmanager
    def context(run_ctx):
        try:
            yield ToolContext(actor_id=run_ctx.deps, session=calls)
        finally:
            closed.append(True)

    tool = as_tool(join_list, context)
    agent = Agent(TestModel(), deps_type=uuid.UUID, tools=[tool])
    return agent, tool, calls, closed


async def test_the_person_comes_from_the_context_never_from_the_model():
    agent, tool, calls, closed = run_with()
    await agent.run("put me down for friday", deps=ACTOR)
    [(actor, _day, guests)] = calls
    assert actor == ACTOR and guests == 1  # the test model filled `day`; the default held
    assert closed == [True]  # the context was closed after the call
    assert (tool.__name__, tool.__doc__) == ("join_list", "Put the person on the list for a day.")


async def test_a_business_rule_failure_is_a_result_the_model_can_explain():
    @contextmanager
    def context(run_ctx):
        yield ToolContext(actor_id=ACTOR, session=[])

    tool = as_tool(join_list, context)
    assert tool(None, day="2026-11-13", guests=9) == {"error": "at most four guests"}
    assert tool(None, day="2026-11-13") == {"joined": "2026-11-13"}


async def test_a_tool_that_returns_marks_its_turn_as_acted_unless_it_only_reads():
    @contextmanager
    def context(run_ctx):
        yield ToolContext(actor_id=ACTOR, session=[])

    @reads
    def free_days(ctx: ToolContext) -> list[str]:
        """The days with room left."""
        return ["2026-11-13"]

    for fn, kwargs, acted in [
        (free_days, {}, False),
        (join_list, {"day": "2026-11-13", "guests": 9}, False),  # refused: nothing changed
        (join_list, {"day": "2026-11-13"}, True),
    ]:
        ctx = TurnContext(uuid.uuid4(), uuid.uuid4(), ACTOR)
        with turn_scope(ctx):
            as_tool(fn, context)(None, **kwargs)
        assert ctx.acted is acted, fn.__name__


async def test_a_tool_must_take_a_context():
    with pytest.raises(TypeError, match="takes no ToolContext"):
        as_tool(lambda: None, None)


async def test_history_merges_each_sides_lines_and_starts_with_the_person():
    lines = [
        said("out", "a reminder we sent first"),  # dropped: a history starts with the person
        said("in", "selam"),
        said("in", "yarın müsait misiniz"),
        said("out", "Merhaba!"),
        said("out", ""),  # a template with no text: skipped
        said("out", "Hangi hizmet için?"),
        said("in", "manikür"),
    ]
    request, response, last = history(lines)
    assert isinstance(request, ModelRequest) and isinstance(response, ModelResponse)
    assert request.parts[0].content == "selam\nyarın müsait misiniz"
    assert response.parts[0].content == "Merhaba!\nHangi hizmet için?"
    assert last.parts[0].content == "manikür"
    assert history([]) == []


def a_turn(text: str) -> Turn:
    sender = Address("tel", "+10000000001")
    message = Inbound("whatsapp", "m1", Address("wa-pnid", "1"), sender, T0, "text", text)
    return Turn(uuid.uuid4(), "whatsapp", "1", sender, uuid.uuid4(), ACTOR, None, [message])


def answers(*bubbles: str) -> FunctionModel:
    """A model that answers with these bubbles, and keeps what it was given."""

    def model(messages, info):
        answers.seen = {
            "instructions": info.instructions or "",
            "prompt": messages[-1].parts[0].content,
        }
        [output] = info.output_tools
        return ModelResponse(parts=[ToolCallPart(output.name, {"bubbles": list(bubbles)})])

    return FunctionModel(model)


async def test_a_handler_runs_the_agent_and_sends_its_bubbles_with_the_time_at_the_end():
    clock = Clock("Europe/Istanbul", TR, source=lambda: T0)
    agent = Agent(answers("Merhaba!", "Buyurun."), output_type=Reply, instructions="Be kind.")
    reply = handler(agent, clock=clock, now=lambda turn: ["Open today: yes"])
    out = await reply(a_turn("selam"))
    assert [m.text for m in out] == ["Merhaba!", "Buyurun."]
    assert answers.seen["prompt"] == (
        "selam\n\n(Now (Europe/Istanbul): 11 Kasım Çarşamba 15:00\nOpen today: yes)"
    )
    assert "15:00" not in answers.seen["instructions"]  # what changes stays out of them


async def test_a_handler_gives_up_on_a_turn_that_takes_too_long():
    async def slow(messages, info):
        await asyncio.sleep(1)

    agent = Agent(FunctionModel(slow), output_type=Reply)
    with pytest.raises(TimeoutError):
        await handler(agent, timeout_s=0.05)(a_turn("selam"))


async def test_an_app_says_what_a_reply_sends_and_what_the_tools_are_given():
    agent = Agent(answers("Tamam."), output_type=Reply, deps_type=str)
    pin = Outbound.location_message(41.0, 29.0, place="Salon")
    reply = handler(
        agent, deps=lambda turn: "deps", messages=lambda out, turn: [*out.outbound(), pin]
    )
    out = await reply(a_turn("nerede"))
    assert [m.kind for m in out] == ["text", "location"]
    assert reply.prompt(a_turn("")) == "(a message with no text: a photo, a voice note)"


async def test_an_app_says_what_the_model_reads_of_a_message_that_is_not_text():
    agent = Agent(answers("Gördüm."), output_type=Reply)
    reply = handler(agent, said=lambda turn: f"[Contact card: {turn.text}]")
    await reply(a_turn("Ece"))
    assert answers.seen["prompt"] == "[Contact card: Ece]"


async def test_the_apps_hooks_run_off_the_event_loop():
    """`now` and `messages` may read the app's database: they never run on the event loop."""
    main = threading.get_ident()
    seen = {}

    def now(turn):
        seen["now"] = threading.get_ident()
        return []

    def messages(out, turn):
        seen["messages"] = threading.get_ident()
        return out.outbound()

    agent = Agent(answers("Tamam."), output_type=Reply)
    await handler(agent, now=now, messages=messages)(a_turn("selam"))
    assert seen["now"] != main
    assert seen["messages"] != main


async def test_the_model_is_told_why_a_turn_runs_when_something_chose_its_time():
    reply = handler(Agent(answers("Hello"), output_type=Reply))
    looking = replace(a_turn("x"), messages=(), why="follow up (their_move): we offered a slot")
    assert reply.prompt(looking).startswith(
        "(No new message from them: you are looking at the conversation again on your own. "
        "follow up (their_move): we offered a slot When they still have a step to take"
    )
    held = replace(a_turn("and"), why="in_pieces, until 19:42: mid-sentence")
    assert reply.prompt(held) == (
        "and\n\n(You waited for more before answering: in_pieces, until 19:42: mid-sentence)"
    )
    assert reply.prompt(replace(a_turn("court 5?"), why="send: a question")) == "court 5?"


async def test_looking_again_on_its_own_it_may_stay_quiet_and_say_when_to_look_again():
    """Only with no new message from them (a follow-up): Quiet sends nothing; its look_again goes
    on the turn, no sooner than LOOK_AGAIN_MIN. A turn answering a message never gets Quiet."""
    offered: list[list[str]] = []

    def model(messages, info):
        offered.append([o.name for o in info.output_tools])
        quiet = next((o for o in info.output_tools if "Quiet" in o.name), None)
        if quiet is None:
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, {"bubbles": ["hi"]})]
            )
        args = {"why": "they said they'd think", "look_again": "1m"}
        return ModelResponse(parts=[ToolCallPart(quiet.name, args)])

    reply = handler(Agent(FunctionModel(model), output_type=Reply))
    assert [m.text for m in await reply(a_turn("selam"))] == ["hi"]
    assert not any("Quiet" in n for n in offered[-1])
    ctx = TurnContext(uuid.uuid4(), uuid.uuid4(), ACTOR)
    with turn_scope(ctx):
        out = await reply(replace(a_turn("x"), messages=(), why="follow up: we offered"))
    assert out == [] and any("Quiet" in n for n in offered[-1])
    at, why = ctx.look_again
    assert at - datetime.now(UTC) > LOOK_AGAIN_MIN - timedelta(seconds=5)
    assert "they said they'd think" in why and ctx.quiet == "they said they'd think"
    assert Quiet(why="x").look_again is None


async def test_what_a_tool_says_the_reply_must_carry_is_added_when_the_model_leaves_it_out():
    """A form's next question (a tool's `owe`): the model said "Great, let's start" and nothing
    more (dev sim, 2026-12-03): meydan adds the question and names it in `filled`. A reply that
    says it already (any case, punctuation) gets nothing more; `said` decides when given."""
    from meydan.agent import owe  # noqa: PLC0415

    question = Outbound.text_message("What name shall we register you under?")
    for bubbles, added in ((["Great, let's start."], True),
                           (["Great. what name shall we register you under"], False)):  # fmt: skip
        ctx = TurnContext(uuid.uuid4(), uuid.uuid4(), ACTOR)
        with turn_scope(ctx):
            owe("form:full_name", Outbound.text_message("An older question?"))
            owe("form:full_name", question)  # the newest replaces it
            out = await handler(Agent(answers(*bubbles), output_type=Reply))(a_turn("yes"))
        assert (out[-1].text == question.text) is added
        assert ctx.filled == (["form:full_name"] if added else [])
    ctx = TurnContext(uuid.uuid4(), uuid.uuid4(), ACTOR)
    with turn_scope(ctx):
        owe("form:full_name", question, said=lambda text: "?" in text)
        out = await handler(Agent(answers("Your name, please?"), output_type=Reply))(a_turn("x"))
    assert [m.text for m in out] == ["Your name, please?"] and ctx.filled == []
    owe("outside", question)  # no turn: nothing, no error


def test_the_model_is_told_what_its_last_reply_could_not_send():
    reply = handler(Agent(answers("ok"), output_type=Reply))
    told = reply.prompt(replace(a_turn("where is the card?"), left_out=("pay_link",)))
    assert "could not be sent and never reached them: pay_link" in told

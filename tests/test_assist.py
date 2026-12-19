"""The agent drafts beside a person on the team (meydan.assist): nothing goes, nothing is done."""

from datetime import UTC, datetime

import pytest
from conftest import FakeChannel, msg, receive, runtime
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import func, select

from meydan import operator
from meydan.agent import handler, tool
from meydan.assist import Assist, Edited, Editor, apply
from meydan.channels.base import Outbound
from meydan.observe import current_turn
from meydan.reply import Reply
from meydan.tools import ToolContext, reads

NOW = datetime.now(UTC)
ANNA = "+15550006001"


async def test_a_draft_reads_does_not_act_and_is_not_sent(db):
    engine, t = db
    booked, seen = [], []

    def book(ctx: ToolContext, day: str) -> dict:
        """Book a day.

        Args:
            day: Which day.
        """
        booked.append(day)
        return {"booked": True}

    @reads
    def price(ctx: ToolContext) -> dict:
        """The price."""
        return {"price": 50}

    from contextlib import nullcontext

    def context(ctx):
        return nullcontext(ToolContext(None))

    def model(messages, info):
        [output] = info.output_tools
        back = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if not back:
            seen.append(str(messages[-1].parts[-1].content))
            return ModelResponse(parts=[ToolCallPart("price", {}),
                                        ToolCallPart("book", {"day": "tuesday"})])  # fmt: skip
        seen.append([p.content for p in back])
        return ModelResponse(parts=[ToolCallPart(output.name, {"bubbles": ["It is 50."]})])

    agent = Agent(FunctionModel(model), output_type=Reply,
                  tools=[tool(price, context), tool(book, context)])  # fmt: skip
    rt = runtime(db, handler(agent, engine=engine, tables=t), FakeChannel())
    receive(rt, [msg("a1", "what does it cost?", NOW, sender=ANNA)])
    with engine.begin() as c:
        conv = c.scalar(select(t.conversations.c.id))
        operator.takeover(c, t, conv, "ada")
    assist = Assist(rt)
    d = await assist.draft(conv)
    assert [m.text for m in d.messages] == ["It is 50."]
    assert d.proposed == [("book", {"day": "tuesday"})] and booked == []
    assert "what does it cost?" in seen[0] and "drafting for a person on the team" in seen[0]
    assert seen[1][0] == {"price": 50} and "Not done" in seen[1][1]["error"]

    d2 = await assist.revise(conv, d.messages, "warmer", theirs={0})
    assert "(theirs) It is 50." in seen[2] and "said of it: warmer" in seen[2]
    with engine.connect() as c:  # nothing queued, and their message still waits
        assert c.scalar(select(func.count()).select_from(t.outbox)) == 0
        assert c.scalar(select(t.inbox.c.processed_at)) is None

    with engine.begin() as c:
        ada = operator.staff_actor(c, t, "crm:user/7", "Ada")
        operator.send(c, rt, conv, "", ada, messages=d2.messages)
    while await rt.send_once():
        pass
    assert [x[2] for x in rt.channel.sent] == ["It is 50."]
    d3 = await assist.draft(conv)  # everything is answered: a draft of what could come next
    assert d3 is not None and "everything they wrote was answered" in seen[-2]
    assert d3.answers == d.answers


async def test_nobody_wrote_there_is_nothing_to_draft(db):
    import uuid

    async def echo(turn):
        return []

    assert await Assist(runtime(db, echo)).draft(uuid.uuid4()) is None


def texts(messages):
    return [m.text for m in messages]


def test_what_is_kept_is_the_very_message():
    pin = Outbound(kind="location", lat=1.0, lng=2.0)
    draft = [Outbound.text_message("Hello"), Outbound.text_message("It is 50."), pin]
    got = apply(draft, Edited(messages=["Hi!", 3, "It is 50 a month."], said=""))
    assert texts(got) == ["Hi!", "", "It is 50 a month."] and got[1] is pin
    for wrong, why in (([4], "no message 4"), ([1, 1], "twice"), (["  "], "Nothing is left")):
        with pytest.raises(ValueError, match=why):
            apply(draft, Edited(messages=wrong, said=""))


async def test_an_editor_that_says_done_and_changed_nothing_is_sent_back_once(db):
    engine, t = db
    tries = []

    def lazy(messages, info):
        [output] = info.output_tools
        tries.append(str(messages[-1].parts[-1].content))
        return ModelResponse(
            parts=[ToolCallPart(output.name, {"messages": [1], "said": "It can't be shorter."})]
        )

    async def agent(turn):
        return []

    rt = runtime(db, agent, FakeChannel())
    receive(rt, [msg("a1", "hi", NOW, sender=ANNA)])
    with engine.connect() as c:
        conv = c.scalar(select(t.conversations.c.id))
    d = await Assist(rt, editor=Editor(FunctionModel(lazy))).revise(
        conv, [Outbound.text_message("Hi.")], "shorter"
    )
    assert len(tries) == 2 and "same as before" in tries[1] and d.said == "It can't be shorter."


async def test_an_editor_changes_what_was_asked_and_asks_the_agent_what_it_does_not_know(db):
    engine, t = db
    asked, read = [], []

    async def agent(turn):
        asked.append(current_turn().drafting.question)
        return [Outbound.text_message("It is 50.")]

    def small(messages, info):
        [output] = info.output_tools
        read.append(messages)
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("ask_agent", {"question": "The price?"})])
        edited = {"messages": [1, "It is 50."], "said": "Added it."}
        return ModelResponse(parts=[ToolCallPart(output.name, edited)])

    rt = runtime(db, agent, FakeChannel())
    receive(rt, [msg("a1", "do you teach piano?", NOW, sender=ANNA)])
    with engine.connect() as c:
        conv = c.scalar(select(t.conversations.c.id))
    assist = Assist(rt, editor=Editor(FunctionModel(small)))
    mine = [Outbound.text_message("We do, gladly")]
    d = await assist.revise(conv, mine, "say the price too", theirs={0})
    assert texts(d.messages) == ["We do, gladly", "It is 50."] and d.messages[0] is mine[0]
    assert d.said == "Added it." and asked == ["The price?"]
    prompt = str(read[0][0].parts[-1].content)
    assert "Customer: do you teach piano?" in prompt and "1. (theirs) We do, gladly" in prompt
    assert "says: say the price too" in prompt


async def test_over_http_a_draft_is_asked_changed_and_sent_as_the_person(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meydan.assist.web import routes
    from meydan.auth import AuthConfig, issue_service_key
    from meydan.auth.web import Auth

    engine, t = db
    pin = Outbound(kind="location", lat=36.8, lng=34.6, place="The hall", address="Main St 1")

    async def agent(turn):
        note = current_turn().drafting.note
        return [Outbound.text_message(f"It is 50{', ' + note if note else ''}."), pin]

    rt = runtime(db, agent, FakeChannel())
    receive(rt, [msg("a1", "what does it cost?", NOW, sender=ANNA)])
    with engine.begin() as c:
        conv = c.scalar(select(t.conversations.c.id))
        _, key = issue_service_key(
            c, t, "crm", {"ops", "conversations:read:all", "operator:write"}, audience="ops"
        )
        _, only_reads = issue_service_key(
            c, t, "bi", {"ops", "conversations:read:all"}, audience="ops"
        )
    app = FastAPI()
    app.include_router(routes(Auth(engine, t, AuthConfig(audience="ops")), Assist(rt)))
    who = {"Authorization": f"Bearer {key}", "X-On-Behalf-Of": "crm:user/7"}
    with TestClient(app) as http:
        at = f"/conversations/{conv}"
        refused = http.post(f"{at}/draft", headers={"Authorization": f"Bearer {only_reads}"})
        assert refused.status_code == 403
        d = http.post(f"{at}/draft", headers=who).json()
        text, place = d["messages"]
        assert (text["text"], text["attachment"]) == ("It is 50.", None)
        assert place["location"]["name"] == "The hall" and place["attachment"]
        screen = [{"text": "Hi! It is 50.", "theirs": True}, {"attachment": place["attachment"]}]
        d = http.post(f"{at}/revise", json={"messages": screen, "note": "sir"}, headers=who).json()
        assert d["messages"][0]["text"] == "It is 50, sir."
        with engine.connect() as c:
            assert c.scalar(select(func.count()).select_from(t.outbox)) == 0
        made_up = {"messages": [{"attachment": "nope"}]}
        assert http.post(f"{at}/send", json=made_up, headers=who).status_code == 409
        sent = http.post(f"{at}/send", json={"messages": screen, "name": "Ada"}, headers=who)
        assert sent.json()["taken_by"] == "crm:user/7"
    o, i = t.outbox, t.inbox
    with engine.connect() as c:
        rows = c.execute(select(o.c.author, o.c.message["kind"].astext).order_by(o.c.id)).all()
        assert [tuple(r) for r in rows] == [("staff", "text"), ("staff", "location")]
        assert c.scalar(select(i.c.processed_at)) is not None

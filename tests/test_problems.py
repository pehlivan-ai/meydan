"""Problems (meydan.problems): named, written down once, and read by the agent only as the app's
policy says, as notes, never as something said. A message that did not reach the person is not
a line of the conversation."""

import pytest
from conftest import T0, FakeChannel, msg, receive, runtime
from pydantic_ai.messages import ModelRequest, ModelResponse
from sqlalchemy import func, select, update

from meydan import problems
from meydan.agent import NOTE, AgentHandler, history
from meydan.channels.base import Outbound, SendError, StatusUpdate
from meydan.runtime.conversation import Said, transcript

ANNA = "+15550004001"  # a fake number: this is a public repository
UNDELIVERED = (
    "message.not_delivered: the channel did not deliver this message; they have not seen it: "
    '"See you there."'
)
NOTED = problems.Policy({"message.not_delivered": problems.Known(agent="note")})


def test_a_kind_is_a_dotted_name_its_owner_first_and_the_policy_matches_names_and_prefixes():
    with pytest.raises(ValueError, match="dotted"):
        problems.kind("Capacity full")
    with pytest.raises(ValueError, match="dotted"):
        problems.kind("nodot")
    full = problems.kind("testapp.capacity_full", about="no place left")
    assert problems.kind("testapp.capacity_full", about="no place left") is not None  # same words
    with pytest.raises(ValueError, match="twice"):
        problems.kind("testapp.capacity_full", about="something else")
    assert problems.about(full.name) == "no place left"
    with pytest.raises(ValueError, match="prefix"):
        problems.Policy({"testapp*": problems.Known(agent="note")})

    policy = problems.Policy({
        "testapp.*": problems.Known(agent="note"),
        "testapp.quiet": problems.Known(),
    })  # fmt: skip
    assert policy.of("testapp.capacity_full").agent == "note"  # the prefix
    assert policy.of("testapp.quiet").agent is None  # the exact name wins
    assert policy.of("other.thing").agent is None  # not named: only the team knows
    err = full.error("event:1", left=0)
    assert (err.kind, err.subject, err.detail) == (full, "event:1", {"left": 0})


async def _one_reply(db, channel, text="See you there."):
    async def reply(turn):
        return [Outbound.text_message(text)]

    rt = runtime(db, reply, channel)
    receive(rt, [msg("a1", "hello", T0, sender=ANNA)])
    await rt.work_once()
    await rt.send_once()
    with rt.engine.connect() as c:
        row = c.execute(select(rt.t.outbox)).mappings().one()
    return rt, row


def _said(rt, conversation_id, policy=None):
    with rt.engine.connect() as c:
        lines = transcript(c, rt.t, conversation_id, problems=policy)
    return [(x.direction, x.text) for x in lines]


async def test_a_message_reported_failed_is_not_said_and_the_agent_reads_it_only_if_told(db):
    rt, row = await _one_reply(db, FakeChannel())
    failed = StatusUpdate("whatsapp", row["channel_message_id"], "failed", T0,
                          error="131049: not delivered")  # fmt: skip
    receive(rt, statuses=[failed])
    receive(rt, statuses=[failed])  # the channel says it twice: one problem

    with rt.engine.connect() as c:
        [p] = c.execute(select(rt.t.problems)).mappings().all()
    assert (p["kind"], p["source"], p["message_id"]) == ("message.not_delivered", "channel",
                                                         row["id"])  # fmt: skip
    assert p["detail"] == {"channel": "whatsapp", "reason": "131049: not delivered"}

    cid = row["conversation_id"]
    assert _said(rt, cid) == [("in", "hello")]  # not a line: they never saw it, nobody told
    assert _said(rt, cid, NOTED) == [
        ("in", "hello"),
        ("note", UNDELIVERED),
    ]  # fmt: skip


async def test_a_dead_letter_is_a_problem_too(db):
    rt, row = await _one_reply(db, FakeChannel(fail=[SendError("400 refused", retryable=False)]))
    assert row["status"] == "dead"
    with rt.engine.connect() as c:
        kinds = c.execute(select(rt.t.problems.c.kind)).scalars().all()
    assert kinds == ["message.not_delivered"]
    assert ("note", UNDELIVERED) in _said(rt, row["conversation_id"], NOTED)  # fmt: skip


async def test_a_held_message_is_a_note_that_it_has_not_gone(db):
    rt, row = await _one_reply(db, FakeChannel())
    with rt.engine.begin() as c:
        c.execute(update(rt.t.outbox).values(status="held"))
    assert _said(rt, row["conversation_id"]) == [
        ("in", "hello"),
        ("note", 'Waiting to be sent, they have not seen it yet: "See you there."'),
    ]


async def test_an_apps_own_problem_reaches_the_agent_as_its_policy_says(db):
    rt, row = await _one_reply(db, FakeChannel())
    declined = problems.kind("testapp.payment_declined", about="their payment was declined")
    with rt.engine.begin() as c:
        problems.record(c, rt.t, declined, source="provider", subject="checkout:1",
                        conversation_id=row["conversation_id"])  # fmt: skip
        problems.record(c, rt.t, problems.kind("testapp.internal"),
                        conversation_id=row["conversation_id"])  # fmt: skip
        assert c.scalar(select(func.count()).select_from(rt.t.problems)) == 2
    policy = problems.Policy({"testapp.payment_declined": problems.Known(agent="note")})
    said = _said(rt, row["conversation_id"], policy)
    assert said[-1] == ("note", "testapp.payment_declined: their payment was declined")
    assert not any("internal" in text for _, text in said)  # not in the policy: the team's only


def test_a_note_is_never_something_said_and_the_last_ones_go_with_this_turns_message():
    lines = [
        Said(T0, "in", None, "hi"),
        Said(T0, "out", None, "Hello!"),
        Said(T0, "note", None, "message.not_delivered: ..."),
        Said(T0, "in", None, "are you there?"),
        Said(T0, "out", None, "Yes."),
        Said(T0, "note", None, "testapp.payment_declined: ..."),
    ]
    said, latest = AgentHandler._split(lines)
    assert [x.text for x in latest] == ["testapp.payment_declined: ..."]
    messages = history(said)
    assert [type(m) for m in messages] == [ModelRequest, ModelResponse, ModelRequest,
                                           ModelResponse]  # fmt: skip
    assert messages[2].parts[0].content == (
        NOTE.format(note="message.not_delivered: ...") + "\nare you there?"
    )

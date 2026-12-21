"""meydan.conversations: every change a console shows, published where it happens with the
conversation's version; the stream each reader may hear; presence; the desk."""

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime

import pytest
from conftest import T0, FakeChannel, msg, receive, runtime
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from meydan import conversations, operator
from meydan.auth import AuthConfig, issue_service_key
from meydan.auth.core import Principal
from meydan.auth.web import Auth
from meydan.channels.base import Outbound, StatusUpdate
from meydan.live import Event, Hub
from meydan.observe import query
from meydan.observe.query import NEED_TO_KNOW
from meydan.observe.web import routes as observe_routes
from meydan.operator.web import routes as operator_routes
from meydan.runtime import identity

# Messages written now: the reply window runs from when they wrote (meydan.runtime.reach).
NOW = datetime.now(UTC)

ANNA = "+15550004001"  # fake numbers: this is a public repository


async def agent(turn):
    return [Outbound.text_message(f"re: {turn.text}")]


async def heard(sub, n: int, timeout: float = 5.0) -> list[Event]:
    return [await asyncio.wait_for(anext(sub), timeout) for _ in range(n)]


@pytest.fixture
async def hub(db):
    h = Hub.of(db[0])
    yield h
    await h.close()


def conversation_of(rt) -> uuid.UUID:
    with rt.engine.connect() as c:
        return c.scalar(select(rt.t.inbox.c.conversation_id))


def everyone(rt) -> Principal:
    with rt.engine.begin() as c:
        actor = identity.new_actor(c, rt.t, "person", "Ada")
    scopes = frozenset({"ops", "conversations:read:all", "messages:read"})
    return Principal(actor, uuid.uuid4(), "ops", scopes)


async def test_an_exchange_is_heard_as_it_happens_each_change_with_a_newer_version(db, hub):
    channel = FakeChannel()
    rt = runtime(db, agent, channel)
    async with hub.subscribe(conversations.PREFIX) as sub:
        receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
        await rt.work_once()
        await rt.send_once()
        [(_, _, _)] = channel.sent
        o = rt.t.outbox
        with rt.engine.connect() as c:
            wamid = c.scalar(select(o.c.channel_message_id))
        for s in ("delivered", "read"):
            receive(rt, statuses=[StatusUpdate("whatsapp", wamid, s, T0)])
        got = await heard(sub, 7)

    said = [(e.name.split(".")[1], e.data.get("status") or e.data.get("direction")) for e in got]
    assert said == [
        ("message", "in"),
        ("thinking", None),
        ("message", "pending"),  # ours, queued
        ("turn", "replied"),
        ("status", "sent"),
        ("status", "delivered"),
        ("status", "read"),
    ]
    conv = conversation_of(rt)
    assert {e.key for e in got} == {str(conv)}
    versions = [e.version for e in got if e.name != conversations.THINKING]
    assert versions == sorted(versions) and len(set(versions)) == len(versions)
    assert next(e for e in got if e.name == conversations.THINKING).version is None
    out = next(e for e in got if e.name == conversations.MESSAGE and e.data["direction"] == "out")
    assert out.data["status"] == "pending" and out.data["author"] == "agent"
    assert all("text" not in e.data for e in got)  # ids and statuses, never text

    who = everyone(rt)
    with rt.engine.begin() as c:  # the snapshot says the version the last event had
        detail = query.conversation(c, rt.t, who, conv)
        [row] = query.conversations(c, rt.t, who)
    assert detail.version == row.version == versions[-1]


async def test_takeover_cancels_the_agents_unsent_reply_then_handback_and_read_are_heard(db, hub):
    rt = runtime(db, agent)
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()  # its reply is queued, not sent
    conv = conversation_of(rt)
    async with hub.subscribe(conversations.PREFIX, key=conv) as sub:
        with rt.engine.begin() as c:
            operator.takeover(c, rt.t, conv, "ada")
        with rt.engine.begin() as c:
            operator.handback(c, rt.t, conv)
            operator.handback(c, rt.t, conv)  # not taken over: nothing to hear
            operator.mark_read(c, rt.t, conv, "ada")
        got = await heard(sub, 4)
    assert [(e.name, e.data.get("status") or e.data.get("taken_by") or e.data.get("reader"))
            for e in got] == [
        (conversations.STATUS, "cancelled"),
        (conversations.TAKEOVER, "ada"),
        (conversations.HANDBACK, None),
        (conversations.READ, "ada"),
    ]  # fmt: skip


async def test_a_message_that_arrives_while_the_agent_thinks_does_not_wait_for_it(db, hub):
    thinking, go = asyncio.Event(), asyncio.Event()

    async def slow(turn):
        thinking.set()
        await go.wait()
        return [Outbound.text_message("late")]

    rt = runtime(db, slow)
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    turn = asyncio.create_task(rt.work_once())
    await asyncio.wait_for(thinking.wait(), 5)
    started = time.monotonic()
    await asyncio.wait_for(
        asyncio.to_thread(receive, rt, [msg("a2", "and another thing", NOW, sender=ANNA)]), 5
    )  # the turn holds no lock on the conversation while the model thinks
    assert time.monotonic() - started < 2
    go.set()
    await turn


def test_who_hears_what():
    own = str(uuid.uuid4())
    e = lambda name, key=own: Event(name, {}, key, 1, "x")  # noqa: E731
    team, no_details, person = (
        conversations.hears(True, True, set()),
        conversations.hears(True, False, set()),
        conversations.hears(False, False, {own}),
    )
    assert all(
        team(e(n))
        for n in (conversations.TURN, conversations.READ, f"{conversations.PRESENCE}.join")
    )
    assert not no_details(e(conversations.THINKING)) and no_details(e(conversations.TAKEOVER))
    assert person(e(conversations.STATUS)) and person(e(conversations.MESSAGE))
    assert not person(e(conversations.READ)) and not person(e(f"{conversations.PRESENCE}.join"))
    assert not person(e(conversations.MESSAGE, key=str(uuid.uuid4())))  # not theirs


async def test_http_stream_presence_desk_and_an_audited_send(db):
    rt = runtime(db, agent)
    receive(rt, [msg("a1", "hello", NOW, sender=ANNA)])
    await rt.work_once()
    conv = conversation_of(rt)
    auth = Auth(rt.engine, rt.t, AuthConfig(audience="ops"), secure_cookies=False)
    app = FastAPI()
    app.include_router(operator_routes(auth, rt, visibility=NEED_TO_KNOW), prefix="/operator")
    app.include_router(observe_routes(auth, NEED_TO_KNOW), prefix="/observe")
    scopes = {"ops", "conversations:read:all", "operator:write"}
    with rt.engine.begin() as c:
        _, key = issue_service_key(c, rt.t, "dash", scopes, audience="ops")
        ada = operator.staff_actor(c, rt.t, "crm:user/7", "Ada")
    as_ = {"Authorization": f"Bearer {key}", "X-On-Behalf-Of": "crm:user/7"}

    def frames(lines):
        frame: dict[str, str] = {}
        for line in lines:
            if not line:
                if frame:
                    yield frame
                frame = {}
            elif not line.startswith(":"):
                name, _, value = line.partition(": ")
                frame[name] = value

    with TestClient(app) as client:
        desk = client.get(f"/operator/conversations/{conv}/desk", headers=as_).json()
        assert desk["may_write"] and desk["window_open"] and desk["window_until"]
        assert not desk["taken_over"] and desk["staff"] == {}
        assert client.get(f"/operator/conversations/{uuid.uuid4()}/desk",
                          headers=as_).status_code == 404  # fmt: skip

        with client.stream("GET", "/observe/stream", headers=as_) as r:
            it = frames(r.iter_lines())
            ready = next(it)
            assert ready["event"] == "ready"
            hello = json.loads(ready["data"])
            assert hello["you"] == "crm:user/7" and hello["present"] == []
            connection = hello["connection"]
            said = client.post(f"/operator/conversations/{conv}/presence", headers=as_,
                               json={"connection": connection, "doing": "writing"})  # fmt: skip
            assert said.status_code == 204
            got = next(it)
            assert got["event"] == "presence.conversation.join"
            member = json.loads(got["data"])["data"]
            assert (member["who"], member["name"], member["state"]) == (
                "crm:user/7", "Ada", {"doing": "writing"},
            )  # fmt: skip  # the name is the server's: the browser sends none
            assert client.post(f"/operator/conversations/{conv}/presence", headers=as_,
                               json={"connection": "nope", "doing": "viewing"}
                               ).status_code == 409  # fmt: skip
        assert client.post(f"/operator/conversations/{uuid.uuid4()}/presence", headers=as_,
                           json={"connection": connection, "doing": "viewing"}
                           ).status_code == 404  # fmt: skip

        sent = client.post(f"/operator/conversations/{conv}/messages", headers=as_,
                           json={"text": "Hello from the team", "name": "Ada"})  # fmt: skip
        assert sent.status_code == 200
        desk = client.get(f"/operator/conversations/{conv}/desk", headers=as_).json()
        assert desk["taken_over"] and desk["taken_by"] == "crm:user/7"
        assert desk["staff"] == {str(ada): "Ada"}

    a = rt.t.audit
    with rt.engine.connect() as c:
        acts = c.scalars(select(a.c.action).where(a.c.subject_id == conv)).all()
    assert "operator:send" in acts


async def test_an_app_serves_only_the_operator_parts_it_names(db):
    rt = runtime(db, agent)
    auth = Auth(rt.engine, rt.t, AuthConfig(audience="ops"), secure_cookies=False)
    router = operator_routes(auth, rt, serve={"desk", "takeover", "handback"})
    assert {r.path for r in router.routes} == {
        "/conversations/{conversation_id}/desk",
        "/conversations/{conversation_id}/takeover",
        "/conversations/{conversation_id}/handback",
    }
    assert len(operator_routes(auth, rt).routes) == 10  # all of them
    with pytest.raises(ValueError, match="no part named"):
        operator_routes(auth, rt, serve={"desk", "dsk"})

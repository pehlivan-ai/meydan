"""While someone of the team is in a conversation, the agent's reply waits for them: they send it,
change it or leave it out; and it goes by itself once nobody is there."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeChannel, msg, receive, runtime
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from meydan import operator
from meydan.auth import AuthConfig, issue_service_key
from meydan.auth.web import Auth
from meydan.channels.base import Outbound
from meydan.live import Presence
from meydan.observe.web import routes as observe_routes
from meydan.operator.web import routes as operator_routes
from meydan.runtime.review import Chosen, NothingWaitsError, Review, decide

NOW = datetime.now(UTC)
ANNA = "+15550004001"


async def agent(turn):
    return [Outbound.text_message(f"re: {turn.text}"), Outbound.text_message("Come and see us.")]


class World:
    def __init__(self, db, **review):
        self.there = True
        self.channel = FakeChannel()
        self.rt = runtime(db, agent, self.channel)
        self.rt.review = Review(here=lambda _: self.there, **review)

    async def writes(self, id_, text):
        receive(self.rt, [msg(id_, text, NOW, sender=ANNA)])
        await self.rt.work_once()

    @property
    def conv(self):
        with self.rt.engine.connect() as c:
            return c.scalar(select(self.rt.t.conversations.c.id))

    def rows(self):
        o = self.rt.t.outbox
        with self.rt.engine.connect() as c:
            return c.execute(select(o).order_by(o.c.id)).all()

    def said(self):
        return [(r.author, r.status, r.message["text"]) for r in self.rows()]

    async def sent(self):
        while await self.rt.send_once():
            pass
        return [text for _, _, text in self.channel.sent]

    def decide(self, *messages):
        with self.rt.engine.begin() as c:
            ada = operator.staff_actor(c, self.rt.t, "crm:user/7", "Ada")
            return decide(c, self.rt, self.conv, messages, ada)


@pytest.fixture
def w(db):
    return World(db)


async def test_it_waits_while_someone_is_there_and_goes_as_it_is(w):
    await w.writes("a1", "hello")
    assert await w.sent() == [] and await w.rt.release_reviews_once() == 0
    assert w.decide(*(Chosen(f"out:{r.id}") for r in w.rows())) == 2
    assert await w.sent() == ["re: hello", "Come and see us."]
    assert {a for a, _, _ in w.said()} == {"agent"}
    with w.rt.engine.connect() as c:  # the agent keeps the conversation
        assert operator.takeover_of(c, w.rt.t, w.conv) is None


async def test_nobody_there_it_goes_at_once(w):
    w.there = False
    await w.writes("a1", "hello")
    assert len(await w.sent()) == 2


async def test_they_leave_while_it_waits_and_it_goes(w):
    await w.writes("a1", "hello")
    w.there = False
    assert await w.rt.release_reviews_once() == 1 and await w.rt.release_reviews_once() == 0
    assert len(await w.sent()) == 2


async def test_it_waits_at_most_so_long(db):
    w = World(db, at_most=timedelta(minutes=10))
    await w.writes("a1", "hello")
    assert await w.rt.release_reviews_once() == 0
    o = w.rt.t.outbox
    with w.rt.engine.begin() as c:
        c.execute(update(o).values(created_at=func.now() - timedelta(minutes=11)))
    assert await w.rt.release_reviews_once() == 1


async def test_a_part_of_it_or_other_words(w):
    await w.writes("a1", "hello")
    first, second = (f"out:{r.id}" for r in w.rows())
    w.decide(Chosen(first))
    assert await w.sent() == ["re: hello"]
    assert [s for _, s, _ in w.said()] == ["sent", "cancelled"]
    with pytest.raises(NothingWaitsError):
        w.decide(Chosen(second))

    await w.writes("a2", "how much?")
    first, second = (f"out:{r.id}" for r in w.rows()[2:])
    assert w.decide(Chosen(second), Chosen(first, "It is 50."), Chosen(text="See you!")) == 3
    assert (await w.sent())[1:] == ["Come and see us.", "It is 50.", "See you!"]
    assert [a for a, s, _ in w.said() if s == "sent"] == ["agent", "staff", "staff", "staff"]


async def test_the_person_writes_again_and_the_next_reply_takes_over(w):
    await w.writes("a1", "hello")
    await w.writes("a2", "how much?")
    assert [s for _, s, _ in w.said()] == ["superseded", "superseded", "held", "held"]
    assert await w.sent() == []


async def test_taking_over_cancels_it_and_writing_is_not_stopped_by_it(w):
    await w.writes("a1", "hello")
    i = w.rt.t.inbox
    with w.rt.engine.begin() as c:
        ada = operator.staff_actor(c, w.rt.t, "crm:user/7", "Ada")
        seen = f"in:{c.scalar(select(i.c.id))}"
        operator.send(c, w.rt, w.conv, "Hi, Ada here.", ada, taken_by="crm:user/7", seen=seen)
    assert await w.sent() == ["Hi, Ada here."]
    assert [s for _, s, _ in w.said()] == ["cancelled", "cancelled", "sent"]


async def test_a_check_that_fails_keeps_nobody_waiting(w):
    def broken(_):
        raise RuntimeError("no")

    w.rt.review = Review(here=broken)
    await w.writes("a1", "hello")
    assert len(await w.sent()) == 2


async def test_the_teams_presence_is_who_is_there(w):
    w.rt.review = Review()
    await w.writes("a0", "first")  # nobody is watching
    assert len(await w.sent()) == 2
    presence = Presence.of(w.rt.engine)
    try:
        ada = await presence.open("crm:user/7", "Ada")
        await presence.set(ada, "crm:user/7", "conversation", w.conv, {"doing": "viewing"})
        await w.writes("a1", "hello")
        assert len(await w.sent()) == 2  # still
        assert await w.rt.release_reviews_once() == 0
        await presence.leave(ada, "crm:user/7", "conversation", w.conv)
        assert await w.rt.release_reviews_once() == 1
        assert len(await w.sent()) == 4
    finally:
        await presence.close()


async def test_http_what_waits_is_shown_and_decided_once(w):
    await w.writes("a1", "hello")
    auth = Auth(w.rt.engine, w.rt.t, AuthConfig(audience="ops"), secure_cookies=False)
    app = FastAPI()
    app.include_router(operator_routes(auth, w.rt), prefix="/operator")
    with w.rt.engine.begin() as c:
        scopes = {"ops", "conversations:read:all", "messages:read"}
        _, reader = issue_service_key(c, w.rt.t, "r", scopes, audience="ops")
        _, writer = issue_service_key(c, w.rt.t, "w", scopes | {"operator:write"}, audience="ops")
    client, path = TestClient(app), f"/operator/conversations/{w.conv}/review"
    head = lambda k: {"Authorization": f"Bearer {k}", "X-On-Behalf-Of": "crm:user/7"}  # noqa: E731
    app.include_router(observe_routes(auth), prefix="/observe")
    lines = client.get(f"/observe/conversations/{w.conv}", headers=head(reader)).json()["lines"]
    assert [(x["status"], x["wait"]) for x in lines] == [(None, None)] + [("held", "review")] * 2
    assert not any(x["pending"] for x in lines)
    [row] = client.get("/operator/conversations", headers=head(reader)).json()
    assert (row["last_text"], row["review"]) == ("hello", True)  # nobody was told the draft
    receive(w.rt, [msg("a2", "still there?", NOW, sender=ANNA)])
    lines = client.get(f"/observe/conversations/{w.conv}", headers=head(reader)).json()["lines"]
    assert [x["pending"] for x in lines if x["direction"] == "in"] == [False, True]
    body = {"messages": [{"line": f"out:{w.rows()[0].id}"}], "name": "Ada"}
    assert client.post(path, json=body, headers=head(reader)).status_code == 403
    assert client.post(path, json=body, headers=head(writer)).status_code == 204
    assert client.post(path, json=body, headers=head(writer)).status_code == 409
    assert await w.sent() == ["re: hello"]


async def test_the_runtimes_own_loop_waits_and_lets_go(w):
    """As it runs: the check is asked where presence lives, not in a database thread."""
    w.rt.review = Review()
    presence, stop = Presence.of(w.rt.engine), asyncio.Event()
    running = asyncio.create_task(w.rt.run(stop))
    try:
        receive(w.rt, [msg("a0", "first", NOW, sender=ANNA)])
        await until(lambda: len(w.channel.sent) == 2)  # nobody is there
        ada = await presence.open("crm:user/7", "Ada")
        await presence.set(ada, "crm:user/7", "conversation", w.conv, {"doing": "viewing"})
        receive(w.rt, [msg("a1", "hello", NOW, sender=ANNA)])
        await until(lambda: [s for _, s, _ in w.said()].count("held") == 2)
        await asyncio.sleep(2.5)  # the sweep has looked, twice
        assert len(w.channel.sent) == 2
        await presence.leave(ada, "crm:user/7", "conversation", w.conv)
        await until(lambda: len(w.channel.sent) == 4)
    finally:
        stop.set()
        await running
        await presence.close()


async def until(done, seconds=8):
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.05)

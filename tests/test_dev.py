"""meydan.dev: a developer writes to the app as a synthetic actor, through the real runtime."""

import io
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeChannel, runtime
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from meydan import dev
from meydan.channels.base import Address, Choice, Outbound, reply_payload
from meydan.channels.local import LocalChannel, LocalChannelError
from meydan.clock import Ahead, Clock
from meydan.runtime import Presence, Turn, follow_up, hold

TO = Address("wa-pnid", "222")


async def echo(turn: Turn):
    return [Outbound.text_message(f"got: {turn.text}")]


def client(rt) -> TestClient:
    app = FastAPI()
    app.include_router(dev.routes(rt, to=TO), prefix="/dev")
    return TestClient(app)


async def test_a_synthetic_actor_is_served_like_anyone_who_writes(db):
    rt = runtime(db, echo, LocalChannel("whatsapp", out=io.StringIO()))
    c = client(rt)
    assert "meydan dev" in c.get("/dev/").text
    assert c.get("/dev/app.js").headers["content-type"].startswith("text/javascript")
    assert c.get("/dev/style.css").status_code == 200 and c.get("/dev/x.py").status_code == 404
    me = c.post("/dev/actors").json()["address"]
    assert me.startswith(dev.FICTIONAL)
    assert c.post("/dev/messages", json={"from": me, "text": "hello"}).status_code == 200
    assert await rt.work_once() == 1
    while await rt.send_once():
        pass
    seen = c.get("/dev/timeline", params={"sender": me}).json()
    assert [(m["from"], m["text"]) for m in seen["messages"]] == [
        ("person", "hello"),
        ("agent", "got: hello"),
    ]
    assert [(e["kind"], e.get("text") or e.get("status")) for e in seen["events"]] == [
        ("message", "hello"),
        ("turn", "replied"),
    ]
    with rt.engine.connect() as conn:  # settled as an actor, from its first message
        assert conn.scalar(rt.t.actors.select().with_only_columns(rt.t.actors.c.id)) is not None


def test_only_fictional_numbers_and_only_a_local_channel(db):
    rt = runtime(db, echo, LocalChannel("whatsapp", out=io.StringIO()))
    c = client(rt)
    assert c.post("/dev/messages", json={"from": "+905550000001", "text": "x"}).status_code == 422
    assert c.get("/dev/timeline", params={"sender": "+905550000001"}).status_code == 400
    with pytest.raises(LocalChannelError):
        dev.routes(runtime(db, echo, FakeChannel()), to=TO)


async def test_the_waits_of_a_conversation_can_be_brought_closer_or_run_now(db):
    rt = runtime(db, echo, LocalChannel("whatsapp", out=io.StringIO()), max_wait_s=86400)
    c = client(rt)
    me = c.post("/dev/actors").json()["address"]
    c.post("/dev/messages", json={"from": me, "text": "so"})
    i, cv = rt.t.inbox, rt.t.conversations
    with rt.engine.begin() as conn:
        mid = conn.scalar(select(i.c.id))
        hold(conn, rt.t, mid, 3600, "in_pieces, until later: mid-sentence")
        cid = conn.scalar(select(cv.c.id))
        follow_up(conn, rt.t, cid, datetime.now(UTC) + timedelta(hours=2), "follow up (x): y")
    assert await rt.work_once() == 0
    assert c.post("/dev/skip", json={"from": me, "seconds": 600}).json() == {
        "moved": 2,
        "seconds": 600,
    }
    with rt.engine.connect() as conn:
        received, after = conn.execute(select(i.c.received_at, i.c.reply_after)).one()
    assert after - received == timedelta(minutes=50)
    assert await rt.work_once() == 0
    skipped = c.post("/dev/skip", json={"from": me}).json()  # to the soonest: the held message
    assert skipped["moved"] == 2 and 2990 < skipped["seconds"] <= 3000
    assert await rt.work_once() == 1  # the held message's turn; the follow-up is an hour on
    assert c.get("/dev/timeline", params={"sender": me}).json()["follow_up"] is not None
    assert c.post("/dev/skip", json={"from": me}).json()["moved"] == 1
    assert await rt.work_once() == 1  # the follow-up's turn
    assert c.get("/dev/timeline", params={"sender": me}).json()["follow_up"] is None
    assert c.post("/dev/skip", json={"from": "+905550000001"}).status_code == 422


async def test_moving_time_ahead_moves_the_apps_clock_as_far(db):
    clock = Clock("Europe/Istanbul", source=Ahead())
    rt = runtime(db, echo, LocalChannel("whatsapp", out=io.StringIO()), max_wait_s=86400)
    app = FastAPI()
    app.include_router(dev.routes(rt, to=TO, clock=clock), prefix="/dev")
    c = TestClient(app)
    me = c.post("/dev/actors").json()["address"]
    c.post("/dev/messages", json={"from": me, "text": "so"})
    before = clock.now()
    c.post("/dev/skip", json={"from": me, "seconds": 3600})
    assert timedelta(minutes=59) < clock.now() - before < timedelta(minutes=61)
    seen = c.get("/dev/timeline", params={"sender": me}).json()
    assert seen["app"]["ahead_s"] == 3600
    [so] = [m for m in seen["messages"] if m["text"] == "so"]
    assert so["shown"] == so["at"]  # before the move: its own time
    c.post("/dev/messages", json={"from": me, "text": "later"})
    seen = c.get("/dev/timeline", params={"sender": me}).json()
    [later] = [m for m in seen["messages"] if m["text"] == "later"]
    shift = datetime.fromisoformat(later["shown"]) - datetime.fromisoformat(later["at"])
    assert shift == timedelta(hours=1)  # after it: on the app's clock


async def test_a_tap_reaches_the_app_as_the_choice_it_was_and_typing_shows_during_the_turn(db):
    seen = {}
    shown_while_thinking = []

    async def ask(turn: Turn):
        if turn.messages[0].kind == "button":
            seen["picked"] = reply_payload(turn.messages[0])
            return [Outbound.text_message("Booked.")]
        shown_while_thinking.append(
            c.get("/dev/timeline", params={"sender": me}).json()["typing_at"]
        )
        choices = [Choice("book:5", "Yes, book it"), Choice("no", "Not now")]
        return [Outbound.choices_message("Shall I book court 5?", choices)]

    quick = Presence(read_after_s=0, typing_after_read_s=0)
    rt = runtime(db, ask, LocalChannel("whatsapp", out=io.StringIO()), presence=quick)
    c = client(rt)
    me = c.post("/dev/actors").json()["address"]
    c.post("/dev/messages", json={"from": me, "text": "court 5?"})
    await rt.work_once()
    while await rt.send_once():
        pass
    assert shown_while_thinking[0] is not None  # "typing…" visible while the agent thinks
    [offer] = [m for m in c.get("/dev/timeline", params={"sender": me}).json()["messages"]
               if m["from"] == "agent"]  # fmt: skip
    assert offer["text"] == "Shall I book court 5?"
    assert offer["buttons"] == [{"id": "book:5", "title": "Yes, book it"},
                                {"id": "no", "title": "Not now"}]  # fmt: skip
    tap = {"id": "book:5", "reply_to": offer["id"]}
    c.post("/dev/messages", json={"from": me, "text": "Yes, book it", "tapped": tap})
    await rt.work_once()
    assert seen["picked"] == "book:5"


async def test_what_a_reply_shows_beyond_its_text_is_drawn_as_the_channel_draws_it(db):
    """A link's button, a pin, a contact card, a template and the touchpoint a message says:
    the page shows them, not a bracketed line."""

    async def cards(turn: Turn):
        link = Outbound.link_message("Your card", "Pay", "https://pay.example/o/x")
        return [
            link,
            Outbound.location_message(41.0, 29.0, place="Court", address="Main st"),
            Outbound.contact_message("Ada", "+15550000000", org="Club"),
            Outbound.template_message("reminder", "en", day="Sat"),
        ]

    rt = runtime(db, cards, LocalChannel("whatsapp", out=io.StringIO()))
    c = client(rt)
    me = c.post("/dev/actors").json()["address"]
    c.post("/dev/messages", json={"from": me, "text": "hi"})
    await rt.work_once()
    while await rt.send_once():
        pass
    shown = [m for m in c.get("/dev/timeline", params={"sender": me}).json()["messages"]
             if m["from"] == "agent"]  # fmt: skip
    link, pin, contact, template = shown
    assert (link["text"], link["card"]["label"], link["card"]["url"]) == (
        "Your card",
        "Pay",
        "https://pay.example/o/x",
    )
    assert (pin["card"]["place"], pin["card"]["lat"]) == ("Court", 41.0)
    assert (contact["card"]["name"], contact["card"]["org"]) == ("Ada", "Club")
    assert (template["card"]["template"], template["card"]["params"]) == (
        "reminder",
        {"day": "Sat"},
    )
    assert c.get("/dev/media/nope").status_code == 404

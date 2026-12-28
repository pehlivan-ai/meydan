import json
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from meydan.bridge import Bridge, RejectedError, connections, headers, new_keypair, new_secret
from meydan.integrations import Integrations, NotConnectedError, Protocol, RefusedError
from meydan.vault import Keyring

PERSON = {"person": "c-1", "name": "Synthetic Parent", "phone": "+900000000001"}


class Item(BaseModel):
    name: str


class Count(BaseModel):
    left: int


# A developer's own protocol, unlike outreach: both sides ask.
stock = Protocol("stock/1", roles=("shop", "agent"))
finished = stock.event("finished", by="shop", data=Item)
count = stock.query("count", by="agent", data=Item, answer=Count)
order = stock.request("order", by="shop", data=Item, answer=Count)


def now(**ago) -> datetime:
    return datetime.now(UTC) - timedelta(**ago)


class Person(BaseModel):
    person: str
    name: str
    phone: str = Field(pattern=r"^\+[1-9]\d{6,14}$", description="E.164: +, country code, number")


class Receipt(BaseModel):
    re: str
    status: str


class About(BaseModel):
    re: str


class Truth(BaseModel):
    still: bool


outreach = Protocol("outreach/1", roles=("source", "channel"))
enrolled = outreach.event("enrolled", by="source", data=Person)
receipt = outreach.event("receipt", by="channel", data=Receipt, lives=timedelta(days=7))
still_true = outreach.query("still_true", by="channel", data=About, answer=Truth)
KEYRING = Keyring({"k1": Keyring.new_key()}, "k1")


def make(db, plays, **kw):
    """An app's integrations, with its bridge's worker at hand."""
    engine, t = db
    bridge = Bridge(engine, t, handlers=kw.pop("handlers", {}), keyring=KEYRING, **kw)
    out = Integrations(bridge, plays=plays)
    out.bridge, out.drain, out.retry = bridge, bridge.drain, bridge.retry
    return out


@pytest.fixture
def integrations(db):
    return make(db, {outreach: "channel", stock: "agent"})


MINE, PUBLIC = new_keypair()


def pair(integrations, name="acme", key=PUBLIC, **kw):
    kw = {"trial": False, "allow": [outreach, stock], **kw}
    with integrations.engine.begin() as c:
        return integrations.pair(c, integrations.invite(c, name, **kw), key)


def say(integrations, id="e1", data=PERSON, name="acme", at=None, kind=enrolled):
    return integrations.receive(name, kind.wire, id, data, at or now())


def said(integrations, *cols):
    """What the external system said, as kept."""
    e = integrations.t.bridge_events
    with integrations.engine.connect() as c:
        return [tuple(r) for r in c.execute(select(*(e.c[x] for x in cols)).order_by(e.c.id))]


def sent(integrations, *cols):
    """What the Meydan App said, as kept."""
    o = integrations.t.bridge_outgoing
    with integrations.engine.connect() as c:
        return [tuple(r) for r in c.execute(select(*(o.c[x] for x in cols)).order_by(o.c.seq))]


def signed(p, body=b"", key=MINE, path="read", **kw):
    h = headers(None, body, signing_key=key, endpoint_id=f"{p['integration']}/{path}", **kw)
    return {**h, "x-integration": p["integration"]}


def who(integrations, p, key=MINE):
    return integrations.peers.who(signed(p, key=key), b"", "read")


# --- meeting and parting ---


def test_an_invitation_works_once_and_not_after_its_time(integrations):
    with integrations.engine.begin() as c:
        code, late = (
            integrations.invite(c, "acme", allow=[outreach]),
            integrations.invite(c, "acme", allow=[outreach], ttl=timedelta(seconds=-1)),
        )
        integrations.pair(c, code, PUBLIC)
        for bad in (code, late, "guess"):
            with pytest.raises(RefusedError, match="invitation"):
                integrations.pair(c, bad, PUBLIC)


def test_an_active_integration_is_taken_over_only_by_a_replacing_invitation(integrations):
    old = pair(integrations)
    other, public = new_keypair()
    with pytest.raises(RefusedError, match="already connected"):
        pair(integrations, key=public)
    assert who(integrations, old) == "acme"
    with integrations.engine.begin() as c:
        integrations.send(c, "acme", receipt, Receipt(re="e", status="sent"), id="unread")
    new = pair(integrations, key=public, replaces=True)
    assert who(integrations, new, other) == "acme"
    for p, key in ((old, MINE), (new, MINE)):
        with pytest.raises(NotConnectedError):
            who(integrations, p, key)
    # what nobody had read is still there for whoever takes over
    assert [m["id"] for m in integrations.read("acme", new["cursor"]).messages] == ["unread"]


def test_nothing_passes_after_cancel(integrations):
    seen = []
    integrations.on(enrolled)(lambda c, m: seen.append(m.id))
    p = pair(integrations)
    say(integrations)  # taken, but not handled yet
    with integrations.engine.begin() as c:
        integrations.send(c, "acme", receipt, Receipt(re="e1", status="sent"))
        integrations.cancel(c, "acme")
    assert integrations.drain() == 0 and seen == []
    with pytest.raises(NotConnectedError):
        who(integrations, p)
    with pytest.raises(NotConnectedError):
        say(integrations, "e2")
    with pytest.raises(NotConnectedError):
        integrations.read("acme", "0")
    with integrations.engine.begin() as c, pytest.raises(NotConnectedError):
        integrations.send(c, "acme", receipt, Receipt(re="e1", status="sent"))
    again = pair(integrations)  # what was dropped stays dropped, what was said is still known
    assert integrations.read("acme", "0").messages == []
    assert say(integrations)[1] is True and integrations.drain() == 0
    assert int(again["cursor"]) > 0


# --- who is calling ---


def test_only_the_holder_of_the_key_is_known(integrations):
    for key, why in ((None, "public key"), ("whpk_AAAA", "32 bytes")):
        with pytest.raises(RefusedError, match=why):
            pair(integrations, key=key)
    p = pair(integrations)

    body = b'{"phone":"+900000000001"}'
    assert integrations.peers.who(signed(p, body, path="send"), body, "send") == "acme"
    for head, sent in (
        (signed(p, body, path="send"), body.replace(b"01", b"02")),  # one digit changed
        (signed(p, body, path="send", at=int(time.time()) - 600), body),  # old
        (signed(p, body, path="send", key=new_keypair()[0]), body),  # somebody else's key
        (signed(p, body, path="cancel"), body),  # signed for another place
        ({"x-integration": p["integration"]}, body),
        ({}, body),
    ):
        with pytest.raises(NotConnectedError):
            integrations.peers.who(head, sent, "send")
    with integrations.engine.connect() as c:
        why = c.execute(select(integrations.t.bridge_rejections.c.reason)).scalars().all()
    assert "send: bad signature" in why and "send: timestamp outside tolerance" in why


# --- from the external system to the Meydan App ---


def test_an_event_is_handled_once(integrations):
    seen = []
    integrations.on(enrolled)(lambda c, m: seen.append((m.integration, m.id, m.data.phone)))
    pair(integrations)
    at = now()
    assert say(integrations, at=at) == ({"status": "accepted"}, False)
    assert say(integrations, at=at) == ({"status": "accepted"}, True)
    integrations.drain()
    assert say(integrations)[1] is True
    integrations.drain()
    assert seen == [("acme", "e1", "+900000000001")]


def test_the_same_event_at_the_same_moment(integrations):
    seen, got = [], []
    integrations.on(enrolled)(lambda c, m: seen.append(m.id))
    pair(integrations)
    go = threading.Barrier(8)

    def one():
        go.wait()
        got.append(say(integrations)[1])

    ts = [threading.Thread(target=one) for _ in range(8)]
    [t.start() for t in ts], [t.join() for t in ts]
    integrations.drain()
    assert sorted(got) == [False] + [True] * 7 and seen == ["e1"]


def announced(integrations, kind=enrolled):
    e = integrations.t.events
    with integrations.engine.connect() as c:
        return c.execute(select(e).where(e.c.kind == kind.wire)).all()


def test_an_accepted_event_is_a_fact_on_the_bus_once_without_what_it_says(integrations):
    """Whoever else cares hears of it, whether or not it has a handler or the handler fails."""

    @integrations.on(enrolled)
    def fails(conn, msg):
        raise RefusedError("no")

    pair(integrations)
    at = now(hours=2)
    say(integrations, at=at)
    say(integrations, at=at)  # sent again
    with pytest.raises(RefusedError):
        say(integrations, "e2", at=now(days=400))  # refused: it never happened here
    integrations.drain()
    [fact] = announced(integrations)
    assert fact.data == {"integration": "acme"}
    with integrations.engine.connect() as c:
        msg = integrations.message(c, fact.subject_id)
    assert (msg.integration, msg.id, msg.kind, msg.at) == ("acme", "e1", enrolled, at)
    assert msg.data == Person(**PERSON)


def test_on_trial_nothing_is_announced(integrations):
    pair(integrations, trial=True)
    integrations.on_trial(enrolled)(lambda conn, msg: None)
    say(integrations)
    assert announced(integrations) == []


def test_a_question_is_not_announced(integrations):
    pair(integrations)
    integrations.on(order)(lambda conn, msg: Count(left=1))
    say(integrations, data={"name": "tea"}, kind=order)
    assert announced(integrations, order) == []


def test_a_fact_whose_message_was_forgotten_reads_as_nothing(integrations):
    integrations.on(enrolled)(lambda conn, msg: None)
    pair(integrations)
    say(integrations)
    integrations.drain()
    integrations.forget(timedelta(0))
    [fact] = announced(integrations)
    with integrations.engine.connect() as c:
        assert integrations.message(c, fact.subject_id) is None


def test_refusals_say_what_is_wrong_and_never_the_value(integrations):
    pair(integrations)
    say(integrations, "used")
    for change, why in (
        ({"data": {**PERSON, "phone": "0532 000 00 01"}}, "phone: string pattern mismatch"),
        ({"data": {"person": "c"}}, "name: missing; phone: missing .*E.164"),
        ({"data": None}, "missing"),
        ({"at": now(days=2)}, "too old"),
        ({"at": now(minutes=-30)}, "future"),
        ({"at": datetime(2026, 12, 24)}, "time zone"),
        ({"id": "x" * 256}, "255"),
        ({"id": None}, "255"),
        ({"id": "used", "data": {**PERSON, "name": "Other"}}, "already used"),
    ):
        with pytest.raises(RefusedError, match=why):
            say(integrations, **{"id": "e1", **change})
    with pytest.raises(RefusedError, match="when it happened"):
        integrations.receive("acme", enrolled.wire, "e1", PERSON)
    with pytest.raises(RefusedError, match="no such message"):
        integrations.receive(
            "acme", receipt.wire, "e1", {"re": "x", "status": "sent"}, now()
        )  # ours to say
    with integrations.engine.connect() as c:
        kept = str(c.execute(select(integrations.t.bridge_rejections)).all())
    assert "0532" not in kept and "pattern" in kept
    assert say(integrations)[1] is False  # a refused id may be sent again, corrected


def test_a_failing_handler_writes_nothing_and_is_tried_again(integrations):
    tries = []

    @integrations.on(enrolled)
    def handle(c, m):
        integrations.send(c, "acme", receipt, Receipt(re=m.id, status="sent"))
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("down")

    pair(integrations)
    say(integrations)
    assert integrations.drain() == 1 and sent(integrations, "message_id") == []
    assert said(integrations, "status", "last_error") == [("pending", "RuntimeError: down")]
    m = integrations.t.bridge_events
    with integrations.engine.begin() as c:
        c.execute(update(m).values(next_at=func.now()))
    integrations.drain()
    assert len(tries) == 2 and len(sent(integrations, "message_id")) == 1


def test_a_refused_event_is_dead_with_its_reason_and_can_be_retried(integrations):
    ok = []

    @integrations.on(enrolled)
    def handle(c, m):
        if not ok:
            raise RefusedError("nobody by that id")

    pair(integrations)
    say(integrations)
    integrations.drain()
    assert said(integrations, "status", "last_error") == [("dead", "nobody by that id")]
    ok.append(1)
    with integrations.engine.begin() as c:
        assert integrations.retry(c, said(integrations, "id")[0][0])
    integrations.drain()
    assert said(integrations, "status") == [("done",)]


def test_their_request_is_done_once_and_answered_the_same(integrations):
    done = []

    @integrations.on(order)
    def handle(c, m):
        if m.data.name == "none":
            raise RefusedError("we don't sell that")
        done.append(m.id)
        return Count(left=len(done))

    pair(integrations)
    assert say(integrations, "o1", {"name": "shoe"}, kind=order) == ({"left": 1}, False)
    assert say(integrations, "o1", {"name": "shoe"}, kind=order) == ({"left": 1}, True)
    with pytest.raises(RefusedError, match="sell"):
        say(integrations, "o2", {"name": "none"}, kind=order)
    assert done == ["o1"]


def test_requests_at_once_that_also_send_do_not_block_each_other(integrations):
    @integrations.on(order)
    def handle(c, m):
        integrations.send(c, "acme", count, m.data)
        return Count(left=0)

    pair(integrations)
    errors = []

    def one(i):
        try:
            say(integrations, f"o{i}", {"name": "shoe"}, kind=order)
        except Exception as e:
            errors.append(e)

    ts = [threading.Thread(target=one, args=(i,)) for i in range(12)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert errors == [] and len(sent(integrations, "message_id")) == 12


def test_cancel_while_the_worker_runs(integrations):
    """The handler sends, the cancel wants the same integration: one waits, neither breaks."""
    inside, errors = threading.Event(), []

    @integrations.on(enrolled)
    def handle(c, m):
        inside.set()
        time.sleep(0.3)
        integrations.send(c, "acme", receipt, Receipt(re=m.id, status="sent"))

    pair(integrations)
    say(integrations)
    w = threading.Thread(target=integrations.drain)
    w.start()
    inside.wait()
    try:
        with integrations.engine.begin() as c:
            integrations.cancel(c, "acme")
    except Exception as e:
        errors.append(e)
    w.join()
    assert errors == [] and said(integrations, "status") == [("done",)]
    assert sent(integrations, "status") == [("dropped",)]


# --- from the Meydan App to the external system ---


def test_what_we_say_is_read_from_a_cursor(integrations):
    start = pair(integrations)["cursor"]
    with integrations.engine.begin() as c:
        for i in range(5):
            integrations.send(c, "acme", receipt, Receipt(re=f"e{i}", status="sent"), id=f"r{i}")
        integrations.send(c, "acme", receipt, Receipt(re="e0", status="sent"), id="r0")  # again
    a = integrations.read("acme", start, limit=3)
    b = integrations.read("acme", a.cursor, limit=3)
    assert [e["id"] for e in a.messages + b.messages] == ["r0", "r1", "r2", "r3", "r4"]
    assert (a.more, b.more, b.missed) == (True, False, False)
    # not marked read until they come back from beyond it
    assert sent(integrations, "status") == [("read",)] * 3 + [("waiting",)] * 2
    assert integrations.read("acme", b.cursor).messages == []
    assert sent(integrations, "status") == [("read",)] * 5
    assert integrations.read("acme", None) == integrations.read("acme", b.cursor)
    for bad in ("-1", "x", "٣", "9" * 30, ""):
        with pytest.raises(RefusedError, match="cursor"):
            integrations.read("acme", bad)


def test_it_goes_only_if_the_app_commits(integrations):
    pair(integrations)
    with pytest.raises(ZeroDivisionError), integrations.engine.begin() as c:
        integrations.send(c, "acme", receipt, Receipt(re="e", status="sent"))
        raise ZeroDivisionError
    assert integrations.read("acme", "0").messages == []


def test_a_slow_commit_is_never_skipped(integrations):
    """A later message must not become visible before an earlier one."""
    start = pair(integrations)["cursor"]
    sent = threading.Event()

    def slow():
        with integrations.engine.begin() as c:
            integrations.send(c, "acme", receipt, Receipt(re="1", status="sent"), id="slow")
            sent.set()
            time.sleep(0.4)

    def fast():
        sent.wait()
        with integrations.engine.begin() as c:
            integrations.send(c, "acme", receipt, Receipt(re="2", status="sent"), id="fast")

    ts = [threading.Thread(target=f) for f in (slow, fast)]
    [t.start() for t in ts]
    got, cur = [], start
    while any(t.is_alive() for t in ts) or len(got) < 2:
        p = integrations.read("acme", cur)
        got += [e["id"] for e in p.messages]
        cur = p.cursor
        time.sleep(0.02)
    assert got == ["slow", "fast"]


def test_an_old_message_is_not_delivered_and_they_are_told(integrations):
    pair(integrations)
    with integrations.engine.begin() as c:
        integrations.send(c, "acme", receipt, Receipt(re="1", status="sent"), id="old")
        c.execute(update(integrations.t.bridge_outgoing).values(at=now(days=8)))
        integrations.send(c, "acme", receipt, Receipt(re="2", status="sent"), id="new")
    p = integrations.read("acme", "0")
    assert [e["id"] for e in p.messages] == ["new"] and p.missed


def test_we_ask_and_they_answer_without_an_address(integrations):
    got = []
    integrations.on_answer(still_true)(lambda c, m: got.append((m.re, m.data.still)))
    pair(integrations)
    with integrations.engine.begin() as c:
        q = integrations.send(c, "acme", still_true, About(re="e1"))
    asked = integrations.read("acme", "0").messages
    assert asked[0]["id"] == q and asked[0]["data"] == {"re": "e1"}
    wire = still_true.wire + "_answer"
    with pytest.raises(RefusedError, match="nothing was asked"):
        integrations.receive("acme", wire, "made-up", {"still": True})
    assert integrations.receive("acme", wire, q, {"still": False})[1] is False
    assert integrations.receive("acme", wire, q, {"still": False})[1] is True
    with pytest.raises(RefusedError, match="differently"):
        integrations.receive("acme", wire, q, {"still": True})
    integrations.drain()
    assert got == [(q, False)]
    with integrations.engine.begin() as c:
        late = integrations.send(c, "acme", still_true, About(re="e2"))
        c.execute(update(integrations.t.bridge_outgoing).values(at=now(hours=2)))
    with pytest.raises(RefusedError, match="too late"):
        integrations.receive("acme", wire, late, {"still": True})


# --- one system never sees another's ---


def test_two_businesses_are_apart(integrations):
    pair(integrations), pair(integrations, "other")
    (
        say(integrations, "same"),
        say(integrations, "same", name="other"),
    )  # the same id is nobody's collision
    with integrations.engine.begin() as c:
        q = integrations.send(c, "acme", still_true, About(re="same"))
    assert integrations.read("other", "0").messages == []
    with pytest.raises(RefusedError, match="nothing was asked"):
        integrations.receive("other", still_true.wire + "_answer", q, {"still": True})


# --- what may pass ---


def test_only_what_was_allowed_passes(integrations):
    pair(integrations, allow=[enrolled, receipt])
    say(integrations)
    with pytest.raises(RefusedError, match="not allowed"):
        say(integrations, "o1", {"name": "shoe"}, kind=order)
    with integrations.engine.begin() as c:
        with pytest.raises(RefusedError, match="not allowed"):
            integrations.send(c, "acme", still_true, About(re="e1"))
        with pytest.raises(ValueError, match="does not speak"):
            stranger = Protocol("other/1", roles=("a", "b"))
            integrations.invite(c, "x", allow=[stranger.event("e", by="a")])


def test_more_may_pass_later_without_pairing_again(integrations):
    integrations.on(order)(lambda c, m: Count(left=3))
    p = pair(integrations, allow=[outreach])
    with integrations.engine.begin() as c:
        integrations.allow(c, "acme", [outreach, stock])
        integrations.send(c, "acme", count, Item(name="shoe"), id="q")
    assert who(integrations, p) == "acme"  # the same key
    assert say(integrations, "o1", {"name": "shoe"}, kind=order)[0] == {"left": 3}
    with integrations.engine.begin() as c:
        integrations.allow(c, "acme", [outreach])  # taken back: what waited is not given either
    page = integrations.read("acme", "0")
    assert page.messages == [] and page.missed
    with pytest.raises(RefusedError, match="not allowed"):
        integrations.receive("acme", count.wire + "_answer", "q", {"left": 1})


def test_every_combination_over_one_integration(db):
    """Either side says, asks or requests: six kinds, and nothing in the floor knows which."""
    got = []
    p = Protocol("all/1", roles=("system", "app"))
    kinds = {
        (by, what): getattr(p, what)(
            f"{by}_{what}", by=by, data=Item, **({} if what == "event" else {"answer": Count})
        )
        for by in p.roles
        for what in ("event", "query", "request")
    }
    app, engine = make(db, {p: "app"}), db[0]
    app.on(kinds["system", "event"])(lambda c, m: got.append(m.kind.name))
    for what in ("query", "request"):
        app.on(kinds["system", what])(lambda c, m: Count(left=len(m.data.name)))
        app.on_answer(kinds["app", what])(lambda c, m: got.append((m.kind.name, m.data.left)))
    with engine.begin() as c:
        app.pair(c, app.invite(c, "acme", allow=[p], trial=False), PUBLIC)
    for what in ("event", "query", "request"):
        kind = kinds["system", what]
        out = app.receive("acme", kind.wire, what, {"name": "shoe"}, now())[0]
        assert out == ({"status": "accepted"} if what == "event" else {"left": 4})
        with engine.begin() as c:
            app.send(c, "acme", kinds["app", what], Item(name="x"), id=f"app_{what}")
    said = app.read("acme", "0").messages
    assert [m["id"] for m in said] == ["app_event", "app_query", "app_request"]
    for m in said[1:]:
        app.receive("acme", m["type"] + "_answer", m["id"], {"left": 7})
    app.drain()
    assert got == ["system_event", ("app_query", 7), ("app_request", 7)]


def test_each_layer_knows_only_the_ones_below():
    """The order that keeps a new protocol, door or app from touching the rest."""
    here = Path(__file__).parent.parent / "src/meydan/integrations"
    below = {
        "errors": set(),
        "protocol": set(),
        "peers": {"errors"},
        "mailbox": set(),
        "core": {"errors", "protocol", "peers", "mailbox"},
        "page": {"protocol"},
        "web": {"errors", "core", "mailbox", "page"},
        "client": {"errors", "protocol"},
        "touchpoints": {"core", "errors", "protocol"},  # on top: nothing below knows of it
    }
    files = {str(f.relative_to(here))[:-3] for f in here.rglob("*.py") if f.stem != "__init__"}
    assert files == set(below)
    for name, may in below.items():
        text = (here / f"{name}.py").read_text()
        assert set(re.findall(r"from meydan\.integrations\.(\w+)", text)) <= may, name


# --- on trial ---


def test_a_trial_is_checked_and_recorded_but_never_reaches_the_app(integrations):
    seen = []
    integrations.on(enrolled)(lambda c, m: seen.append(m.id))

    @integrations.on_trial(enrolled)
    def sample(c, m):
        integrations.send(c, m.integration, receipt, Receipt(re=m.id, status="sent"))

    pair(integrations, trial=True)
    with pytest.raises(RefusedError):
        say(integrations, data={})
    say(integrations, "t1")
    integrations.drain()
    assert seen == [] and len(integrations.read("acme", "0").messages) == 1
    with integrations.engine.begin() as c:
        integrations.go_live(c, "acme")
    say(integrations, "t1"), say(integrations, "real")  # what was tried is not done afterwards
    integrations.drain()
    assert seen == ["real"]


def test_who_was_live_comes_back_live(integrations):
    assert pair(integrations, trial=None)["trial"] is True  # someone new
    with integrations.engine.begin() as c:
        integrations.go_live(c, "acme")
        integrations.cancel(c, "acme")
    assert pair(integrations, trial=None)["trial"] is False
    assert pair(integrations, trial=None, replaces=True)["trial"] is False
    assert pair(integrations, trial=True, replaces=True)["trial"] is True  # when asked to


# --- keeping and forgetting ---


def test_forgetting_keeps_the_ids(integrations):
    seen = []
    integrations.on(enrolled)(lambda c, m: seen.append(m.id))
    pair(integrations)
    say(integrations)
    integrations.drain()
    with integrations.engine.begin() as c:
        c.execute(update(integrations.t.bridge_events).values(received_at=now(days=40)))
    assert integrations.forget() == 1 and integrations.forget() == 0
    assert said(integrations, "event_id", "payload") == [("e1", {"type": enrolled.wire})]
    assert say(integrations)[1] is True
    integrations.drain()
    assert seen == ["e1"]


# --- next to plain connections ---


def test_plain_connections_go_on_as_before(db):
    """One worker, one table: a signed event of a plain connection, and an integration."""
    got, secret = [], new_secret()
    app = make(db, {outreach: "channel"}, secrets={"shop": secret},
               handlers={("shop", "paid"): lambda c, e: got.append((e.type, e.data))})  # fmt: skip
    app.on(enrolled)(lambda c, m: got.append((m.kind.wire, m.id)))
    p = pair(app, allow=[outreach])
    say(app)

    def post(name, head, kind):
        body = json.dumps({"type": kind, "data": {"n": 1}}).encode()
        with app.engine.begin() as c:
            return app.bridge.receive(c, name, head(body), body)

    post("shop", lambda b: headers(secret, b), "paid")
    post("shop", lambda b: headers(secret, b), enrolled.wire)  # not its to say: never handled
    with pytest.raises(RejectedError, match="unknown"):  # nor around the integration's own door
        post("acme", lambda b: signed(p, b), enrolled.wire)
    app.drain()
    assert sorted(got) == [(enrolled.wire, "e1"), ("paid", {"n": 1})]
    with app.engine.begin() as c:
        c.execute(update(app.t.bridge_events).values(received_at=now(days=40)))
    app.bridge.prune()
    kept = dict(said(app, "type", "payload"))
    assert kept["paid"]["data"] == {"n": 1}  # a plain connection's payload is the app's to keep


def test_a_plain_connection_is_not_taken_over_by_an_invitation(integrations):
    with integrations.engine.begin() as c:
        connections.ensure(c, integrations.t, "acme")
        connections.generate_secret(c, integrations.t, KEYRING, "acme")
    with pytest.raises(RefusedError, match="already connected"):
        pair(integrations)


# --- how they are doing ---


def test_health_says_what_is_wrong(integrations):
    def health():
        [h] = integrations.health()
        return h.state, h.ok, h.why

    p = pair(integrations, trial=True)
    assert health() == ("trial", True, None)
    with integrations.engine.begin() as c:
        integrations.go_live(c, "acme")
        integrations.send(c, "acme", receipt, Receipt(re="e", status="sent"))
    assert health() == ("live", True, None)
    o, e = integrations.t.bridge_outgoing, integrations.t.bridge_events
    with integrations.engine.begin() as c:
        c.execute(update(o).values(at=now(minutes=6)))
    state, ok, why = health()
    assert (state, ok) == ("live", False) and "come to read" in why
    integrations.read("acme", str(integrations.box.last(integrations.engine.connect(), "acme")))
    assert health()[1]
    integrations.on(enrolled)(lambda c, m: None)
    say(integrations)
    with integrations.engine.begin() as c:
        c.execute(update(e).values(received_at=now(minutes=6)))
    assert "has not handled" in health()[2]
    with pytest.raises(NotConnectedError):
        who(integrations, p, new_keypair()[0])
    [h] = integrations.health()
    assert (h.to_handle, h.unread, h.refused) == (1, 0, 1) and h.seen_at
    with integrations.engine.begin() as c:
        connections.set_status(c, integrations.t, "acme", False)
    assert health() == ("off", True, None)
    with pytest.raises(NotConnectedError, match="switched off"):
        say(integrations, "e2")
    with integrations.engine.begin() as c:
        connections.set_status(c, integrations.t, "acme", True)
        integrations.cancel(c, "acme")
    assert health()[:2] == ("ended", True)


def test_characters_the_database_cannot_hold_are_refused(integrations):
    pair(integrations)
    for bad in ({"id": "a\x00b"}, {"data": {**PERSON, "name": "a\x00b"}}):
        with pytest.raises(RefusedError):
            say(integrations, **bad)


# --- definitions ---


def test_a_definition_that_makes_no_sense_fails_at_once(integrations):
    p = Protocol("x/1", roles=("a", "b"))
    p.event("e", by="a")
    for bad in (
        lambda: Protocol("x", roles=("a", "b")),
        lambda: Protocol("x/1", roles=("a", "a")),
        lambda: p.event("e", by="a"),
        lambda: p.event("f", by="c"),
        lambda: p.event("f_answer", by="a"),
        lambda: integrations.on(receipt),
        lambda: integrations.on_answer(receipt),
    ):
        with pytest.raises(ValueError):
            bad()


def test_the_page_for_a_developer_names_everything():
    page = outreach.describe("source")
    assert "You send `outreach/1.enrolled`" in page
    assert "You receive `outreach/1.receipt`" in page and "Answer with the same `type`" in page
    assert "You receive `outreach/1.enrolled`" in outreach.describe("channel")

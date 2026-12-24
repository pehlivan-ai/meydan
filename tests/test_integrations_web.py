"""The integrations' HTTP door, met the way an external system meets it: with only a link, a key
pair and signed requests (meydan.integrations.client stands in for the system)."""

import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_integrations import (
    PERSON,
    About,
    Person,
    Receipt,
    Truth,
    enrolled,
    integrations,  # noqa: F401
    outreach,
    receipt,
    still_true,
)

from meydan.bridge import headers
from meydan.integrations import NotConnectedError, RefusedError
from meydan.integrations.client import Client
from meydan.integrations.web import routes


@pytest.fixture
def host(integrations):  # noqa: F811
    @integrations.on(enrolled)
    def reach(c, m):
        integrations.send(c, m.integration, receipt, Receipt(re=m.id, status="sent"))

    app = FastAPI()
    app.include_router(routes(integrations), prefix="/link")
    with TestClient(app) as http:
        yield integrations, http


def invite(integrations, **kw):  # noqa: F811
    with integrations.engine.begin() as c:
        return integrations.invite(c, "acme", **{"trial": False, "allow": [outreach], **kw})


def connect(host, **kw) -> Client:
    integrations, http = host  # noqa: F811
    return Client.pair("/link", invite(integrations, **kw), http=http)


def test_from_the_link_to_the_end(host):
    integrations, http = host  # noqa: F811
    code = invite(integrations, trial=None)
    for _ in range(2):  # reading it does not use it
        r = http.get(f"/link/invite/{code}")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    for needed in (code, "http://testserver/link/pair", enrolled.wire, receipt.wire, "v2a,"):
        assert needed in r.text
    me = Client.pair("/link", code, http=http)
    assert http.get(f"/link/invite/{code}").status_code == 404
    with pytest.raises(RefusedError, match="unknown, used"):
        Client.pair("/link", code, http=http)

    me.say(enrolled, Person(**PERSON), id="t1")
    assert me.read() == []  # on trial: accepted, and nobody was reached
    with integrations.engine.begin() as c:
        integrations.go_live(c, "acme")
    me.say(enrolled, Person(**PERSON), id="e1")
    me.say(enrolled, Person(**PERSON), id="e1")
    integrations.drain()
    with integrations.engine.begin() as c:
        integrations.send(c, "acme", still_true, About(re="e1"))
    [got, question] = me.read()
    assert got["type"] == receipt.wire and got["data"] == {"re": "e1", "status": "sent"}
    me.answer(question, Truth(still=True))
    assert me.read() == []
    me.call("cancel", {})
    with pytest.raises(NotConnectedError):
        me.read()
    assert integrations.health()[0].state == "ended"


def test_only_what_is_allowed_is_shown(host):
    integrations, http = host  # noqa: F811
    page = http.get(f"/link/invite/{invite(integrations, allow=[enrolled])}").text
    assert enrolled.wire in page and receipt.wire not in page
    me = connect(host, allow=[enrolled])
    who = me.keys.integration
    sign = headers(None, b"", signing_key=me.keys.signing_key, endpoint_id=f"{who}/protocols")
    [p] = http.get("/link/protocols", headers={"x-integration": who, **sign}).json()["protocols"]
    assert [m["type"] for m in p["messages"]] == [enrolled.wire]


def test_the_door_is_shut_to_strangers_and_nonsense(host):
    _, http = host
    me = connect(host)
    for path in ("send", "read", "cancel"):
        for head in ({}, {"x-integration": me.keys.integration}, {"x-integration": "x"}):
            assert http.post(f"/link/{path}", json={}, headers=head).status_code == 401
    assert http.post("/link/send", content=b"x" * 300_000).status_code == 413
    for body in (b"", b"[]", b'{"code":1}', b'{"code":"x","key":"y"}'):
        assert http.post("/link/pair", content=body).status_code == 400
    for path, body in (
        ("send", {}),
        ("send", {"type": "x", "id": "1"}),
        ("send", {"type": enrolled.wire, "id": "1", "at": "yesterday"}),
        ("send", {"type": enrolled.wire, "id": "1", "phone": "x"}),
        ("send", {"type": enrolled.wire, "re": "1"}),
        ("read", {"after": 7}),
        ("read", {"limit": "many"}),
        ("cancel", {"x": 1}),
    ):
        with pytest.raises(RefusedError):
            me.call(path, body)


def test_a_read_waits_until_there_is_something(host):
    integrations, _ = host  # noqa: F811
    me = connect(host)

    def do(f):
        with integrations.engine.begin() as c:
            f(c)

    def timed(wait, then=None):
        if then:
            threading.Timer(0.6, do, (then,)).start()
        start = time.monotonic()
        return me.read(wait), time.monotonic() - start

    assert timed(0)[1] < 0.4
    got, took = timed(1)
    assert got == [] and 0.9 < took < 2
    got, took = timed(20, lambda c: integrations.send(c, "acme", still_true, About(re="e1")))
    assert [m["type"] for m in got] == [still_true.wire] and 0.5 < took < 2
    start = time.monotonic()
    threading.Timer(0.6, do, (lambda c: integrations.cancel(c, "acme"),)).start()
    with pytest.raises(NotConnectedError):  # a cancel is heard too
        me.read(wait=20)
    assert time.monotonic() - start < 2

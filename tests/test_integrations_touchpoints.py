"""A touchpoint is written once: what the external system is asked to say follows from it."""

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_integrations import make, pair, sent

from meydan.channels.base import TemplateUpdate
from meydan.integrations import RefusedError
from meydan.integrations.client import Client
from meydan.integrations.touchpoints import TouchpointNews, When
from meydan.integrations.web import routes
from meydan.runtime import templates
from meydan.touchpoints import Button, Touchpoint, Touchpoints, Words

FAMILY = Touchpoint(
    "welcome_family", "utility", purpose="Someone's child enrolled.",
    words={"en": Words("Hello {{1}}, {{2}} is in.", examples={"1": "Ada", "2": "Lin"})},
)  # fmt: skip
GROWN_UP = Touchpoint(
    "welcome", "utility", purpose="Someone enrolled.",
    words={"en": Words("Hello {{name}}, you are in.", examples={"name": "Ada"})},
)  # fmt: skip
MOVED = Touchpoint("moved", "utility", words={"en": Words("Your lesson moved to {{hour}}.")})
WHEN = {
    "welcome_family": When("enrolled", {"1": "name", "2": "attendee"}, sending=True),
    "welcome": When("enrolled", sending=True),
}
ADA = {"person": "p1", "phone": "+15550000001", "name": "Ada"}


def news(db, points=(FAMILY, GROWN_UP), when=WHEN, deliver=None, **kw):
    went = []
    out = TouchpointNews(
        Touchpoints(db[1], points), when, protocol="school/1", roles=("records", "secretary"),
        language="en", deliver=deliver or (lambda c, phone, m: went.append((phone, m))),
    )  # fmt: skip
    app = make(db, {out.protocol: "secretary"})
    out.join(app)
    pair(app, allow=[out.protocol], **kw)
    return out, app, went


def tell(app, id, data, event="enrolled"):
    app.receive("acme", f"school/1.{event}", id, data, datetime.now(UTC))
    app.drain()
    return sent(app, "data")[-1][0] if sent(app, "data") else None


def meta_says(db, name, status, body=None):
    with db[0].begin() as c:
        templates.record(c, db[1], TemplateUpdate(
            channel="whatsapp", account="a", name=name, language="en", status=status, body=body,
            at=datetime.now(UTC)))  # fmt: skip


def test_what_was_given_picks_the_touchpoint(db):
    _, app, went = news(db)
    said = tell(app, "e1", {**ADA, "attendee": "Lin"})
    assert (said["re"], said["touchpoint"], said["state"]) == ("e1", "welcome_family", "queued")
    assert said["words"] is None
    tell(app, "e2", ADA)
    assert [(phone, m.touchpoint, m.text) for phone, m in went] == [
        (ADA["phone"], "welcome_family", "Hello Ada, Lin is in."),
        (ADA["phone"], "welcome", "Hello Ada, you are in."),
    ]
    for wrong in ({**ADA, "phone": "555"}, {**ADA, "name": "a\nb"}, {**ADA, "name": ""}):
        with pytest.raises(RefusedError):
            tell(app, "bad", wrong)
    with pytest.raises(RefusedError, match="name"):
        tell(app, "bad", {k: v for k, v in ADA.items() if k != "name"})


def test_nothing_goes_on_trial_or_switched_off_but_it_says_what_would(db):
    _, app, went = news(db, trial=True)
    said = tell(app, "t1", ADA)
    assert said["state"] == "not_sent" and "trial" in said["why"]
    assert said["words"] == "Hello Ada, you are in."
    with app.engine.begin() as c:
        app.go_live(c, "acme")
    app.handler("school/1.enrolled")  # live now, but one of them is switched off
    assert tell(app, "e1", ADA)["state"] == "queued"
    assert len(went) == 1


def test_one_that_is_switched_off(db):
    _, app, went = news(db, when={**WHEN, "welcome": When("enrolled")})
    said = tell(app, "e1", ADA)
    assert (said["state"], said["why"]) == ("not_sent", "this touchpoint is switched off")
    assert said["words"] == "Hello Ada, you are in." and went == []


def test_its_template_decides_too(db):
    n, app, went = news(db)
    with app.engine.begin() as c:
        assert {(s.name, s.ready, s.why) for s in n.status(c)} == {
            ("welcome", False, "its template is not at WhatsApp yet"),
            ("welcome_family", False, "its template is not at WhatsApp yet"),
        }
    meta_says(db, "welcome", "PENDING")
    assert tell(app, "e1", ADA)["state"] == "waiting" and len(went) == 1  # held by the sender
    meta_says(db, "welcome", "REJECTED")
    said = tell(app, "e2", ADA)
    assert said["state"] == "not_sent" and "REJECTED" in said["why"] and len(went) == 1
    meta_says(db, "welcome", "APPROVED", "Hello {{name}}, you are in.")
    meta_says(db, "welcome_family", "APPROVED", "Something else")
    with app.engine.begin() as c:
        by = {s.name: s for s in n.status(c)}
    assert by["welcome"].ready and by["welcome"].fields == ["name"]
    assert by["welcome_family"].why == "its template says something else at WhatsApp"
    assert '"name": "welcome"' in n.template("welcome")


def test_the_app_may_refuse_and_nothing_is_left_half_done(db):
    def no(conn, phone, m):
        meta = db[1].bridge_rejections
        conn.execute(meta.insert().values(connection="x", status=400, reason="half"))
        raise RefusedError("they asked not to be written to")

    _, app, _ = news(db, deliver=no)
    said = tell(app, "e1", ADA)
    assert (said["state"], said["why"]) == ("not_sent", "they asked not to be written to")
    with db[0].connect() as c:
        assert c.execute(db[1].bridge_rejections.select()).all() == []


def test_a_new_touchpoint_needs_nothing_at_the_external_system(db):
    """Connected with one; the Meydan App starts again with two more. The same connection hears
    what is wanted now, and may say it."""
    _, app, _ = news(db, points=[GROWN_UP], when={"welcome": WHEN["welcome"]})
    n = TouchpointNews(
        Touchpoints(db[1], [FAMILY, GROWN_UP, MOVED]), {**WHEN, "moved": When("lesson_moved")},
        protocol="school/1", roles=("records", "secretary"), language="en",
        deliver=lambda *a: None,
    )  # fmt: skip
    app = make(db, {n.protocol: "secretary"})
    n.join(app)
    web = FastAPI()
    web.include_router(routes(app), prefix="/link")
    with app.engine.begin() as c:
        code = app.invite(c, "again", allow=[n.protocol])
        assert set(app.spoken(c, "acme")) >= {"school/1.enrolled", "school/1.lesson_moved"}
    with TestClient(web) as http:
        page = http.get(f"/link/invite/{code}").text
        assert "lesson_moved" in page and "Someone's child enrolled." in page
        system = Client.pair("/link", code, http=http)
        [status, _] = [
            system.call("send", {"type": "school/1.touchpoints", "id": i, "data": {}})
            for i in ("q1", "q2")
        ]
    assert {s["name"] for s in status["touchpoints"]} == {"welcome", "welcome_family", "moved"}
    data = tell(app, "m1", {"person": "p", "phone": "+15550000001", "hour": "5"}, "lesson_moved")
    assert data["touchpoint"] == "moved"


@pytest.mark.parametrize(
    ("points", "when", "why"),
    [
        ([Touchpoint("a", "utility", words={"en": Words("Yes?", buttons=(Button("y", "Yes"),))})],
         {"a": When("e")}, "buttons"),
        ([Touchpoint("a", "utility", words={"en": Words("{{1}}")})], {"a": When("e")}, "field"),
        ([Touchpoint("a", "utility", words={"en": Words("{{x}}")}),
          Touchpoint("b", "utility", words={"en": Words("{{y}}")})],
         {"a": When("e"), "b": When("e")}, "which one"),
        ([Touchpoint("a", "utility", words={"en": Words("{{x}}")})],
         {"a": When("e", {"z": "x"})}, "no blank z"),
    ],
)  # fmt: skip
def test_a_mistake_is_found_when_the_app_starts(db, points, when, why):
    with pytest.raises(ValueError, match=why):
        news(db, points=points, when=when)

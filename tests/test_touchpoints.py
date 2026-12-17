"""meydan.touchpoints: the moments an app speaks to people, written once, sent on any channel.

A real Postgres. The app here is a club: a class reminder and a spot that opened. Fake data only:
this is a public repository.
"""

from datetime import UTC, datetime

import pytest
from conftest import FakeChannel, msg, receive, runtime
from sqlalchemy import select

from meydan.channels.base import Outbound, TemplateUpdate
from meydan.runtime import templates
from meydan.touchpoints import (
    Button,
    LinkButton,
    Touchpoint,
    TouchpointError,
    Touchpoints,
    Words,
)

SPOT = Touchpoint(
    "spot_open", "utility", purpose="a spot opened in a class they waited for",
    words={"en": Words(
        "A spot opened in {{class_name}} on {{day}}. Do you want it?",
        buttons=(Button("take", "I'll take it"), Button("pass", "Pass it on")),
        examples={"class_name": "Pilates", "day": "Tuesday 19:00"},
    )},
)  # fmt: skip
PAID = Touchpoint(
    "paid", "utility",
    words={"en": Words("Paid: {{what}}.", link=LinkButton("See it", "https://example.com/o/{{suffix}}"),
                       examples={"what": "October"})},
)  # fmt: skip
NOTE = Touchpoint("note", "utility", words={"en": Words("See you, {{name}}.")}, template=None)


async def nothing(turn):
    return []


def test_a_touchpoint_becomes_its_template_with_its_words_and_titles():
    points = Touchpoints(None, [SPOT, NOTE])  # type: ignore[arg-type]
    m = points.message("spot_open", "en", {"class_name": "Pilates", "day": "Tuesday", "x": 1},
                       answers={"take": "t:1", "pass": "t:2"})  # fmt: skip
    assert (m.kind, m.template, m.touchpoint) == ("template", "spot_open", "spot_open")
    assert m.text == "A spot opened in Pilates on Tuesday. Do you want it?"
    assert m.params == {"class_name": "Pilates", "day": "Tuesday"}  # only its blanks
    assert (m.buttons, m.titles) == (("t:1", "t:2"), ("I'll take it", "Pass it on"))
    free = points.message("note", "en", {"name": "Ada"})  # no template: free-form only
    assert (free.kind, free.text, free.touchpoint) == ("text", "See you, Ada.", "note")
    with pytest.raises(TouchpointError) as blanks:
        points.message(
            "spot_open", "en", {"class_name": "Pilates"}, answers={"take": "a", "pass": "b"}
        )
    with pytest.raises(TouchpointError) as answers:
        points.message("spot_open", "en", {"class_name": "P", "day": "T"}, answers={"take": "a"})
    with pytest.raises(TouchpointError) as language:
        points.message("note", "tr", {"name": "Ada"})
    assert [e.value.reason for e in (blanks, answers, language)] == [
        "blanks", "answers", "language",
    ]  # fmt: skip


def test_its_whatsapp_template_is_made_from_it():
    points = Touchpoints(None, [SPOT, PAID])  # type: ignore[arg-type]
    spot = points.whatsapp_payload("spot_open", "en")
    assert spot["category"] == "UTILITY" and spot["parameter_format"] == "NAMED"
    body, buttons = spot["components"]
    assert body["text"] == SPOT.words["en"].body
    assert body["example"]["body_text_named_params"][0] == {
        "param_name": "class_name", "example": "Pilates",
    }  # fmt: skip
    assert [b["text"] for b in buttons["buttons"]] == ["I'll take it", "Pass it on"]
    [link] = points.whatsapp_payload("paid", "en")["components"][1]["buttons"]
    assert link["type"] == "URL" and link["url"] == "https://example.com/o/{{1}}"


def test_one_place_in_the_database_and_where_metas_copy_drifted(db):
    engine, t = db
    points = Touchpoints(t, [SPOT, NOTE])
    with engine.begin() as c:
        assert points.sync(c) == 2
        assert points.sync(c) == 0  # unchanged: nothing written
        rows = c.execute(select(t.touchpoints.c.name, t.touchpoints.c.template)).all()
        assert sorted(tuple(r) for r in rows) == [("note", None), ("spot_open", "spot_open")]
        templates.record(c, t, TemplateUpdate(
            "whatsapp", "waba", "spot_open", "en", datetime.now(UTC), status="APPROVED",
            body="A spot opened in {{class_name}}.", buttons=("I'll take it", "Pass it on"),
        ))  # fmt: skip
        [drift] = points.drift(c)
    assert (
        drift["touchpoint"] == "spot_open" and drift["theirs"] == "A spot opened in {{class_name}}."
    )


async def test_in_the_window_a_touchpoint_in_review_goes_free_form_with_its_own_titles(db):
    channel = FakeChannel()
    rt = runtime(db, nothing, channel)
    points = Touchpoints(rt.t, [SPOT])
    with rt.engine.begin() as c:  # in review at Meta, which hasn't described its buttons
        templates.record(c, rt.t, TemplateUpdate(
            "whatsapp", "waba", "spot_open", "en", datetime.now(UTC), status="PENDING",
        ))  # fmt: skip
    receive(rt, [msg("n1", "hi", datetime.now(UTC))])
    m = points.message("spot_open", "en", {"class_name": "Pilates", "day": "Tuesday"},
                       answers={"take": "t:1", "pass": "t:2"})  # fmt: skip
    with rt.engine.begin() as c:
        conversation = c.scalar(select(rt.t.inbox.c.conversation_id))
        rt.enqueue(c, channel="whatsapp", conversation_id=conversation, from_number="222",
                   to="+905550000001", messages=[m])  # fmt: skip
    await rt.send_once()
    o = rt.t.outbox
    with rt.engine.connect() as c:
        row = c.execute(select(o.c.status, o.c.message)).one()
    assert row.status == "sent" and row.message["kind"] == "choices"
    assert [x["title"] for x in row.message["choices"]] == ["I'll take it", "Pass it on"]
    assert row.message["touchpoint"] == "spot_open"


# A picture above the words (a different one each time), and a template approved at Meta with
# numbered parameters: both are a touchpoint's own words.
SCHEDULE = Touchpoint(
    "coach_schedule", "utility", purpose="each evening, a coach's lessons tomorrow, as a picture",
    words={"en": Words("Hello {{1}}, your lessons tomorrow.", examples={"1": "Sam"},
                       header="image")},
)  # fmt: skip


def test_an_image_header_carries_its_picture_and_never_goes_without_it():
    points = Touchpoints(None, [SCHEDULE, NOTE])  # type: ignore[arg-type]
    fallback = Outbound.text_message("Tomorrow: 10:00 Pilates")
    m = points.message("coach_schedule", "en", {"1": "Sam"}, media="k1", ref="r",
                       recall="[schedule]", fallback=fallback)  # fmt: skip
    assert (m.kind, m.template, m.media, m.params) == ("template", "coach_schedule", "k1",
                                                        {"1": "Sam"})  # fmt: skip
    assert (m.text, m.recall, m.fallback) == ("Hello Sam, your lessons tomorrow.", "[schedule]",
                                              fallback)  # fmt: skip
    with pytest.raises(TouchpointError) as no_picture:
        points.message("coach_schedule", "en", {"1": "Sam"})
    with pytest.raises(TouchpointError) as stray:
        points.message("note", "en", {"name": "Ada"}, media="k1")
    assert (no_picture.value.reason, stray.value.reason) == ("media", "media")


def test_a_free_form_touchpoint_with_a_picture_is_the_picture_with_its_words():
    loose = Touchpoint("poster", "utility", template=None,
                       words={"en": Words("Open day: {{day}}", header="image")})  # fmt: skip
    m = Touchpoints(None, [loose]).message("poster", "en", {"day": "Sat"}, media="k2")  # type: ignore[arg-type]
    assert (m.kind, m.media, m.caption, m.touchpoint) == ("image", "k2", "Open day: Sat", "poster")


def test_numbered_blanks_make_a_positional_template_with_its_header():
    points = Touchpoints(None, [SCHEDULE, SPOT])  # type: ignore[arg-type]
    with pytest.raises(TouchpointError) as no_handle:
        points.whatsapp_payload("coach_schedule", "en")
    assert no_handle.value.reason == "media"
    p = points.whatsapp_payload("coach_schedule", "en", header_handle="4::aW1hZ2U=")
    assert p["parameter_format"] == "POSITIONAL"
    assert p["components"][0] == {"type": "HEADER", "format": "IMAGE",
                                  "example": {"header_handle": ["4::aW1hZ2U="]}}  # fmt: skip
    assert p["components"][1]["example"] == {"body_text": [["Sam"]]}
    assert points.whatsapp_payload("spot_open", "en")["parameter_format"] == "NAMED"


def test_one_kind_of_blank_numbered_without_gaps_or_the_app_does_not_start():
    for body in ("Hi {{1}}, see you {{day}}", "Hi {{2}}", "Hi {{1}} and {{3}}"):
        bad = Touchpoint("bad", "utility", words={"en": Words(body)})
        with pytest.raises(TouchpointError) as e:
            Touchpoints(None, [bad])  # type: ignore[arg-type]
        assert e.value.reason == "blanks"

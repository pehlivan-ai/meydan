"""meydan.forms: answers checked in code, kept by the app, the form completed once; a choice asked
in the chat and answered by a press. A real Postgres. Test data is fake: this is a public
repository.
"""

from dataclasses import replace

import pytest
from conftest import T0, FakeChannel, msg, receive, unavailable
from sqlalchemy import MetaData, create_engine, select, text

from meydan import forms as fm
from meydan.channels.base import Outbound
from meydan.runtime import Runtime, RuntimeConfig, define_tables
from meydan.runtime.expect import Expectations

PHONE = "+905550000201"
SIGNUP = fm.Form(
    name="demo.signup",
    fields=(
        fm.Field(key="name", kind="full_name", question={"en": "Your name and surname?"}),
        fm.Field(
            key="level",
            kind="choice",
            question={"en": "Your level?", "tr": "Seviyeniz?"},
            options=("Beginner", "Intermediate", "Advanced"),
        ),  # fmt: skip
        fm.Field(key="size", kind="choice", question={"en": "Shirt size?"}, options=("S", "M")),
        fm.Field(key="note", kind="text", question={"en": "Anything else?"}, required=False),
    ),
)


class Signups:
    """The app's side: answers kept in its own dict, what completing means recorded."""

    def __init__(self):
        self.kept: dict[str, dict[str, str]] = {}
        self.saved: list[tuple] = []
        self.completed: list[str] = []

    def answers(self, conn, subject):
        return self.kept.get(subject, {})

    def save(self, conn, subject, key, value, *, surface, by):
        self.kept.setdefault(subject, {})[key] = value
        self.saved.append((subject, key, value, surface, by))

    def on_complete(self, conn, subject):
        self.completed.append(subject)
        return [Outbound.text_message("You're in.")]


@pytest.fixture
def world():
    from conftest import URL

    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            c.execute(text("select 1"))
    except Exception as e:
        unavailable(f"no Postgres test database: {e}")
    md = MetaData()
    t = define_tables(md)
    md.drop_all(engine)
    md.create_all(engine)
    app = Signups()
    forms = fm.Forms(t, {SIGNUP.name: (SIGNUP, app)})
    cfg = RuntimeConfig(debounce_s=0, max_wait_s=0, chars_per_second=1e9, presence="instant")
    rt = Runtime(engine, t, FakeChannel(), lambda turn: [], cfg,
                 expect=Expectations(t, {fm.KIND: forms.handler()}))  # fmt: skip
    yield rt, forms, app
    md.drop_all(engine)
    engine.dispose()


def test_checks_are_code():
    name, level = SIGNUP.field("name"), SIGNUP.field("level")
    assert fm.check(name, "  Ada   Lovelace ") == "Ada Lovelace"
    for raw, why in (("Ada", "one_word"), ("", "required"), ("12 34", "one_word")):
        with pytest.raises(fm.Invalid) as e:
            fm.check(name, raw)
        assert e.value.reason == why
    assert fm.check(level, "INTERMEDIATE") == "Intermediate"
    assert fm.check(level, "3") == "Advanced"  # numbered, as plain text offers it
    with pytest.raises(fm.Invalid):
        fm.check(level, "pro")
    assert fm.fold("İRİS") == fm.fold("iris") == fm.fold("IRIS")


def test_a_form_is_plain_data_and_a_json_schema():
    assert fm.Form.model_validate(SIGNUP.model_dump()) == SIGNUP
    s = SIGNUP.json_schema("tr")
    assert s["required"] == ["name", "level", "size"]
    assert s["properties"]["level"]["enum"] == ["Beginner", "Intermediate", "Advanced"]
    assert s["properties"]["level"]["title"] == "Seviyeniz?"
    assert s["properties"]["name"]["title"] == "Your name and surname?"  # its only language
    with pytest.raises(ValueError):
        fm.Form(name="bad", fields=(fm.Field(key="x", kind="choice", question={"en": "?"}),))


def test_given_answers_are_the_apps_and_the_last_required_one_completes(world):
    rt, forms, app = world
    t = rt.t
    with rt.engine.begin() as conn:
        with pytest.raises(fm.Invalid):
            forms.give(conn, SIGNUP.name, "signup:1", "name", "Ada", surface="agent")
        assert app.saved == []  # nothing kept
        forms.give(conn, SIGNUP.name, "signup:1", "name", "Ada Lovelace", surface="agent")
        forms.give(conn, SIGNUP.name, "signup:1", "level", "2", surface="page")
        assert [f.key for f in forms.missing(conn, SIGNUP.name, "signup:1")] == ["size"]
        done = forms.give(conn, SIGNUP.name, "signup:1", "size", "m", surface="page")
        assert done.completed and done.value == "M" and done.replies[0].text == "You're in."
        again = forms.give(conn, SIGNUP.name, "signup:1", "note", "hi", surface="agent")
        assert not again.completed and app.completed == ["signup:1"]  # once
        kinds = conn.scalars(select(t.events.c.kind).order_by(t.events.c.id)).all()
        assert kinds.count("form.answered") == 4 and kinds.count("form.completed") == 1
        facts = conn.scalars(select(t.events.c.data)).all()
        assert all("value" not in d and "Ada" not in str(d) for d in facts)  # never the value


async def test_a_choice_is_asked_in_the_chat_and_a_press_answers_it_then_the_next(world):
    rt, forms, app = world
    receive(rt, [msg("w1", "hello", T0, sender=PHONE)])  # they wrote to us
    with rt.engine.begin() as conn:
        forms.give(conn, SIGNUP.name, "signup:2", "name", "Ada Lovelace", surface="agent")
        identity = conn.scalar(select(rt.t.identities.c.id).where(
            rt.t.identities.c.value == PHONE))  # fmt: skip
        asked = forms.ask(conn, SIGNUP.name, "signup:2", identity_id=identity,
                          channel="whatsapp")  # fmt: skip
    assert asked.kind == "choices" and [c.title for c in asked.choices] == [
        "Beginner", "Intermediate", "Advanced"]  # fmt: skip
    reply = {"id": asked.choices[2].id, "title": "Advanced"}
    inter = {"type": "button_reply", "button_reply": reply}
    press = replace(msg("p1", "Advanced", T0, sender=PHONE), kind="interactive",
                    payload={"id": "p1", "interactive": inter})  # fmt: skip
    out = receive(rt, [press])
    assert app.kept["signup:2"]["level"] == "Advanced"
    assert app.saved[-1][3] == "chat"
    with rt.engine.begin() as conn:
        # the next question went back as the press's answer: the size
        sent = conn.execute(select(rt.t.outbox.c.message).order_by(rt.t.outbox.c.created_at)).all()
    assert sent and sent[-1].message["text"].startswith("Shirt size?"), out
    replay = receive(rt, [replace(press, message_id="p2", payload={**press.payload, "id": "p2"})])
    assert app.kept["signup:2"]["level"] == "Advanced" and replay is not None  # answered once


def test_forms_kept_as_data_are_found_when_asked(world):
    rt, _, app = world
    kept = {SIGNUP.name: SIGNUP.model_dump()}  # say, rows an organizer edits

    def find(conn, name):
        return (fm.Form.model_validate(kept[name]), app) if name in kept else None

    forms = fm.Forms(rt.t, find)
    with rt.engine.begin() as conn:
        assert (
            forms.give(conn, SIGNUP.name, "s:9", "level", "1", surface="page").value == "Beginner"
        )
        with pytest.raises(fm.Invalid) as e:
            forms.give(conn, "demo.other", "s:9", "level", "1", surface="page")
        assert e.value.reason == "unknown_form"


def test_a_text_question_is_left_to_the_agent(world):
    rt, forms, app = world
    receive(rt, [msg("w2", "hello", T0, sender=PHONE)])
    with rt.engine.begin() as conn:
        identity = conn.scalar(select(rt.t.identities.c.id).where(
            rt.t.identities.c.value == PHONE))  # fmt: skip
        assert forms.ask(conn, SIGNUP.name, "signup:3", identity_id=identity,
                         channel="whatsapp") is None  # the name comes first: words  # fmt: skip


def test_with_an_agent_the_open_form_is_in_its_view_and_a_text_question_is_owed(world):
    """docs/forms.md, "With an agent": the next question is in the turn's view, with who asks
    it; begun or after the agent's answer, a text question is owed to the reply (meydan adds it
    when the reply asks nothing), a choice is not (buttons follow the reply)."""
    import uuid  # noqa: PLC0415

    from meydan.observe import TurnContext, turn_scope  # noqa: PLC0415

    rt, forms, app = world
    with rt.engine.begin() as conn:
        [line] = forms.context(conn, SIGNUP.name, "signup:4", title="Signup")
        assert "answered nothing yet" in line and '"Your name and surname?"' in line
        assert "you ask it" in line
        turn = TurnContext(uuid.uuid4(), uuid.uuid4(), None)
        with turn_scope(turn):
            forms.begin(conn, SIGNUP.name, "signup:4")
        [owed] = turn.owed
        assert owed.message.text == "Your name and surname?" and not owed.said("Great, go!")
        turn = TurnContext(uuid.uuid4(), uuid.uuid4(), None)
        with turn_scope(turn):
            forms.give(conn, SIGNUP.name, "signup:4", "name", "Ada Lovelace", surface="agent")
        assert turn.owed == []  # the level: a choice
        [line] = forms.context(conn, SIGNUP.name, "signup:4")
        assert "answered name" in line and "comes as buttons" in line
        for key, value in (("level", "Advanced"), ("size", "M")):
            forms.give(conn, SIGNUP.name, "signup:4", key, value, surface="page")
        assert forms.context(conn, SIGNUP.name, "signup:4") == []  # nothing required left


async def test_after_the_agents_answer_the_next_choice_goes_as_buttons_once(world):
    """The agent's tool gave the name: the level goes as buttons right after its reply, once,
    from the runtime the forms are bound to; `form.asked` says meydan asked it."""
    rt, forms, app = world

    async def nothing(turn):
        return []

    rt2 = Runtime(rt.engine, rt.t, FakeChannel(), nothing,
                  RuntimeConfig(debounce_s=0, max_wait_s=0, chars_per_second=1e9,
                                presence="instant"),
                  expect=Expectations(rt.t, {fm.KIND: forms.handler()}),
                  subscribers=forms.subscribers())  # fmt: skip
    forms.bind(rt2)
    receive(rt2, [msg("w5", "hello", T0, sender=PHONE)])
    await rt2.work_once()
    with rt2.engine.begin() as conn:
        cl, i = rt2.t.claims, rt2.t.inbox
        actor = conn.scalar(
            select(cl.c.actor_id).join(i, i.c.sender_identity_id == cl.c.identity_id).limit(1)
        )
        forms.give(conn, SIGNUP.name, "signup:5", "name", "Ada Lovelace", surface="agent",
                   by=actor)  # fmt: skip
        forms.give(conn, SIGNUP.name, "signup:5", "name", "Ada Lovelace", surface="agent",
                   by=actor)  # fmt: skip
    for _ in range(3):
        await rt2.bus_once()
    o, e = rt2.t.outbox, rt2.t.events
    with rt2.engine.connect() as conn:
        texts = [m["text"] for m in conn.scalars(select(o.c.message)).all()]
        asked = conn.scalars(select(e.c.data).where(e.c.kind == "form.asked")).all()
    assert sum(t.startswith("Your level?") for t in texts) == 1
    assert [a["key"] for a in asked] == ["level"]

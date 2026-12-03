"""Forms: an app's questions, asked on any surface, checked in code (docs/forms.md).

Experimental. meydan asks, checks and tells; the app keeps. A **form** is the app's questions
(`Form`, `Field`); its **subject** is the app's thing they are about ("registration:<id>"), and
the app's `Subject` says what is answered so far, keeps an answer where it belongs (its own row,
the person's profile) and decides what a complete form means. Which forms exist, and who builds
them, is the app's too.

- `give` checks one answer from any surface (an agent's tool, a page), has the app keep it, and
  calls `on_complete` once nothing required is missing.
- `ask` puts the next missing choice in the chat as buttons or a list, on a meydan expectation
  (kind `form`): a press is checked like any other (token, who was asked, in time, once), and
  `handler()` gives it, then asks the next. A text question is the agent's to ask.

With an agent (docs/forms.md, "With an agent"): `context` puts the open form in the turn's view;
after the agent's tool gives an answer (or `begin`), the next question is asked by its kind: a
text one is owed to this turn's reply (meydan.agent.owe), a choice goes as buttons right after
the reply (`subscribers`, `bind`).

Facts (meydan.bus) in the change's transaction, data {form, subject}: `form.answered` (+ key,
surface and by, never the value), `form.begun` (+ by), `form.completed`, `form.asked` (+ key: a
choice meydan asked after the agent's reply).
"""

import asyncio
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import Connection

import meydan.runtime  # noqa: F401 (first: meydan.bus and meydan.runtime import each other)
from meydan.bus import DomainEvent, Later, Subscriber, emit
from meydan.channels.base import Choice, Outbound
from meydan.runtime import expect
from meydan.runtime.identity import Routed
from meydan.runtime.tables import RuntimeTables

KIND = "form"  # the expectations a chat question waits on
AGENT = "agent"  # the surface of an agent's tool: its next question is asked with the reply


class Kind(StrEnum):
    TEXT = "text"
    FULL_NAME = "full_name"  # at least two words
    CHOICE = "choice"


class Field(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    kind: Kind
    question: dict[str, str]  # language -> words: {"tr": "Seviyeniz?"}
    options: tuple[str, ...] = ()  # a choice's options, as kept and shown
    required: bool = True
    max_length: int = 200

    def ask(self, language: str) -> str:
        return self.question.get(language) or next(iter(self.question.values()))


class Form(BaseModel):
    """The questions, in order. Plain data: a form an organizer edits can be kept as JSON
    (`model_dump`) and read back (`Form.model_validate`)."""

    model_config = ConfigDict(frozen=True)

    name: str
    fields: tuple[Field, ...]

    @model_validator(mode="after")
    def _sound(self) -> "Form":
        keys = [f.key for f in self.fields]
        if len(set(keys)) != len(keys):
            raise ValueError(f"form {self.name}: a key used twice")
        if any(f.kind == Kind.CHOICE and not f.options for f in self.fields):
            raise ValueError(f"form {self.name}: a choice without options")
        return self

    def field(self, key: str) -> Field:
        for f in self.fields:
            if f.key == key:
                return f
        raise Invalid("unknown_field")

    def missing(self, answers: Mapping[str, Any]) -> list[Field]:
        """Required fields with no answer, in order."""
        return [f for f in self.fields if f.required and answers.get(f.key) in (None, "")]

    def json_schema(self, language: str) -> dict[str, Any]:
        """A flat JSON Schema object (what agent protocols such as MCP elicitation take)."""
        props: dict[str, Any] = {}
        for f in self.fields:
            limit = {"enum": list(f.options)} if f.options else {"maxLength": f.max_length}
            props[f.key] = {"title": f.ask(language), "type": "string", **limit}
        required = [f.key for f in self.fields if f.required]
        return {"type": "object", "properties": props, "required": required}


class Invalid(Exception):  # noqa: N818 (an answer's verdict, not the code's failure)
    """Not an answer: `reason` is a code (required, too_long, one_word, not_an_option,
    unknown_field, unknown_form) the app puts in its own words."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def fold(s: str) -> str:
    """Case folded, every i (dotted or dotless) one letter, outer spaces gone: how options
    match, in Turkish and English alike."""
    return s.replace("İ", "i").replace("I", "i").replace("ı", "i").casefold().strip()


def check(f: Field, raw: Any) -> str:
    """The value to keep, or Invalid. A choice takes its option's words in any case, or its
    number ("2"), and keeps the option as written."""
    text = " ".join(str(raw or "").split())
    if not text:
        raise Invalid("required")
    if f.kind == Kind.CHOICE:
        if text.isdigit() and 1 <= int(text) <= len(f.options):
            return f.options[int(text) - 1]
        found = [o for o in f.options if fold(o) == fold(text)]
        if not found:
            raise Invalid("not_an_option")
        return found[0]
    if len(text) > f.max_length:
        raise Invalid("too_long")
    if f.kind == Kind.FULL_NAME:
        words = text.split()
        if len(words) < 2 or not all(any(c.isalpha() for c in w) for w in words):
            raise Invalid("one_word")
    return text


class Subject(Protocol):
    """The app's side of a form. Each runs in the change's transaction."""

    def answers(self, conn: Connection, subject: str) -> Mapping[str, Any]:
        """What is answered so far (from the app's own row, the person's profile)."""
        ...

    def save(self, conn: Connection, subject: str, key: str, value: str, *, surface: str,
             by: uuid.UUID | None) -> None:  # fmt: skip
        """Keep one checked answer where it belongs."""
        ...

    def on_complete(self, conn: Connection, subject: str) -> Sequence[Outbound]:
        """Nothing required is missing: do what that means (open a due, confirm a place); what
        to say when it came from a pressed button."""
        ...


@dataclass(frozen=True)
class Given:
    value: str  # as kept
    completed: bool  # this answer completed the form
    replies: tuple[Outbound, ...] = ()  # on_complete's


Find = Callable[[Connection, str], "tuple[Form, Subject] | None"]


def _owed_key(name: str, subject: str) -> str:
    return f"form:{name}:{subject}"


@dataclass
class Forms:
    """The app's forms, each with its Subject: a mapping by name (forms written in code), or a
    function that finds one by name when asked (forms kept as data, built by an organizer)."""

    t: RuntimeTables
    forms: Mapping[str, tuple[Form, Subject]] | Find
    language: str = "en"
    ttl: timedelta = timedelta(days=7)
    label: str = "Choose"  # the button that opens a list of options
    replies: expect.Replies = field(default_factory=expect.Replies)

    def _get(self, conn: Connection, name: str) -> tuple[Form, Subject]:
        found = self.forms(conn, name) if callable(self.forms) else self.forms.get(name)
        if found is None:
            raise Invalid("unknown_form")
        return found

    def missing(self, conn: Connection, name: str, subject: str) -> list[Field]:
        form, app = self._get(conn, name)
        return form.missing(app.answers(conn, subject))

    def give(self, conn: Connection, name: str, subject: str, key: str, raw: Any, *,
             surface: str, by: uuid.UUID | None = None) -> Given:  # fmt: skip
        """Check one answer (Invalid: nothing kept), have the app keep it, and complete the
        form when it was the last one required."""
        form, app = self._get(conn, name)
        value = check(form.field(key), raw)
        was_open = bool(form.missing(app.answers(conn, subject)))
        app.save(conn, subject, key, value, surface=surface, by=by)
        facts = {"form": name, "subject": subject}
        who = {"by": str(by)} if by else {}
        emit(conn, self.t, "form.answered", data=facts | {"key": key, "surface": surface} | who)
        if was_open and not form.missing(app.answers(conn, subject)):
            from meydan.agent import settled  # noqa: PLC0415

            settled(_owed_key(name, subject))
            emit(conn, self.t, "form.completed", data=facts)
            return Given(value, True, tuple(app.on_complete(conn, subject)))
        if surface == AGENT:
            self._owe_next(conn, form, app, subject)
        return Given(value, False)

    def begin(self, conn: Connection, name: str, subject: str, *,
              by: uuid.UUID | None = None) -> None:  # fmt: skip
        """The agent starts this form with nothing given yet (its tool found the first question
        unanswered): the first question is asked as any next one is (fact `form.begun`)."""
        form, app = self._get(conn, name)
        if not form.missing(app.answers(conn, subject)):
            return
        emit(conn, self.t, "form.begun", data={"form": name, "subject": subject} |
             ({"by": str(by)} if by else {}))  # fmt: skip
        self._owe_next(conn, form, app, subject)

    def _owe_next(self, conn: Connection, form: Form, app: Subject, subject: str) -> None:
        """Within the agent's turn: a next question in text is owed to its reply (added when the
        reply asks no question). A choice is the subscriber's: buttons after the reply."""
        from meydan.agent import owe  # noqa: PLC0415 (the agent side imports the runtime)

        todo = form.missing(app.answers(conn, subject))
        if not todo or todo[0].kind == Kind.CHOICE:
            from meydan.agent import settled  # noqa: PLC0415

            settled(_owed_key(form.name, subject))  # an earlier answer's text question is done
            return
        f = todo[0]
        owe(_owed_key(form.name, subject), Outbound.text_message(f.ask(self.language)),
            said=lambda text: "?" in text)  # fmt: skip

    def context(self, conn: Connection, name: str, subject: str, *, title: str | None = None,
                language: str | None = None) -> list[str]:  # fmt: skip
        """The open form as the agent's turn reads it (`meydan.agent` `now=`): what is answered
        (keys, never values) and the next question, its kind and who asks it. Nothing once
        nothing required is missing."""
        form, app = self._get(conn, name)
        answers = app.answers(conn, subject)
        todo = form.missing(answers)
        if not todo:
            return []
        f, lang = todo[0], language or self.language
        done = [x.key for x in form.fields if answers.get(x.key) not in (None, "")]
        if f.kind == Kind.CHOICE:
            how = (f"a choice ({' / '.join(f.options)}): it comes as buttons right after your "
                   "reply; don't ask it, don't list its options")  # fmt: skip
        else:
            how = "you ask it (in these words or close), then give the answer"
        return [
            f"Open form {title or form.name}: answered {', '.join(done) or 'nothing yet'}; "
            f'next: "{f.ask(lang)}", {how}.'
        ]

    def ask(self, conn: Connection, name: str, subject: str, *, channel: str,
            identity_id: uuid.UUID | None = None,
            language: str | None = None) -> Outbound | None:  # fmt: skip
        """The next missing question as a message to send, when it is a choice (buttons or a
        list; a press answers it once, only from `identity_id`'s owner when given). None when
        the next one is text (the agent asks it) or nothing is missing."""
        todo = self.missing(conn, name, subject)
        if not todo or todo[0].kind != Kind.CHOICE:
            return None
        f = todo[0]
        options = [str(i) for i in range(len(f.options))]
        exp, token = expect.expect(
            conn, self.t, kind=KIND, channel=channel, options=options, ttl=self.ttl,
            identity_id=identity_id, data={"form": name, "subject": subject, "key": f.key},
            key=f"{name}:{subject}:{f.key}", on_pending="resend",
        )  # fmt: skip
        pairs = zip(options, f.options, strict=True)
        choices = [Choice(expect.payload(token, i), title) for i, title in pairs]
        question = f.ask(language or self.language)
        ref = f"{expect.PREFIX}:{exp.id}"
        return Outbound.choices_message(question, choices, label=self.label, ref=ref)

    # --- the chat after the agent: a choice as buttons right after its reply --------------------

    WAIT_S, MAX_WAIT_S = 2.0, 120.0
    runtime: Any = None

    def bind(self, runtime: Any) -> "Forms":
        """The runtime the subscriber sends through (it takes its subscribers when it is built:
        pass `subscribers()` to it, then bind)."""
        self.runtime = runtime
        return self

    def subscribers(self) -> list[Subscriber]:
        async def handle(event: DomainEvent) -> Later | None:
            return await asyncio.to_thread(self._after_agent, event)

        return [Subscriber("meydan.forms.ask", ("form.answered", "form.begun"), handle)]

    def _after_agent(self, event: DomainEvent) -> Later | None:
        """After the agent's tool gave an answer (or began the form): the next question when it
        is a choice, as buttons right after the agent's reply (at most MAX_WAIT_S), once."""
        from meydan.runtime.reach import busy, reach  # noqa: PLC0415

        d = event.data or {}
        if event.kind == "form.answered" and d.get("surface") != AGENT:
            return None  # a press: handler() asked the next one; a page: not the chat's
        if not d.get("by"):
            return None  # nobody to reach
        if self.runtime is None:
            return Later(self.WAIT_S)  # still starting
        rt = self.runtime
        with rt.engine.begin() as conn:
            try:
                todo = self.missing(conn, d["form"], d["subject"])
            except Invalid:
                return None  # a form gone
            if not todo or todo[0].kind != Kind.CHOICE:
                return None
            if expect.pending(conn, rt.t, KIND, f"{d['form']}:{d['subject']}:{todo[0].key}"):
                return None  # asked already
            where = reach(conn, rt.t, rt.rules, uuid.UUID(d["by"]))
            if where is None:
                return None
            waited = (datetime.now(UTC) - event.at).total_seconds()
            if busy(conn, rt.t, where.conversation_id) and waited < self.MAX_WAIT_S:
                return Later(self.WAIT_S)  # right after the agent's reply
            question = self.ask(conn, d["form"], d["subject"], channel=where.channel,
                                identity_id=where.identity_id)  # fmt: skip
            if question is None:
                return None
            rt.enqueue(
                conn, channel=where.channel, conversation_id=where.conversation_id,
                from_number=where.to, to=where.sender, recipient_identity_id=where.identity_id,
                messages=[question],
            )  # fmt: skip
            emit(conn, rt.t, "form.asked", data={"form": d["form"], "subject": d["subject"],
                                                  "key": todo[0].key})  # fmt: skip
        return None

    def handler(self) -> expect.Handler:
        """The runtime's handler for kind `form` (`Expectations(..., {forms.KIND: ...})`): a
        pressed option is given, then the next question asked (or what completing it says)."""

        def on_answer(conn: Connection, exp: expect.Expectation, routed: Routed):
            d = exp.data
            form, _ = self._get(conn, d["form"])
            value = form.field(d["key"]).options[int(exp.answer or 0)]
            given = self.give(conn, d["form"], d["subject"], d["key"], value, surface="chat",
                              by=routed.actor_id)  # fmt: skip
            if given.completed:
                return list(given.replies)
            nxt = self.ask(conn, d["form"], d["subject"], channel=exp.channel,
                           identity_id=routed.sender_identity_id)  # fmt: skip
            return [nxt] if nxt else []

        return expect.Handler(on_answer, None, self.replies)

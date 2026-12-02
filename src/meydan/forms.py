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

Facts (meydan.bus) in the change's transaction, data {form, subject}: `form.answered` (+ key and
surface, never the value), `form.completed`.
"""

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import Connection

import meydan.runtime  # noqa: F401 (first: meydan.bus and meydan.runtime import each other)
from meydan.bus import emit
from meydan.channels.base import Choice, Outbound
from meydan.runtime import expect
from meydan.runtime.identity import Routed
from meydan.runtime.tables import RuntimeTables

KIND = "form"  # the expectations a chat question waits on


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
        emit(conn, self.t, "form.answered", data=facts | {"key": key, "surface": surface})
        if was_open and not form.missing(app.answers(conn, subject)):
            emit(conn, self.t, "form.completed", data=facts)
            return Given(value, True, tuple(app.on_complete(conn, subject)))
        return Given(value, False)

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

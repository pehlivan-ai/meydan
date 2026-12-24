"""Touchpoints an external system's news brings about (docs/integrations.md, "Touchpoints").

A touchpoint is written once, in the Meydan App: its words, its template, and `When` it goes. The
rest follows from that: what the external system is asked to say, with which fields; the check on
what arrives; the message; and whether it is ready to go. The external system says what happened,
never which touchpoint: a new one about the same event changes nothing there.

    points = Touchpoints(tables, [WELCOME, WELCOME_FAMILY])
    news = TouchpointNews(
        points,
        {"welcome": When("enrolled"), "welcome_family": When("enrolled")},
        protocol="school/1", roles=("records", "secretary"), language="en", deliver=deliver,
    )
    integrations = Integrations(bridge, plays={news.protocol: "secretary"})
    news.join(integrations)

`deliver(conn, phone, message)` is the app's way to reach a number: from which of its endpoints, at
which hours; it raises `RefusedError` to say why not.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, create_model
from sqlalchemy import Connection, select

from meydan.channels.base import Outbound
from meydan.integrations.core import Integrations, Message
from meydan.integrations.errors import RefusedError
from meydan.integrations.protocol import Empty, Kind, Protocol
from meydan.runtime.templates import SENDABLE, WAITING, verdict
from meydan.touchpoints import Touchpoints

OUTCOME, LIST = "outcome", "touchpoints"  # its own two messages; no event may be named so
PHONE = r"^\+[1-9]\d{6,14}$"
Deliver = Callable[[Connection, str, Outbound], None]


@dataclass(frozen=True)
class When:
    """What brings a touchpoint about. `blanks`: which field fills a blank, where the two are not
    named the same (a numbered blank: {"1": "name"}). `sending`: off, everything happens but the
    message; that is how a new one is tried in an integration that is already live."""

    event: str
    blanks: Mapping[str, str] = field(default_factory=dict)
    sending: bool = False


class Outcome(BaseModel):
    re: str = Field(description="The id of the event this is about")
    touchpoint: str
    state: str = Field(description="queued | waiting (its template is in review) | not_sent")
    why: str | None = None
    words: str | None = Field(None, description="What it would say; only when nothing was sent")


class Status(BaseModel):
    """One touchpoint, as a screen shows it."""

    name: str
    event: str
    purpose: str
    fields: list[str]
    words: str
    sending: bool
    template: str | None
    template_status: str | None = Field(
        description="As WhatsApp says (APPROVED, PENDING, REJECTED, ...); null: not there"
    )
    ready: bool
    why: str | None = Field(description="What it still needs")


class Statuses(BaseModel):
    touchpoints: list[Status]


class TouchpointNews:
    def __init__(
        self,
        points: Touchpoints,
        when: Mapping[str, When],
        *,
        protocol: str,
        roles: tuple[str, str],
        language: str,
        deliver: Deliver,
        about: str = "",
    ):
        """`roles`: the external system's, then the Meydan App's. `when`: by touchpoint name."""
        self.points, self.when, self.language, self.deliver = points, dict(when), language, deliver
        self.protocol = Protocol(protocol, roles=roles, about=about)
        self.fields = {name: self._fields(name, w) for name, w in self.when.items()}
        self.events: dict[str, Kind] = {}
        for event in sorted({w.event for w in self.when.values()}):
            names = self._of(event)
            self.events[event] = self.protocol.event(
                event, by=roles[0], data=self._model(event, names),
                about="Say it when it happens. It may bring about: "
                + " ".join(points.get(n).purpose or n for n in names),
            )  # fmt: skip
        self.outcome = self.protocol.event(
            OUTCOME, by=roles[1], data=Outcome, about="What became of the message to that person."
        )
        self.list = self.protocol.query(
            LIST, by=roles[0], data=Empty, answer=Statuses,
            about="Every touchpoint your events bring about, and whether it is ready to go.",
        )  # fmt: skip

    # --- what follows from the touchpoints ---

    def _fields(self, name: str, w: When) -> dict[str, str]:
        """field -> its blank."""
        words = self.points.words(name, self.language)
        needs = "buttons" if words.buttons else "a picture" if words.header else None
        if words.link and "{{suffix}}" in words.link.url:
            needs = "the end of its link"
        if needs:
            raise ValueError(f"{name} needs {needs}: send it from the app's own handler")
        if unknown := set(w.blanks) - set(words.blanks):
            raise ValueError(f"{name} has no blank {', '.join(sorted(unknown))}")
        out = {w.blanks.get(b, b): b for b in words.blanks}
        if len(out) != len(words.blanks):
            raise ValueError(f"{name}: two blanks take one field")
        for f in out:
            if f in ("person", "phone") or not f.isidentifier() or f.startswith("_"):
                raise ValueError(
                    f"{name}: a blank can't take the field {f!r}, name one in `blanks`"
                )
        return out

    def _of(self, event: str) -> list[str]:
        """The event's touchpoints, the one that needs the most first. Each must need all that the
        next does and more: which one goes is never a matter of luck."""
        names = [n for n, w in self.when.items() if w.event == event]
        names.sort(key=lambda n: (-len(self.fields[n]), n))
        for more, less in zip(names, names[1:], strict=False):
            if not set(self.fields[more]) > set(self.fields[less]):
                raise ValueError(f"{more} and {less}: from {event}, it isn't clear which one goes")
        return names

    def _model(self, event: str, names: list[str]) -> type[BaseModel]:
        always = set(self.fields[names[-1]])
        shape: dict = {
            "person": (str, Field(max_length=100, description="Your own id for them")),
            "phone": (str, Field(pattern=PHONE, description="E.164: +, country code, number")),
        }
        for name in reversed(names):
            examples = self.points.words(name, self.language).examples
            for f, blank in self.fields[name].items():
                said = f"for example: {examples[blank]}" if blank in examples else ""
                # one line, never empty: what a template takes
                rule = {"min_length": 1, "max_length": 200, "pattern": r"^[^\r\n\t]+$"}
                if f in always:
                    shape.setdefault(f, (str, Field(description=said, **rule)))
                else:
                    said = f"only if there is one; {said}".rstrip("; ")
                    shape.setdefault(f, (str | None, Field(None, description=said, **rule)))
        return create_model(event.title().replace("_", ""), **shape)

    def pick(self, event: str, data: BaseModel) -> str:
        given = {k for k, v in data.model_dump().items() if v is not None}
        return next(n for n in self._of(event) if set(self.fields[n]) <= given)

    def message(self, name: str, data: BaseModel) -> Outbound:
        said = {blank: getattr(data, f) for f, blank in self.fields[name].items()}
        return self.points.message(name, self.language, said)

    # --- what happens ---

    def join(self, integrations: Integrations) -> None:
        for kind in self.events.values():
            integrations.on(kind)(self._heard(integrations, trial=False))
            integrations.on_trial(kind)(self._heard(integrations, trial=True))
        for register in (integrations.on, integrations.on_trial):
            register(self.list)(lambda conn, msg: Statuses(touchpoints=self.status(conn)))

    def _heard(self, integrations: Integrations, *, trial: bool) -> Callable:
        def heard(conn: Connection, msg: Message) -> None:
            name = self.pick(msg.kind.name, msg.data)
            m = self.message(name, msg.data)
            state, why = "not_sent", None
            if trial:
                why = "this integration is on trial"
            elif not self.when[name].sending:
                why = "this touchpoint is switched off"
            else:
                state, why = self._go(conn, msg.data.phone, m)
            out = Outcome(re=msg.id, touchpoint=name, state=state, why=why,
                          words=m.text if state == "not_sent" else None)  # fmt: skip
            integrations.send(conn, msg.integration, self.outcome, out)

        return heard

    def _go(self, conn: Connection, phone: str, m: Outbound) -> tuple[str, str | None]:
        say, why = "send", None
        if m.template is not None:
            say, why = verdict(conn, self.points.t, "whatsapp", m)
        if say == "fail":
            return "not_sent", why
        try:
            with conn.begin_nested():  # a refusal leaves nothing half done
                self.deliver(conn, phone, m)
        except RefusedError as e:
            return "not_sent", str(e)
        return ("waiting", why) if say == "hold" else ("queued", None)

    # --- how they are ---

    def status(self, conn: Connection) -> list[Status]:
        t = self.points.t.templates
        drifted = {
            d["touchpoint"] for d in self.points.drift(conn) if d["language"] == self.language
        }
        out = []
        for name, w in self.when.items():
            tp = self.points.get(name)
            there = tp.template_name and conn.scalar(
                select(t.c.status).where(
                    t.c.channel == "whatsapp",
                    t.c.name == tp.template_name,
                    t.c.language == self.language,
                )
            )
            why = None
            if tp.template_name and not there:
                why = "its template is not at WhatsApp yet"
            elif there and there not in SENDABLE:
                why = f"its template is {'in review' if there in WAITING else 'refused'} ({there})"
            elif name in drifted:
                why = "its template says something else at WhatsApp"
            elif not w.sending:
                why = "it is switched off"
            out.append(
                Status(
                    name=name, event=w.event, purpose=tp.purpose, fields=list(self.fields[name]),
                    words=self.points.words(name, self.language).body, sending=w.sending,
                    template=tp.template_name, template_status=there or None,
                    ready=why is None, why=why,
                )
            )  # fmt: skip
        return out

    def template(self, name: str) -> str:
        """The request that creates its WhatsApp template, to look at before it is sent."""
        payload = self.points.whatsapp_payload(name, self.language)
        return json.dumps(payload, ensure_ascii=False, indent=2)


__all__ = ["Outcome", "Status", "Statuses", "TouchpointNews", "When"]

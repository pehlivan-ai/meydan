"""Touchpoints: the defined moments an app speaks to people (docs/touchpoints.md). Experimental.

A business has moments it meets people at, again and again: a reminder the day before, a spot
that opened, an invitation, a payment that came in. At each it says the same thing, with a few
blanks filled in, and often asks for a decision. A **touchpoint** is that moment written once:
its words in each language, its buttons (the answers people may give), a link if it has one,
and its category (utility, marketing, authentication). The app owns its touchpoints; meydan keeps
them in one table (`sync`) and turns one into what a channel can carry.

A touchpoint is said the same on every channel; how it travels is the channel's **route**. On
WhatsApp that is free-form inside the person's 24-hour window, and outside it the touchpoint's
**template**: its copy that Meta reviewed and approved (`whatsapp_payload` makes the request to
create it; `drift` says where Meta's copy and ours differ). The runtime's sender picks the route
per message (docs/templates.md, "Inside the window"). A channel without templates (no reply
window) always carries it free-form.

    INVITE = Touchpoint(
        "event_invite", "utility", purpose="an organizer invites someone to an event",
        words={"en": Words(
            "{{inviter}} invites you to {{event}} on {{date}}.",
            buttons=(Button("accept", "I'll come"), Button("decline", "Not this time")),
        )},
    )
    points = Touchpoints(tables, [INVITE])
    points.sync(conn)                                    # the table follows the definitions
    msg = points.message("event_invite", "en", {"inviter": "Ada", ...},
                         answers={"accept": token_accept, "decline": token_decline})
"""

import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import Connection, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from meydan.channels.base import Choice, Outbound
from meydan.runtime.tables import RuntimeTables

Category = Literal["utility", "marketing", "authentication"]
# A blank is named ({{name}}) or numbered ({{1}}): a template approved with numbered parameters
# keeps them. One touchpoint's words use one kind, numbered from 1 without gaps (WhatsApp's rule).
PLACEHOLDER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*|[1-9][0-9]*)\s*\}\}")


@dataclass(frozen=True)
class Button:
    """An answer people may tap: `key` is what the app hears ("accept"), `title` what they see."""

    key: str
    title: str


@dataclass(frozen=True)
class LinkButton:
    """A button that opens a page; `url` may end in {{suffix}} (the part each message fills)."""

    title: str
    url: str


@dataclass(frozen=True)
class Words:
    """What a touchpoint says in one language: the body with {{named}} (or {{1}} numbered)
    blanks, its buttons and link, and an example for each blank (channels that review templates
    ask for them). `header="image"`: a picture goes above the words, a different one each time
    (`Touchpoints.message(media=)`)."""

    body: str
    buttons: tuple[Button, ...] = ()
    link: LinkButton | None = None
    examples: Mapping[str, str] = field(default_factory=dict)
    header: Literal["image"] | None = None

    @property
    def blanks(self) -> list[str]:
        return list(dict.fromkeys(PLACEHOLDER.findall(self.body)))

    @property
    def numbered(self) -> bool:
        """Its blanks are {{1}}, {{2}}, …: WhatsApp's positional parameters."""
        return bool(self.blanks) and all(b.isdigit() for b in self.blanks)


@dataclass(frozen=True)
class Touchpoint:
    name: str  # stable, lower case: "event_invite"
    category: Category
    words: Mapping[str, Words]  # by language: "tr", "en"
    purpose: str = ""
    # Its WhatsApp template's name (by default its own); None: it never goes as a template
    # (free-form only, inside the window).
    template: str | None = ""

    @property
    def template_name(self) -> str | None:
        return self.name if self.template == "" else self.template


class TouchpointError(Exception):
    """Why one can't be made: unknown, language, blanks (some left unfilled, or named and
    numbered mixed), answers, media (an image header without its picture, or a picture without
    one)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


def _check(name: str, w: Words) -> None:
    """One kind of blank, numbered ones from 1 without gaps: else TouchpointError("blanks")."""
    kinds = {b.isdigit() for b in w.blanks}
    if len(kinds) > 1:
        raise TouchpointError("blanks", f"{name} mixes named and numbered blanks")
    if w.numbered and sorted(int(b) for b in w.blanks) != list(range(1, len(w.blanks) + 1)):
        raise TouchpointError("blanks", f"{name}'s numbered blanks must run 1, 2, … without gaps")


def fill(body: str, params: Mapping[str, Any]) -> str:
    """The body with its blanks filled; TouchpointError("blanks") names any left empty."""
    missing = [b for b in dict.fromkeys(PLACEHOLDER.findall(body)) if b not in params]
    if missing:
        raise TouchpointError("blanks", ", ".join(missing))
    return PLACEHOLDER.sub(lambda m: str(params[m.group(1)]), body)


def _digest(tp: Touchpoint, language: str, w: Words) -> str:
    said = {"category": tp.category, "body": w.body, "template": tp.template_name,
            "header": w.header,
            "buttons": [[b.key, b.title] for b in w.buttons],
            "link": [w.link.title, w.link.url] if w.link else None}  # fmt: skip
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


class Touchpoints:
    """The app's touchpoints. Built once (composition root)."""

    def __init__(self, tables: RuntimeTables, touchpoints: Iterable[Touchpoint]):
        self.t = tables
        self.all = {tp.name: tp for tp in touchpoints}
        for tp in self.all.values():  # a mistake in the words is found when the app starts
            for w in tp.words.values():
                _check(tp.name, w)

    def get(self, name: str) -> Touchpoint:
        try:
            return self.all[name]
        except KeyError:
            raise TouchpointError("unknown", name) from None

    def words(self, name: str, language: str) -> Words:
        tp = self.get(name)
        try:
            return tp.words[language]
        except KeyError:
            raise TouchpointError("language", f"{name} has no {language}") from None

    def render(self, name: str, language: str, params: Mapping[str, Any]) -> str:
        """What it says, filled in."""
        return fill(self.words(name, language).body, params)

    def message(
        self,
        name: str,
        language: str,
        params: Mapping[str, Any],
        *,
        answers: Mapping[str, str] | None = None,
        suffix: str | None = None,
        ref: str | None = None,
        media: str | None = None,
        recall: str | None = None,
        fallback: Outbound | None = None,
    ) -> Outbound:
        """It, ready to send: as its template when it has one (the sender sends it free-form
        when that reaches the person sooner or costs less, carrying the same words and button
        titles), else free-form. `answers`: each button's key -> what its tap carries back (a
        meydan expect payload, say); `suffix`: the end of its link's address; `media`: the
        picture of a touchpoint with an image header (a meydan.media key), always given then;
        `recall` and `fallback` as on any message (docs/privacy.md)."""
        tp, w = self.get(name), self.words(name, language)
        if (w.header == "image") != (media is not None):
            need = "needs its picture (media=)" if media is None else "has no image header"
            raise TouchpointError("media", f"{name} {need}")
        text = fill(w.body, params)
        keys = [b.key for b in w.buttons]
        if w.buttons and set(answers or {}) != set(keys):
            raise TouchpointError("answers", f"{name} needs {keys}")
        payloads = tuple((answers or {})[k] for k in keys)
        titles = tuple(b.title for b in w.buttons)
        if tp.template_name is not None:
            used = {k: str(params[k]) for k in w.blanks}
            return Outbound(
                kind="template", text=text, template=tp.template_name, language=language,
                params=used, buttons=payloads, titles=titles, url_suffix=suffix, ref=ref,
                touchpoint=name, media=media, recall=recall, fallback=fallback,
            )  # fmt: skip
        if media is not None:  # free-form with its picture: the words become the caption
            m = Outbound.image_message(media, caption=text, alt=name, ref=ref)
            return Outbound(**{**m.__dict__, "touchpoint": name, "recall": recall,
                               "fallback": fallback})  # fmt: skip
        if w.link is not None:
            url = w.link.url.replace("{{suffix}}", suffix or "")
            return Outbound(kind="link", text=text, body=text, url=url, url_label=w.link.title,
                            ref=ref, touchpoint=name)  # fmt: skip
        if w.buttons:
            choices = [Choice(p, title) for p, title in zip(payloads, titles, strict=True)]
            m = Outbound.choices_message(text, choices, ref=ref)
        else:
            m = Outbound.text_message(text, ref=ref)
        return Outbound(**{**m.__dict__, "touchpoint": name, "recall": recall,
                           "fallback": fallback})  # fmt: skip

    # --- one place in the database ----------------------------------------------------------

    def sync(self, conn: Connection) -> int:
        """The table follows the definitions (each language one row); returns how many changed.
        Rows of touchpoints the app no longer defines stay (history reads them) but are not
        sent."""
        tp_ = self.t.touchpoints
        changed = 0
        for tp in self.all.values():
            for language, w in tp.words.items():
                digest = _digest(tp, language, w)
                now = conn.scalar(
                    select(tp_.c.digest).where(tp_.c.name == tp.name, tp_.c.language == language)
                )
                if now == digest:
                    continue
                values = dict(
                    name=tp.name, language=language, category=tp.category, purpose=tp.purpose,
                    body=w.body, buttons=[{"key": b.key, "title": b.title} for b in w.buttons],
                    link={"title": w.link.title, "url": w.link.url} if w.link else None,
                    template=tp.template_name, digest=digest,
                )  # fmt: skip
                conn.execute(
                    pg_insert(tp_).values(id=uuid.uuid4(), **values)
                    .on_conflict_do_update(index_elements=[tp_.c.name, tp_.c.language],
                                           set_=values)
                )  # fmt: skip
                changed += 1
        return changed

    # --- WhatsApp: its template -------------------------------------------------------------

    def whatsapp_payload(
        self, name: str, language: str, *, header_handle: str | None = None
    ) -> dict[str, Any]:
        """The request that creates its WhatsApp template (Cloud API message_templates, an
        example for each blank, named or numbered parameters as its words have them), from the
        touchpoint: the template is its copy. An image header needs `header_handle`: a sample
        picture uploaded with Meta's Resumable Upload API (meydan does not upload it)."""
        tp, w = self.get(name), self.words(name, language)
        if tp.template_name is None:
            raise TouchpointError("unknown", f"{name} has no template")
        missing = [b for b in w.blanks if b not in w.examples]
        if missing:
            raise TouchpointError("blanks", f"examples for {', '.join(missing)}")
        if w.header == "image" and not header_handle:
            raise TouchpointError("media", f"{name}'s image header needs header_handle")
        components: list[dict[str, Any]] = []
        if w.header == "image":
            components.append({"type": "HEADER", "format": "IMAGE",
                               "example": {"header_handle": [header_handle]}})  # fmt: skip
        if w.numbered:
            in_order = sorted(w.blanks, key=int)
            example: dict[str, Any] = {"body_text": [[w.examples[b] for b in in_order]]}
        else:
            example = {"body_text_named_params": [
                {"param_name": b, "example": w.examples[b]} for b in w.blanks]}  # fmt: skip
        components.append({"type": "BODY", "text": w.body, **({"example": example} if w.blanks
                                                              else {})})  # fmt: skip
        buttons: list[dict[str, Any]] = [{"type": "QUICK_REPLY", "text": b.title}
                                         for b in w.buttons]  # fmt: skip
        if w.link is not None:
            buttons.append({"type": "URL", "text": w.link.title,
                            "url": w.link.url.replace("{{suffix}}", "{{1}}"),
                            "example": [w.link.url.replace("{{suffix}}", "example")]})  # fmt: skip
        if buttons:
            components.append({"type": "BUTTONS", "buttons": buttons})
        return {"name": tp.template_name, "language": language, "category": tp.category.upper(),
                "parameter_format": "POSITIONAL" if w.numbered else "NAMED",
                "components": components}  # fmt: skip

    def drift(self, conn: Connection, channel: str = "whatsapp") -> list[dict[str, Any]]:
        """Where the channel's copy of a touchpoint's template says something else than the
        touchpoint (a template edited at Meta, or a touchpoint changed and not resubmitted).
        Templates the channel hasn't described yet are left out."""
        tp_ = self.t.templates
        out = []
        for tp in self.all.values():
            if tp.template_name is None:
                continue
            for language, w in tp.words.items():
                row = conn.execute(
                    select(tp_.c.body, tp_.c.buttons, tp_.c.status).where(
                        tp_.c.channel == channel, tp_.c.name == tp.template_name,
                        tp_.c.language == language)
                ).first()  # fmt: skip
                if row is None or row.body is None:
                    continue
                theirs = [b if isinstance(b, str) else b.get("text") for b in (row.buttons or [])]
                ours = [b.title for b in w.buttons] + ([w.link.title] if w.link else [])
                if row.body != w.body or theirs != ours:
                    out.append({"touchpoint": tp.name, "language": language,
                                "status": row.status, "ours": w.body,
                                "theirs": row.body})  # fmt: skip
        return out


__all__ = [
    "Button", "Category", "LinkButton", "Touchpoint", "TouchpointError", "Touchpoints", "Words",
    "fill",
]  # fmt: skip

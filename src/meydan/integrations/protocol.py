"""A protocol, defined once: a name and version, two roles, and what each may say to the other.

Everything else comes from the definition: the checks on what arrives, the schemas the other side
can fetch, and the page a developer reads (`describe`).
"""

import json
import re
from collections.abc import Container
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel

What = Literal["event", "query", "request"]


class Empty(BaseModel):
    """No data."""


@dataclass(frozen=True)
class Kind:
    """One kind of message. `by` is the role that says it (an event) or asks it."""

    protocol: str  # "stock/1"
    name: str
    what: What
    by: str
    data: type[BaseModel]
    answer: type[BaseModel] | None
    about: str
    lives: timedelta  # older than this, it is refused or no longer delivered

    @property
    def wire(self) -> str:
        """Its `type` for the other side."""
        return f"{self.protocol}.{self.name}"


@dataclass(eq=False)
class Protocol:
    name: str
    roles: tuple[str, str]
    about: str = ""
    kinds: dict[str, Kind] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}/[1-9][0-9]*", self.name):
            raise ValueError(f"a protocol is named like stock/1, not {self.name!r}")
        if len(set(self.roles)) != 2:
            raise ValueError("a protocol has two different roles")

    def other(self, role: str) -> str:
        if role not in self.roles:
            raise ValueError(f"{self.name} has the roles {self.roles}, not {role!r}")
        return self.roles[1 - self.roles.index(role)]

    def _add(self, name, what, by, data, answer, about, lives) -> Kind:
        self.other(by)
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", name) or name.endswith("_answer"):
            raise ValueError(f"not a name for a message: {name!r}")
        if name in self.kinds:
            raise ValueError(f"{self.name} already has {name}")
        self.kinds[name] = Kind(self.name, name, what, by, data or Empty, answer, about, lives)
        return self.kinds[name]

    def event(self, name, *, by, data=None, about="", lives=timedelta(days=1)) -> Kind:
        """Something happened. The one who hears it decides what it means."""
        return self._add(name, "event", by, data, None, about, lives)

    def query(self, name, *, by, answer, data=None, about="", lives=timedelta(hours=1)) -> Kind:
        """What is true now? Answering changes nothing."""
        return self._add(name, "query", by, data, answer, about, lives)

    def request(self, name, *, by, answer, data=None, about="", lives=timedelta(hours=1)) -> Kind:
        """Please do this. The one asked may refuse."""
        return self._add(name, "request", by, data, answer, about, lives)

    def schemas(self, role: str, only: Container[str]) -> list[dict]:
        """What `role` sends and receives, for machines: the types in `only`."""
        self.other(role)
        return [
            {
                "type": k.wire,
                "what": k.what,
                "you": "send" if k.by == role else "receive",
                "about": k.about,
                "lives_seconds": int(k.lives.total_seconds()),
                "data": k.data.model_json_schema(),
                **({"answer": k.answer.model_json_schema()} if k.answer else {}),
            }
            for k in self.kinds.values()
            if k.wire in only
        ]

    def describe(self, role: str, only: Container[str] | None = None) -> str:
        """The page for whoever plays `role`: what to send, what to expect. `only`: these types."""
        self.other(role)
        out = [f"# {self.name}: you are the `{role}`", "", self.about, ""]

        def shape(model: type[BaseModel]) -> str:
            return "```json\n" + json.dumps(model.model_json_schema(), indent=1) + "\n```"

        for k in self.kinds.values():
            if only is not None and k.wire not in only:
                continue
            mine = k.by == role
            out += [f"## {'You send' if mine else 'You receive'} `{k.wire}` ({k.what})", k.about]
            out += ["", "`data`:", shape(k.data)]
            if k.answer and mine:
                out += ["You get back:", shape(k.answer)]
            elif k.answer:
                out += ["Answer with the same `type`, `re` (its `id`) and `data`:", shape(k.answer)]
            out.append("")
        return "\n".join(out)

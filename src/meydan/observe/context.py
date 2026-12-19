"""The turn being worked on, carried implicitly from the runtime into your code (contextvars)."""

import contextlib
import uuid
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from meydan.observe.usage import Usage


@dataclass
class Drafting:
    """This turn writes a draft for a person on the team (meydan.assist): nothing is sent and no
    tool that changes something runs. `proposed`: what it would have run."""

    note: str = ""  # what the person said about the draft before
    before: tuple[str, ...] = ()
    question: str = ""  # they ask the agent something: the answer is for them, not for a draft
    proposed: list[tuple[str, dict]] = field(default_factory=list)
    settings: object = None  # the model's settings for this run only


@dataclass
class TurnContext:
    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    actor_id: uuid.UUID | None
    usage: list["Usage"] = field(default_factory=list)
    # What changed during the turn (`acted`): told to the next turn if this one's reply is not
    # sent because the person wrote again.
    actions: list[str] = field(default_factory=list)
    # A turn that looked again on its own and sent nothing may say when to look again
    # (meydan.agent.Quiet): the runtime sets that follow-up instead of dropping it.
    look_again: tuple[datetime, str] | None = None
    # Why it sent nothing (meydan.agent.Quiet): the runtime states it as `turn.quiet`.
    quiet: str | None = None
    # What this turn's reply must carry (meydan.agent.owe), and the keys of those the reply left
    # out and meydan added (`turn.replied`'s `filled`: how often a model skips them).
    owed: list = field(default_factory=list)
    filled: list[str] = field(default_factory=list)
    # Attachments of this reply that could not go (their types): `turn.replied`'s `left_out`.
    left_out: list[str] = field(default_factory=list)
    # The handoff this turn asked for (meydan.handoff: the kind and its note): made when the turn
    # is recorded. And the one that ended with nobody writing, which is not asked for again.
    handoff: tuple | None = None
    came_back: str | None = None
    # What this turn answers waited through a hold already: it is not made to wait again.
    waited: bool = False
    drafting: Drafting | None = None

    @property
    def acted(self) -> bool:
        return bool(self.actions)


_current: ContextVar[TurnContext | None] = ContextVar("meydan_turn", default=None)


def current_turn() -> TurnContext | None:
    """The turn the runtime is running right now, or None outside a turn."""
    return _current.get()


@contextlib.contextmanager
def turn_scope(ctx: TurnContext) -> Iterator[TurnContext]:
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


def acted(what: str = "acted") -> None:
    """The current turn changed something (`what`: a tool's name). If the person writes again
    before its reply is sent, the reply is not sent and the next turn is told what was done
    (`Turn.done`). `meydan.agent` calls it after each tool not marked `meydan.tools.reads`.
    Outside a turn it does nothing."""
    ctx = _current.get()
    if ctx is not None:
        ctx.actions.append(what)


def record_usage(*usage: "Usage") -> None:
    """Add model usage to the current turn. Outside a turn (scripts, tests) it does nothing."""
    ctx = _current.get()
    if ctx is not None:
        ctx.usage.extend(usage)

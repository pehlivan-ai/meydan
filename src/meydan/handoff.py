"""The agent hands a conversation to a person (extra `runtime`).

    from meydan.handoff import Handoff, hand_off, handoff_tool

    REFUND = Handoff("refund", wait="2h")                                # code chooses it
    UNSURE = Handoff("unsure", wait="10m", silent=True)
    URGENT = Handoff("urgent", "they describe something that can't wait")  # the agent may choose it

Who chooses is where you put it:

    tools = [tool(handoff_tool(URGENT), context)]     # the agent, from this closed list
    hand_off(UNSURE, note=question)                   # your code, inside a tool
    hand_off(REFUND, note="order 42", conn=conn, tables=t, conversation_id=c)  # outside a turn

With `wait` the agent goes on when nobody came in that time; without it, only once a person gives
the conversation back. docs/handoff.md.
"""

import logging
import uuid
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import Connection

from meydan.observe.context import current_turn
from meydan.runtime.handoff import AGENT, HANDED_OFF, HandedOff, Handoff, both, place
from meydan.runtime.tables import RuntimeTables
from meydan.tools import ToolContext

log = logging.getLogger("meydan.handoff")


def hand_off(
    kind: Handoff,
    note: str = "",
    *,
    conn: Connection | None = None,
    tables: RuntimeTables | None = None,
    conversation_id: uuid.UUID | None = None,
) -> bool:
    """Hand the conversation to a person. `note`: what they should know, in a few words.

    Inside a turn (a tool): this turn's conversation, done when the turn is recorded. False: what
    they wrote already waited (for this handoff, or for a person who gave it back), so the agent
    answers now. Without `wait`, only the same handoff is refused.
    Outside a turn (a webhook, a sweep): give `conn`, `tables` and `conversation_id`; done in your
    transaction. False: a person has it already."""
    if conn is not None and tables is not None and conversation_id is not None:
        return place(conn, tables, conversation_id, kind, note)
    if conn is not None or tables is not None or conversation_id is not None:
        raise TypeError("outside a turn, hand_off needs conn, tables and conversation_id together")
    ctx = current_turn()
    if ctx is None:  # an eval or a test of the agent alone: it reads what it would
        log.warning("hand_off(%r) outside a turn: nothing is handed off", kind.name)
        return True
    if ctx.came_back == kind.name or (ctx.waited and kind.span is not None):
        return False
    asked = (kind, note.strip())
    ctx.handoff = both(ctx.handoff, asked) if ctx.handoff is not None else asked
    return True


class HandOff(BaseModel):
    """What came of handing it off."""

    handed_off: bool = Field(description="Whether a person has the conversation now.")
    then: str = Field(description="What to do with this reply.")


TOLD = "A person has this from here. Tell them so in one short sentence, with no time for it."
SILENT = "A person sees this first. What you write now is not sent."
NOBODY = "They have waited for a person already. Reply now, with only what you know."


def handoff_tool(*kinds: Handoff) -> Callable[..., HandOff]:
    """A tool the agent hands the conversation off with, choosing one of `kinds` (a closed list)
    by its description. Wrap it like any tool (`meydan.agent.tool`)."""
    if not kinds:
        raise ValueError("handoff_tool needs at least one Handoff to choose from")
    if len({k.name for k in kinds}) != len(kinds):
        raise ValueError(f"each handoff has its own name: {[k.name for k in kinds]}")
    if bare := [k.name for k in kinds if not k.description.strip()]:
        raise ValueError(f"the agent chooses by the description, and these have none: {bare}")
    by_name = {k.name: k for k in kinds}

    def hand_to_a_person(ctx: ToolContext, kind: Any, note: str) -> HandOff:
        chosen = by_name[kind]
        if not hand_off(chosen, note):
            return HandOff(handed_off=False, then=NOBODY)
        return HandOff(handed_off=True, then=SILENT if chosen.silent else TOLD)

    when = "\n".join(f"- {k.name}: {k.description.strip()}" for k in kinds)
    hand_to_a_person.__doc__ = (
        f"Hand this conversation to a person on the team, only when one of these is so:\n{when}\n\n"
        "Args:\n"
        "    kind: Which of these it is.\n"
        "    note: What the person should know, in a few words."
    )
    hand_to_a_person.__annotations__["kind"] = Literal[tuple(by_name)]
    return hand_to_a_person


__all__ = ["AGENT", "HANDED_OFF", "HandOff", "HandedOff", "Handoff", "hand_off", "handoff_tool"]

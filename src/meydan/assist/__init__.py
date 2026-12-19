"""Assist: the agent drafts, a person on the team sends (extras `runtime` + `agent`). Experimental.

While a person has a conversation (meydan.operator), the agent does not have to be silent beside
them. It writes a draft; they change it, say what to change, or ignore it. Nothing goes out, and
nothing is done: a tool that changes something is not run, it is listed (`Draft.proposed`).

    assist = Assist(runtime)
    d = await assist.draft(conversation_id)                    # bubbles and attachments
    d = await assist.revise(conversation_id, d.messages, "shorter, and say the price")
    operator.send(conn, runtime, conversation_id, "", me, messages=d.messages)

Who writes and who changes are two roles. Left out, both are a **fork** of the app's agent: the
same prompt, tools, facts and conversation, with a note at the end. Give `editor=` to have the
changes made by a smaller, quicker agent that asks the fork when it needs to know something.
"""

import asyncio
import uuid
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import BaseModel, Field

from meydan.channels.base import Outbound
from meydan.channels.local import render
from meydan.observe.context import Drafting, TurnContext, record_usage, turn_scope
from meydan.observe.usage import Usage, usage_from_messages


@dataclass(frozen=True)
class Draft:
    """What could be said, for a person to change and send."""

    messages: list[Outbound]
    # What the agent wanted to do and did not: (the tool's name, its arguments).
    proposed: list[tuple[str, dict[str, Any]]]
    # Their newest message when it was written: a draft for an older one is out of date.
    answers: uuid.UUID
    # One line from whoever changed it, to the person on the team (an editor's).
    said: str = ""
    usage: tuple[Usage, ...] = ()


# ── Changing a draft ─────────────────────────────────────────────────────────────────────────


class Edited(BaseModel):
    """The draft as it should be now, from its first message to its last."""

    messages: list[int | str] = Field(
        min_length=1,
        description="Each message, in order. A number: that message of the draft, exactly as it "
        "is. Text: a message written new or written again. One left out is gone. As many "
        "messages as they ask for: to have fewer, write two of them as one.",
    )
    said: str = Field(
        description="To the person on the team, under ten words, in their language: what you "
        "changed, or why you could not."
    )


EDITOR = """\
You are the editor at a team's desk. You sit beside a colleague who is answering a customer.

- The customer writes and waits. They don't know you exist: only what your colleague sends \
reaches them.
- Your colleague has the conversation and answers under their own name. Everything they tell you \
is about the draft. It is never a message for the customer.
- The app's agent knows the business: prices, days, rules. You don't. You can ask it.

In front of you are the conversation and the draft: the next messages your colleague will send, \
in order. Some are marked "theirs": your colleague wrote those. Change what they ask for, \
completely, and nothing else. You don't improve the answer, check it or add to it: what the \
customer should hear is your colleague's to judge. Every fact you write is already in the draft, \
or the agent just told you.

You have two voices. In `messages` your colleague speaks to the customer. In `said` you speak to \
your colleague. What you could not do or find out belongs only in `said`. When they only ask what \
you think, the draft stays as it is and your answer is in `said`.

A number of messages means how many there should be. Shorter means fewer words. Ask the agent \
only when they want a fact that is not in front of you, and only once.
"""


SAME = (
    "The draft is the same as before. If they asked for a change, make it. If there was nothing to "
    "change, or it can't be, give it back so and say why in `said`."
)


@dataclass(frozen=True)
class Editor:
    """Changes a draft by what the person on the team says. An agent of its own, smaller than the
    app's: a short prompt, the last lines of the conversation and the draft.

    `model`: a Pydantic AI model. `settings`: its settings; `{"thinking": False}` made an edit
    three times quicker (measured 2026-12-19). `prompt`: meydan's (`EDITOR`), or yours. `tools`:
    yours, beside `ask_agent`, which asks the app's agent what it knows. `lines`: how much of the
    conversation it reads."""

    model: Any
    prompt: str = EDITOR
    tools: Sequence[Callable[..., Any]] = ()
    lines: int = 12
    timeout_s: float = 45
    settings: Any = None
    _built: dict = field(default_factory=dict, repr=False, compare=False)

    def agent(self) -> Any:
        if "agent" not in self._built:
            from pydantic_ai import Agent, ModelRetry, RunContext  # noqa: PLC0415

            made = Agent(self.model, deps_type=_Desk, output_type=Edited, instructions=self.prompt,
                         tools=list(self.tools), retries=2,
                         model_settings=self.settings)  # fmt: skip

            @made.tool
            async def ask_agent(ctx: RunContext[_Desk], question: str) -> str:
                """Ask the app's agent, which has the facts and the tools.

                Args:
                    question: What you need to know, in one sentence.
                """
                return await ctx.deps.ask(question)

            @made.output_validator
            def possible(ctx: RunContext[_Desk], out: Edited) -> Edited:
                try:
                    after = apply(ctx.deps.messages, out)
                except ValueError as e:
                    raise ModelRetry(str(e)) from e
                same = [m.text for m in after] == [m.text for m in ctx.deps.messages]
                if same and not ctx.deps.told:  # it said "done" and changed nothing
                    ctx.deps.told = True
                    raise ModelRetry(SAME)
                return out

            self._built["agent"] = made
        return self._built["agent"]


def apply(messages: Sequence[Outbound], edited: Edited) -> list[Outbound]:
    """The draft as edited: what is kept is the very message. ValueError: what can't be, said for
    a model."""
    out, kept = [], set()
    for m in edited.messages:
        if isinstance(m, int):
            if not 1 <= m <= len(messages):
                raise ValueError(f"There is no message {m}: 1 to {len(messages)}.")
            if m in kept:
                raise ValueError(f"Message {m} is in the list twice.")
            kept.add(m)
            out.append(messages[m - 1])
        elif m.strip():
            out.append(Outbound.text_message(m.strip()))
    if not out:
        raise ValueError("Nothing is left of the draft. Keep or write at least one message.")
    return out


@dataclass
class _Desk:
    """What an editor's run works on."""

    messages: list[Outbound]
    ask: Callable[[str], Any]
    told: bool = False  # that nothing changed, once


# ── The part ─────────────────────────────────────────────────────────────────────────────────


class Assist:
    """`writer`: who writes a draft (a turn handler; left out: the runtime's own, a fork).
    `editor`: who changes it (an `Editor`; left out: the writer writes it again). `settings`:
    model settings for the fork's runs only, e.g. `{"thinking": False}`: a person waits for the
    draft and reads it, so it may be quicker than an answer nobody checks."""

    def __init__(
        self,
        runtime: Any,
        *,
        writer: Any = None,
        editor: Editor | None = None,
        settings: Any = None,
    ):
        self.runtime, self.writer, self.editor = runtime, writer or runtime.handler, editor
        self.settings = settings

    async def draft(self, conversation_id: uuid.UUID) -> Draft | None:
        """What could be said now; None when nobody wrote in the conversation."""
        return await self._fork(conversation_id, Drafting())

    async def revise(
        self,
        conversation_id: uuid.UUID,
        messages: Sequence[Outbound],
        note: str,
        *,
        theirs: Collection[int] = (),
    ) -> Draft | None:
        """The draft changed as the person on the team said (`note`). `messages`: as it is on their
        screen now, with their own changes; `theirs`: which of them they wrote (from 0)."""
        note = note.strip()[:1000]
        if self.editor is None:
            before = tuple(_line(m, n in theirs) for n, m in enumerate(messages))
            return await self._fork(conversation_id, Drafting(note=note, before=before))
        return await self._edit(conversation_id, list(messages), note, theirs)

    async def ask(self, conversation_id: uuid.UUID, question: str) -> str:
        """What the app's agent knows, told to the person on the team and not to the customer."""
        d = await self._fork(conversation_id, Drafting(question=question.strip()[:1000]))
        return "\n".join(render(m) for m in d.messages) if d is not None else ""

    async def _fork(self, conversation_id: uuid.UUID, drafting: Drafting) -> Draft | None:
        found = await asyncio.to_thread(self.runtime.turn_of, conversation_id)
        if found is None:
            return None
        turn, newest = found
        ctx = TurnContext(uuid.uuid4(), conversation_id, turn.actor_id)
        drafting.settings = self.settings
        ctx.drafting = drafting
        with turn_scope(ctx):
            messages = list(await self.writer(turn))
        record_usage(*ctx.usage)  # to a turn around this one, if any
        return Draft(messages, list(drafting.proposed), newest, usage=tuple(ctx.usage))

    async def _edit(
        self, conversation_id: uuid.UUID, messages: list[Outbound], note: str, theirs: Any
    ) -> Draft | None:
        found = await asyncio.to_thread(self.runtime.turn_of, conversation_id)
        if found is None:
            return None
        turn, newest = found
        editor, asked = self.editor, []

        async def ask(question: str) -> str:
            d = await self._fork(conversation_id, Drafting(question=question[:1000]))
            if d is None:
                return "Not known."
            asked.append(d)
            return "\n".join(render(m) for m in d.messages)

        def talk() -> str:
            with self.runtime.engine.connect() as conn:
                past = self.runtime.transcript(conn, conversation_id, editor.lines)
            lines = [f"{'Customer' if x.direction == 'in' else 'Us'}: {x.text}"
                     for x in past if x.direction in ("in", "out")]  # fmt: skip
            return "\n".join(lines + [f"Customer: {m.text}" for m in turn.messages if m.text])

        draft = "\n".join(f"{n + 1}. {_line(m, n in theirs)}" for n, m in enumerate(messages))
        prompt = (
            f"The conversation:\n{await asyncio.to_thread(talk)}\n\nThe draft:\n{draft}\n\n"
            f"The person on the team says: {note}"
        )
        async with asyncio.timeout(editor.timeout_s):
            result = await editor.agent().run(prompt, deps=_Desk(messages, ask))
        usage = [*usage_from_messages(result.new_messages()), *(u for d in asked for u in d.usage)]
        record_usage(*usage)
        # What the agent would have done while it was only asked something is not said: nobody asked
        # for it (live trial, 2026-12-19: a booking with a made-up name).
        return replace(
            Draft(apply(messages, result.output), [], newest),
            said=result.output.said.strip(), usage=tuple(usage),
        )  # fmt: skip


def _line(m: Outbound, theirs: bool) -> str:
    kind = "" if m.kind == "text" else f"[{m.kind}] "
    return f"{'(theirs) ' if theirs else ''}{kind}{render(m)}"


__all__ = ["EDITOR", "Assist", "Draft", "Edited", "Editor", "apply"]

"""Pydantic AI adapter: meydan's tools and a conversation's transcript, as an agent needs them.

meydan stays framework-agnostic: a tool is a plain function (`meydan.tools`), a conversation
is rows (`meydan.runtime.transcript`). This module is the one place that knows Pydantic AI:

    agent = Agent(model, deps_type=Deps, tools=[as_tool(book, context), as_tool(wait, context)])
    result = await agent.run(turn.text, deps=deps, message_history=history(lines))

- `as_tool(fn, context)` exposes a `(ToolContext, **params) -> result` tool. `context(run_ctx)`
  is a context manager that yields the `ToolContext` for one call: the app opens whatever the
  tool needs there (a session, a transaction) and closes it after. Who the tool acts for comes
  from that context, never from an argument the model supplied.
- A `ToolError` (a business rule) becomes `{"error": "..."}`, which the model can explain. The
  context manager still sees the exception, so it can roll back.
- A tool that returns records what its turn did (`meydan.observe.acted`), unless it is marked
  `meydan.tools.reads`: if the person writes again before the reply is sent, the next turn is
  told what was done and what was going to be said (`Turn.done`, `Turn.unsent`).
- `tool(fn, context)` is `as_tool` as a Pydantic AI `Tool`, and also tells the model what the
  tool returns when the return type describes its fields. `undescribed_tool(fn)` and
  `assert_tool_described(*fns)` are for your tests: the tool, its parameters and what it returns,
  each with a word on it (as `meydan.reply.assert_described` is for a reply).
- `history(lines, images)` turns a transcript into model messages: what the person said as
  requests, what we sent as responses, consecutive lines of one side merged, starting with the
  person. `images` (media key -> bytes and type) puts those photos back where they were sent.
- Photos people send (`handler(..., images=True)`): the turn's photos go to the model with the
  text, as bytes (private files: no URL a provider could fetch; portable across providers, unlike
  a provider's file id). `history_images=N` puts the last N photos of the history back too; older
  ones stay "[image] caption". Only for a model that reads images; off by default.
- `handler(agent, ...)` is an agent as a turn handler: what every app wrote around its agent
  (three apps, three copies), with what was learned doing it built in:

      reply = handler(agent, engine=engine, tables=tables, clock=clock,
                      deps=lambda turn: Deps(turn), now=lambda turn: ["Today's lessons: ..."])
      runtime = Runtime(engine, tables, channel, reply)

  It reads the conversation's transcript as history, runs the agent with a time limit, records
  the turn's model calls (`meydan.observe`), and sends the reply's bubbles (`meydan.reply`).
  What is true only now (the time, today's facts) goes at the very end of the new message, never
  into the instructions: a provider reuses a request up to the first place where it differs from
  the one before (prompt caching), and the instructions come before the whole conversation.
  Measured: with the time in the instructions, a turn's first call read 384 tokens from the
  cache; with it at the end, about 1,536. Tell the model about that block with `NOW_NOTE`.

Requires the `llm` extra (and `runtime`, for `handler`).
"""

import asyncio
import functools
import inspect
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import RunContext, Tool
from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from meydan.channels.base import Outbound, describe, seen_kind
from meydan.clock import Clock
from meydan.observe.context import acted, current_turn
from meydan.runtime.conversation import Said
from meydan.tools import ToolContext, ToolError

log = logging.getLogger(__name__)

Context = Callable[[RunContext[Any]], AbstractContextManager[ToolContext]]


def as_tool(fn: Callable[..., Any], context: Context) -> Callable[..., Any]:
    """`fn(ctx: ToolContext, **params)` as a Pydantic AI tool. Its name, docstring and
    parameters are what the model sees; the first parameter is replaced by the run context."""
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    if not params:
        raise TypeError(f"{fn.__name__} takes no ToolContext: a tool is fn(ctx, **params)")

    only_reads = getattr(fn, "__meydan_reads__", False)

    @functools.wraps(fn)
    def tool(ctx: RunContext[Any], **kwargs: Any) -> Any:
        now = current_turn()
        if now is not None and now.drafting is not None and not only_reads:
            now.drafting.proposed.append((fn.__name__, kwargs))
            return {"error": NOT_WHILE_DRAFTING}
        try:
            with context(ctx) as tool_ctx:
                result = fn(tool_ctx, **kwargs)
        except ToolError as e:
            return {"error": str(e)}
        if not only_reads:
            acted(fn.__name__)  # what was done: the next turn is told if this reply isn't sent
        return result

    first = params[0].replace(annotation=RunContext[Any])
    tool.__signature__ = sig.replace(parameters=[first, *params[1:]])  # type: ignore[attr-defined]
    tool.__annotations__ = {**fn.__annotations__, params[0].name: RunContext[Any]}
    return tool


def tool(fn: Callable[..., Any], context: Context, *, prepare: Any = None) -> Tool[Any]:
    """`as_tool(fn, context)` as a Pydantic AI `Tool`. What the tool returns is described to the
    model too when its type says something: a field with a `description` anywhere in the return
    type (models, nested models, lists of them) sends the return schema with the tool (Pydantic
    AI's `include_return_schema`; natively for Gemini, in the tool's description elsewhere).

    Why: the model reads a tool's name, docstring and parameters, and the result's values, but
    not what a field of the result means. `{"places_left": 0}` is a guess ("full"? "unknown"?)
    until a description says it ("0: full, offer the next time"). Describing a field is asking
    for the model to read it; a return type with no descriptions costs nothing extra.
    `prepare` is passed to the `Tool` (e.g. closing a parameter to a list read per call)."""
    built = Tool(as_tool(fn, context), prepare=prepare)
    returns = built.function_schema.return_schema
    if returns and _undescribed_properties(returns, require_all=False) is not None:
        built = Tool(as_tool(fn, context), prepare=prepare, include_return_schema=True)
    return built


def undescribed_tool(fn: Callable[..., Any]) -> list[str]:
    """For your tests: what the model would read of a tool without a word on it: the tool with no
    docstring, parameters with no description (the docstring's `Args:`), and fields of what it
    returns with no `description`. Each as a sentence saying what to add; empty when all is said."""
    built = Tool(as_tool(fn, _no_context))
    name = fn.__name__
    found = []
    if not (built.description or "").strip():
        found.append(f"{name} has no docstring: say what it does and when to use it.")
    params = built.function_schema.json_schema
    for p in _undescribed_properties(params, require_all=True) or []:
        found.append(f"{name}({p}) has no description: add it under Args: in the docstring.")
    returns = built.function_schema.return_schema
    for p in (_undescribed_properties(returns, require_all=True) or []) if returns else []:
        found.append(
            f"{name} returns {p} with no description: say what it means and what the model does "
            'with it, e.g. Field(description="...").'
        )
    return found


def assert_tool_described(*fns: Callable[..., Any]) -> None:
    """For your tests: fails listing everything `undescribed_tool` finds in these tools."""
    if found := [line for fn in fns for line in undescribed_tool(fn)]:
        raise AssertionError("\n".join(found))


def _no_context(ctx: RunContext[Any]) -> AbstractContextManager[ToolContext]:
    raise RuntimeError("only for reading the tool's schema")


def _undescribed_properties(schema: dict[str, Any], *, require_all: bool) -> list[str] | None:
    """Paths of object properties with no description, following `$ref`s and arrays. With
    `require_all=False`: None when no property anywhere is described (nothing to send)."""
    defs = schema.get("$defs", {})
    missing: list[str] = []
    described = False
    seen: set[str] = set()

    def walk(node: dict[str, Any], path: str) -> None:
        nonlocal described
        if "$ref" in node:
            ref = node["$ref"].rsplit("/", 1)[-1]
            if ref in seen:
                return
            seen.add(ref)
            walk(defs.get(ref, {}), path)
            return
        for key in ("anyOf", "oneOf", "allOf"):
            for branch in node.get(key, []):
                walk(branch, path)
        if node.get("type") == "array" and isinstance(node.get("items"), dict):
            walk(node["items"], f"{path}[]")
        for name, prop in (node.get("properties") or {}).items():
            here = f"{path}.{name}" if path else name
            if (prop.get("description") or "").strip():
                described = True
            else:
                missing.append(here)
            walk(prop, here)

    walk(schema, "")
    if not require_all:
        return missing if described else None
    return missing


def history(
    lines: Iterable[Said], images: Mapping[str, tuple[bytes, str]] | None = None
) -> list[ModelMessage]:
    """A transcript (oldest first) as the messages a model is given before a turn. `images`: the
    photos to put back where the person sent them (media key -> bytes, type); others are text."""
    messages: list[ModelMessage] = []
    for line in lines:
        image = (images or {}).get(line.media) if line.media else None
        if not line.text and image is None:
            continue
        last = messages[-1] if messages else None
        if line.direction == "note":  # the system's, read with what the person says next
            line = replace(line, direction="in", text=NOTE.format(note=line.text))
        if line.direction == "in":
            bits: list[Any] = [BinaryContent(data=image[0], media_type=image[1])] if image else []
            bits += [line.text] if line.text else []
            if isinstance(last, ModelRequest):
                part = last.parts[0]
                part.content = _joined(part.content, bits)  # type: ignore[union-attr]
            else:
                content = bits[0] if len(bits) == 1 and isinstance(bits[0], str) else bits
                messages.append(ModelRequest(parts=[UserPromptPart(content=content)]))
        elif isinstance(last, ModelResponse):
            last.parts[0].content += "\n" + line.text  # type: ignore[union-attr]
        else:
            messages.append(ModelResponse(parts=[TextPart(content=line.text)]))
    while messages and isinstance(messages[0], ModelResponse):
        messages.pop(0)  # a history starts with the person speaking
    return messages


def _joined(content: Any, bits: list[Any]) -> Any:
    """One side's consecutive lines in one message: text joined by newlines, photos kept as
    parts (then the content is a list)."""
    items = list(content) if isinstance(content, list) else [content]
    for bit in bits:
        if isinstance(bit, str) and items and isinstance(items[-1], str):
            items[-1] += "\n" + bit
        else:
            items.append(bit)
    return items[0] if len(items) == 1 and isinstance(items[0], str) else items


# For the agent's instructions: what the block at the end of each message is.
NOW_NOTE = (
    "Each of the person's messages ends with a block in parentheses that the system adds: the "
    "time now, and what is true at this moment. They did not write it; never mention or repeat "
    "it as such. It is always current: when it differs from something said earlier in the "
    "conversation, it is right and the earlier message is out of date."
)
NO_TEXT = "(a message with no text: a photo, a voice note)"
# A turn with no new message (meydan.runtime.follow_up): the model is told why it writes now.
FOLLOW_UP = (
    "(No new message from them: you are looking at the conversation again on your own. {why} "
    "When they still have a step to take (something they started and haven't finished), write "
    "one short, warm line: a gentle reminder and an offer to help, no pressure, without "
    "repeating what you sent. Answer Quiet (nothing is sent; you may say when to look again) "
    "only when nothing waits on them, or you already reminded them since they last wrote.)"
)
# The same, after a handoff that nobody answered (meydan.handoff).
HANDED_BACK = (
    "(No new message from them: you handed this conversation to a person ({what}) and nobody "
    "wrote. It is yours again. If they still wait for something you can do or say, write it in one "
    "or two short sentences, without repeating what you sent. If you have nothing to add, answer "
    "Quiet.)"
)
# And when their message waited for that person.
NOBODY_CAME = (
    "You handed this conversation to a person ({what}) and nobody wrote. It is yours again: reply "
    "to them now, saying only what you know. Never mention the wait."
)
# Writing for a person on the team who has the conversation (meydan.assist).
DRAFTING = (
    "You are drafting for a person on the team, who has this conversation now and knows it. They "
    "read your draft, change it and send it themselves: write the reply exactly as it would go to "
    "the person, with nothing to the team in it. Leave out what you don't know: they see it."
)
DRAFT_BEFORE = (
    "The draft as it is now (what is marked theirs, the person wrote: keep it unless they say "
    "otherwise, and leave the mark out): {before}"
)
DRAFT_ASKED = (
    "A person on the team, who has this conversation now, asks you something for themselves: "
    "{question}. Answer them, not the customer, in one or two short sentences, with only what your "
    "tools and what you were told say. Say so when you don't know."
)
DRAFT_NOTE = "The person on the team said of it: {note}. Write it again so."
NOT_WHILE_DRAFTING = (
    "Not done, because you are drafting: the person on the team sees that you would do it, and "
    "decides. Go on with the draft, and never say that it is done."
)
DRAFT_FIRST = "(No new message from them: everything they wrote was answered. {asks})"
LOOK_AGAIN_MIN = timedelta(minutes=10)  # a quiet look sets the next one no sooner than this


class Quiet(BaseModel):
    """Send nothing now (only when looking again on your own, with no new message from them):
    nothing waits on them, or they were already reminded since they last wrote. When a step of
    theirs is still open, a short, warm reminder is better than silence. Their next message
    always gets an answer."""

    why: str = Field(description="a few words on why nothing is sent now, written first")
    look_again: str | None = Field(
        None,
        description="when to look again if they still haven't written, as '30m', '2h', '1d'; "
        "none: not again (their next message decides)",
    )


WAITED = "You waited for more before answering: {why}"
# A reply that was not sent because they wrote again first (meydan.runtime: supersede).
DONE = "Already done in a reply that was not sent ({why}); not again: {done}"
UNSENT = "You were going to say this, but it was not sent: {unsent}"
# What the last reply carried that could not go (meydan.reply: an attachment left out).
LEFT_OUT = (
    "Your last reply also carried this, but it could not be sent and never reached them: "
    "{left_out}. Never say it went; attach it again only if it is still wanted."
)
# Something the system tells the agent about the conversation (meydan.problems, a message held
# back): never something the person or the agent said.
NOTE = "(System note, not from them: {note})"


def said(turn: Any) -> str:
    """The person's messages in a turn as the model reads them by default: each as `describe`
    reads it (a photo named, not only its caption)."""
    lines = (describe(seen_kind(m.kind, m.payload), m.text) for m in turn.messages)
    return "\n".join(x for x in lines if x)


class AgentHandler:
    """An agent as a turn handler. Built by `handler`; call it with a turn, as the runtime does.

    For tests and evals, `run(turn, history)` runs the agent without the database, and
    `prompt(turn)` and `messages(output, turn)` are what a turn is given and what it sends."""

    def __init__(
        self,
        agent: Any,
        *,
        engine: Any = None,
        tables: Any = None,
        deps: Callable[[Any], Any] = lambda turn: turn,
        clock: Clock | None = None,
        now: Callable[[Any], Sequence[str]] | None = None,
        said: Callable[[Any], str] | None = None,
        messages: Callable[[Any, Any], list[Outbound]] | None = None,
        history_lines: int = 30,
        timeout_s: float = 45,
        since: Callable[[Any], datetime | None] | None = None,
        images: bool = False,
        history_images: int = 0,
        problems: Any = None,
        audio: bool = False,
    ):
        if audio:
            from meydan.speech import must_hear  # noqa: PLC0415

            must_hear(getattr(agent, "model", None))
        self.agent = agent
        self.problems = problems  # meydan.problems.Policy: which problems the agent reads
        self.images, self.history_images = images, history_images
        self.audio = audio  # the turn's recordings go to the model, beside their words
        self.engine, self.tables = engine, tables
        self.deps, self.clock, self.now, self.said = deps, clock, now, said
        self._messages = messages
        self.history_lines, self.timeout_s, self.since = history_lines, timeout_s, since

    def prompt(self, turn: Any) -> str:
        """What the model reads for this turn: what the person wrote, then what is true now."""
        lines = []
        if self.clock is not None:
            lines.append(f"Now ({self.clock.zone}): {self.clock.format_datetime(self.clock.now())}")
        if self.now is not None:
            lines.extend(self.now(turn))
        if self.tables is not None and getattr(turn, "actor_id", None) is not None:
            with self.engine.connect() as conn:
                lines.extend(waiting(conn, self.tables, turn.actor_id, self.clock))
        why = getattr(turn, "why", None)
        back = getattr(turn, "handed_off", None)
        what = ": ".join(x for x in (back.name, back.note) if x) if back else ""
        ctx = current_turn()
        drafting = ctx.drafting if ctx is not None else None
        if drafting is not None:
            asks = (
                [DRAFT_ASKED.format(question=drafting.question)]
                if drafting.question
                else [DRAFTING]
            )
            if drafting.before:
                asks.append(DRAFT_BEFORE.format(before=" / ".join(drafting.before)))
            if drafting.note:
                asks.append(DRAFT_NOTE.format(note=drafting.note))
            if not turn.messages:
                return DRAFT_FIRST.format(asks=" ".join(asks)) + (
                    "\n\n(" + "\n".join(lines) + ")" if lines else ""
                )
            lines.extend(asks)
        if not turn.messages:
            asks = HANDED_BACK.format(what=what) if back else FOLLOW_UP.format(why=why or "")
            return asks + ("\n\n(" + "\n".join(lines) + ")" if lines else "")
        if back:
            lines.append(NOBODY_CAME.format(what=what))
        if why and not why.startswith(("send", "whole")):  # it held them (meydan.timing)
            lines.append(WAITED.format(why=why))
        if done := getattr(turn, "done", ()):
            meanwhile = "a person had it" if back else "they wrote again meanwhile"
            lines.append(DONE.format(why=meanwhile, done=", ".join(done)))
        if left_out := getattr(turn, "left_out", ()):
            lines.append(LEFT_OUT.format(left_out=", ".join(left_out)))
        if unsent := getattr(turn, "unsent", ()):
            lines.append(UNSENT.format(unsent=" / ".join(unsent)))
        lines.extend(NOTE.format(note=n.text) for n in self._latest_notes(turn))
        text = self.said(turn) if self.said is not None else (said(turn) or NO_TEXT)
        return f"{text}\n\n(" + "\n".join(lines) + ")" if lines else text

    def content(self, turn: Any) -> str | list[Any]:
        """The prompt, with the turn's photos in front of it when the model sees images
        (`images=True`) and its recordings when it hears (`audio=True`): bytes from meydan.media,
        each labelled when there are several of its kind."""
        text = self.prompt(turn)
        keys = [m.media for m in turn.messages if getattr(m, "media", None)]
        if not (self.images or self.audio) or not keys or self.engine is None:
            return text
        parts: list[Any] = []
        for wanted, kind, label in (
            (self.images, "image/", "Image"),
            (self.audio, "audio/", "Voice message"),
        ):
            found = self._load(self._of(keys, kind)) if wanted else {}
            for n, key in enumerate(k for k in keys if k in found):
                if len(found) > 1:
                    parts.append(f"{label} {n + 1}:")
                data, mime = found[key]
                if kind == "audio/":
                    heard = self._heard(data, mime)
                    if heard is None:
                        continue
                    data, mime = heard
                parts.append(BinaryContent(data=data, media_type=mime))
        return [*parts, text] if parts else text

    def _heard(self, data: bytes, mime: str) -> tuple[bytes, str] | None:
        """A recording as this agent's model reads it; None when it can't be made so (its words,
        if they were written down, are in the text)."""
        from meydan.bus import PermanentError  # noqa: PLC0415
        from meydan.speech import ready  # noqa: PLC0415

        try:
            return ready(data, mime, self.agent.model)
        except PermanentError as e:
            log.warning("a voice message is left out of the prompt: %s", e)
            return None

    def _of(self, keys: list[str], kind: str) -> list[str]:
        """Those of `keys` whose file is of this type ("image/", "audio/"), in their order."""
        m = self.tables.media
        with self.engine.connect() as conn:
            rows = conn.execute(m.select().with_only_columns(m.c.key, m.c.mime)
                                .where(m.c.key.in_(keys)))  # fmt: skip
            mimes = {r.key: r.mime for r in rows}
        return [k for k in keys if mimes.get(k, "").startswith(kind)]

    def _load(self, keys: Iterable[str]) -> dict[str, tuple[bytes, str]]:
        """Files by key, read from meydan.media; a file that is gone is left out."""
        from meydan import media  # noqa: PLC0415

        found: dict[str, tuple[bytes, str]] = {}
        with self.engine.connect() as conn:
            for key in dict.fromkeys(keys):
                try:
                    found[key] = media.load(conn, self.tables, key)
                except media.MediaMissingError:
                    continue
        return found

    def messages(self, output: Any, turn: Any) -> list[Outbound]:
        """What a reply sends: its bubbles, or what the app makes of its output."""
        if self._messages is not None:
            return self._messages(output, turn)
        return output.outbound()

    def _lines(self, turn: Any) -> list[Any]:
        """The transcript this turn reads (meydan.runtime.conversation), from `since` on."""
        if self.engine is None:
            return []
        from meydan.runtime.conversation import transcript  # noqa: PLC0415

        with self.engine.connect() as conn:
            lines = transcript(conn, self.tables, turn.conversation_id, self.history_lines,
                               problems=self.problems)  # fmt: skip
        start = self.since(turn) if self.since is not None else None
        return [line for line in lines if start is None or line.at > start]

    @staticmethod
    def _split(lines: list[Any]) -> tuple[list[Any], list[Any]]:
        """The lines, and the notes after the last thing said: those go with this turn's
        message (a history ends with what was said)."""
        n = len(lines)
        while n and lines[n - 1].direction == "note":
            n -= 1
        return lines[:n], lines[n:]

    def _latest_notes(self, turn: Any) -> list[Any]:
        return self._split(self._lines(turn))[1]

    def history(self, turn: Any) -> list[ModelMessage]:
        """The conversation so far, as the model is given it. None without a database."""
        lines, _ = self._split(self._lines(turn))
        recent: list[str] = []
        if self.images and self.history_images:
            keys = [x.media for x in lines if x.media and x.direction == "in"]
            recent = self._of(keys, "image/")[-self.history_images :] if keys else []
        return history(lines, self._load(recent) if recent else None)

    async def run(
        self,
        turn: Any,
        history: Sequence[ModelMessage] = (),
        prompt: str | Sequence[Any] | None = None,
    ) -> Any:
        """One run of the agent for this turn, with a time limit; records its model calls."""
        from meydan import observe  # noqa: PLC0415

        prompt = self.prompt(turn) if prompt is None else prompt
        # Looking again on its own (no new message): it may also stay quiet (Quiet).
        ctx = current_turn()
        drafts = ctx is not None and ctx.drafting is not None
        looks = not turn.messages and not drafts
        more = {"output_type": [self.agent.output_type, Quiet]} if looks else {}
        if drafts and ctx.drafting.settings:
            more["model_settings"] = ctx.drafting.settings
        async with asyncio.timeout(self.timeout_s):
            result = await self.agent.run(
                prompt, deps=self.deps(turn), message_history=list(history), **more
            )
        observe.record_run(result)
        return result

    async def __call__(self, turn: Any) -> list[Outbound]:
        # `now`, `said` and `messages` are the app's and may read its database: they run off the
        # event loop, like the history, so one slow query never holds every other conversation.
        past = await asyncio.to_thread(self.history, turn)
        prompt = await asyncio.to_thread(self.content, turn)
        result = await self.run(turn, past, prompt)
        if isinstance(result.output, Quiet):
            quiet(result.output)
            return []
        out = await asyncio.to_thread(self.messages, result.output, turn)
        return filled(out)


@dataclass(frozen=True)
class Owed:
    key: str
    message: Outbound
    said: Callable[[str], bool]


def _folded(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def owe(key: str, message: Outbound, said: Callable[[str], bool] | None = None) -> None:
    """For a tool: this turn's reply must carry `message` (a form's next question, a required
    notice). Once the model has replied, meydan adds it after the reply unless `said(text)`, read
    on the reply's text, says it is there already (default: its words appear in the reply, any
    case and punctuation). `key` names it: one per key and turn, a later one replaces it (a form
    answered twice in a turn owes only its newest next question). The keys meydan had to add go
    in `turn.replied` as `filled`, to see how often a model leaves them out. Outside a turn
    (a test, an eval): nothing."""
    ctx = current_turn()
    if ctx is None:
        return
    words = _folded(message.text)
    ctx.owed[:] = [o for o in ctx.owed if o.key != key]
    ctx.owed.append(Owed(key, message, said or (lambda text: words in _folded(text))))


def settled(key: str) -> None:
    """What was owed under `key` is no longer owed (a form completed in the same turn)."""
    ctx = current_turn()
    if ctx is not None:
        ctx.owed[:] = [o for o in ctx.owed if o.key != key]


def filled(out: list[Outbound]) -> list[Outbound]:
    """The reply with what the turn owes and the reply did not say, added at its end."""
    ctx = current_turn()
    if ctx is None or not ctx.owed:
        return out
    text = "\n".join(m.text for m in out if m.text)
    for o in ctx.owed:
        if not o.said(text):
            out.append(o.message)
            ctx.filled.append(o.key)
    return out


def waiting(conn: Any, t: Any, actor_id: Any, clock: Clock | None = None) -> list[str]:
    """What waits on someone's answer, as the turn's view reads it, so the model never guesses:
    the questions asked of this person with buttons still unanswered (their words, until when),
    and what this person waits for from someone else (an invitation they sent). From meydan's
    expectations; the app adds its own (an open form, something it owes) with `now=`."""
    from sqlalchemy import String, and_, cast, func, select  # noqa: PLC0415

    from meydan.channels.base import Outbound  # noqa: PLC0415
    from meydan.channels.local import render  # noqa: PLC0415

    e, o, cl = t.expectations, t.outbox, t.claims
    mine = select(cl.c.identity_id).where(
        cl.c.actor_id == actor_id, cl.c.state == "active", cl.c.valid_to.is_(None)
    )
    rows = conn.execute(
        select(e.c.id, e.c.kind, e.c.expires_at, e.c.identity_id.in_(mine).label("theirs"),
               o.c.message)
        .outerjoin(o, and_(o.c.ref == func.concat("expect:", cast(e.c.id, String))))
        .where(e.c.state == "pending", e.c.expires_at > func.clock_timestamp(),
               (e.c.identity_id.in_(mine)) | (e.c.created_by == actor_id))
        .order_by(e.c.created_at)
    ).all()  # fmt: skip

    def when(at: datetime) -> str:
        return clock.format_datetime(at) if clock is not None else at.isoformat(timespec="minutes")

    out = []
    for r in rows:
        asked = render(Outbound.from_payload(r.message)) if r.message else f"({r.kind})"
        if r.theirs:
            out.append(f"Asked them, waiting for their tap: {asked} (until {when(r.expires_at)})")
        else:
            out.append(f"They wait for someone else's answer ({r.kind}, until "
                       f"{when(r.expires_at)})")  # fmt: skip
    return ["Waiting now:", *(f"- {x}" for x in out)] if out else []


def quiet(q: Quiet) -> None:
    """A quiet look: nothing sent; when it says so, the next look goes on the turn (the runtime
    sets it as the conversation's follow-up), no sooner than LOOK_AGAIN_MIN."""
    from meydan.timing import duration  # noqa: PLC0415 (timing imports the runtime)

    ctx = current_turn()
    if ctx is not None:
        ctx.quiet = q.why[:500]
    try:
        after = duration(q.look_again)
    except ValueError:
        after = None
    if ctx is not None and after is not None:
        at = datetime.now(UTC) + max(after, LOOK_AGAIN_MIN)
        ctx.look_again = (at, f"looking again (quiet before: {q.why})"[:500])


def handler(agent: Any, **options: Any) -> AgentHandler:
    """`agent` (a Pydantic AI agent whose output is a `meydan.reply.Reply`) as a turn handler.

    Options: `engine` and `tables` (history from the transcript; left out: none), `deps(turn)`
    (what the agent's tools are given; left out: the turn), `clock` (the time now, at the end of
    each message), `now(turn)` (more lines that are true only now, read on every turn),
    `said(turn)` (what the model reads of the person's messages; left out: their text, or a note
    that there was none), `messages(output, turn)` (what a reply sends; left out: its bubbles),
    `history_lines`, `timeout_s`, `since(turn)` (no history before this moment), `images` (the
    turn's photos go to the model; only for a model that reads images) and `history_images` (the
    last N photos of the history too), `audio` (the turn's voice messages go to the model as they
    were spoken, beside their words; only for a model that hears, else ValueError: docs/media.md),
    `problems` (a meydan.problems.Policy: the problems the agent reads as notes in the
    conversation). `now`, `said` and `messages` may read the app's database: they run off the
    event loop."""
    return AgentHandler(agent, **options)

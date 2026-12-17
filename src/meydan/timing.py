"""Timing: after each message, send now or wait, until when, and why (extras `runtime`; the
model decider needs `agent`).

    from meydan.timing import Timing, follow_up_after, reply_after
    waits = [                                                   # the app's ways to wait
        reply_after("opening", "30s", "only a greeting, no question yet"),
        reply_after("in_pieces", "2m", "one thought sent as short pieces"),
        follow_up_after("their_move", "1h", "the next step is theirs"),
    ]
    Runtime(..., timing=Timing(model, waits))
    Timing(model, waits, patience="patient", follow_ups=0)     # one knob each
    Timing.from_env(model, waits)  # TIMING=off, TIMING_PATIENCE, TIMING_FOLLOW_UPS

meydan gives the parts (`reply_after`, `follow_up_after`, `no_answer`) and suggests no set: which
ways to wait an app has, and how it describes them, are the app's.

The same decision runs when the person writes and when the agent has written:
- They wrote: `send` answers now. `wait` of a kind with `reply_after` (they are still writing)
  holds their message until then and the turn answers it then (`meydan.runtime.hold`); a kind
  with `follow_up_after` (the next step is theirs) answers now and looks again then, or at the
  time they named (`meydan.runtime.follow_up`). A new message from them decides again. A kind
  with no time (`no_answer`) opens no turn: their message is left unanswered, so a wrong decision
  leaves a person waiting. Add one only where that is wanted.
- The agent wrote (`turn.replied`): a `follow_up_after` kind sets a follow-up, unless one is set
  already (their message chose it): if they don't write by then, the agent looks again on its
  own, `Turn.why` saying why. Anything else sets none. At most `follow_ups` in a row without an
  answer.
The model fills a Pydantic decision built from the waits: `reason` first, then `next`, a `Send`
or a `Wait` of one of them, each with its description and time ("30s", "2m", "1h"; None: no
time). A decision model written by hand works too (`kinds(decision)` checks it). A decider that
fails or is late falls back: they wrote, answer now; the agent wrote, no follow-up. A channel
whose messages are whole (`meydan.rules`, `in_pieces=False`) answers each message at once.
docs/timing.md has an example set of waits to start from.
"""

import asyncio
import inspect
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal, Union, get_args, get_origin
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, BaseModel, Field, create_model, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Connection, Engine, and_, func, or_, select

from meydan.bus import DomainEvent, Later, PermanentError, Subscriber
from meydan.rules import DEFAULT, Rules
from meydan.runtime.follow_up import drop, follow_up
from meydan.runtime.hold import hold
from meydan.runtime.ingest import INGESTED
from meydan.runtime.tables import RuntimeTables
from meydan.runtime.worker import REPLIED

if TYPE_CHECKING:
    from meydan.clock import Clock
    from meydan.runtime.core import Runtime

log = logging.getLogger("meydan.timing")


class Send(BaseModel):
    """They finished a whole thought (a question, a request, an answer): answer now."""

    action: Literal["send"]


@dataclass(frozen=True)
class WaitKind:
    """One way to wait, as an app declares it: its name, what the model reads to choose it, and
    its time (`reply_after`, `follow_up_after`, or none: `no_answer`)."""

    name: str
    description: str
    key: str  # "reply_after" or "follow_up_after"
    after: str | None  # "30s", "2m", "1h"; None: no time


def reply_after(name: str, after: str, description: str) -> WaitKind:
    """They are still writing: hold their message, answer `after` from the newest one."""
    return WaitKind(name, description, "reply_after", after)


def follow_up_after(name: str, after: str, description: str) -> WaitKind:
    """The next step is theirs: answer now, and look again `after` if they don't write (or at the
    time they named, `until`)."""
    return WaitKind(name, description, "follow_up_after", after)


def no_answer(name: str, description: str) -> WaitKind:
    """Nothing to answer: no turn opens and their message stays unanswered. A wrong choice leaves
    a person waiting, so add it only where that is what you want."""
    return WaitKind(name, description, "reply_after", None)


UNTIL = "for a kind they named a time for: that time, with its offset"


def _decision(*ways: WaitKind, name: str = "Decision") -> type[BaseModel]:
    """The decision model for these ways to wait: `reason` first, then `next`, a `Send` or a
    `Wait` of one of them (each with its description and time, which the model reads)."""
    if not ways:
        raise ValueError("a decision needs at least one way to wait (reply_after, ...)")
    names = [w.name for w in ways]
    if len(set(names)) != len(names):
        raise ValueError(f"each way to wait has its own name: {names}")
    options = tuple(
        Annotated[Literal[w.name], Field(description=w.description,  # type: ignore[valid-type]
                                         json_schema_extra={w.key: w.after})]
        for w in ways
    )  # fmt: skip
    wait = create_model(
        "Wait",
        __doc__="Wait: for more from them, for their answer, or for nothing.",
        action=(Literal["wait"], ...),
        kind=(Union[options], ...),  # type: ignore[valid-type]  # noqa: UP007
        until=(datetime | None, Field(None, description=UNTIL)),
    )
    made = create_model(
        name,
        __doc__="What to do after the newest message.",
        reason=(str, Field(description="a few words on why, written first")),
        next=(Union[Send, wait], Field(discriminator="action")),  # type: ignore[valid-type]  # noqa: UP007
    )
    kinds(made)  # the same check as a model written by hand
    return made


@dataclass(frozen=True)
class Line:
    who: Literal["person", "agent"]
    text: str
    gap_s: float  # seconds since the line before it (0 for the first)


@dataclass(frozen=True)
class Moment:
    """The conversation's last lines, in order (the last is the newest), whose they are, and the
    time now where the app is (to place a time they name)."""

    lines: tuple[Line, ...]
    channel: str
    now: datetime
    ahead: timedelta = timedelta(0)  # how far the app's clock is ahead of the database's

    @property
    def last_from(self) -> str:
        return self.lines[-1].who if self.lines else "person"


Decide = Callable[[Moment, type[BaseModel]], Awaitable[BaseModel]]
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def duration(text: str | None) -> timedelta | None:
    """'30s', '2m', '1h30m' as a time; None stays None (no time)."""
    if text is None:
        return None
    parts = re.findall(r"(\d+(?:\.\d+)?)([smhd])", text)
    if not parts or "".join(n + u for n, u in parts) != text.replace(" ", ""):
        raise ValueError(f"not a reply_after: {text!r} (write e.g. '30s', '2m', '1h')")
    return timedelta(**{_UNITS[u]: float(n) for n, u in parts})


def _options(annotation: Any) -> list[tuple[str, FieldInfo | None]]:
    """Each value a Literal allows, with the Field it was annotated with (or None)."""
    if get_origin(annotation) is Annotated:
        inner, *meta = get_args(annotation)
        info = next((m for m in meta if isinstance(m, FieldInfo)), None)
        return [(v, info or i) for v, i in _options(inner)]
    if get_origin(annotation) is Literal:
        return [(str(v), None) for v in get_args(annotation)]
    return [o for a in get_args(annotation) for o in _options(a)]


@dataclass(frozen=True)
class Kind:
    """A wait kind's time: `reply_after` holds their message until then (they are still writing);
    `follow_up_after` answers now and looks again then (the next step is theirs). None: no time."""

    after: timedelta | None
    follow_up: bool


KEYS = ("reply_after", "follow_up_after")


def kinds(decision: type[BaseModel]) -> dict[str, Kind]:
    """Each wait kind of a decision model with its time; checks the model's shape."""
    nxt = decision.model_fields.get("next")
    if nxt is None or "reason" not in decision.model_fields:
        raise ValueError(f"{decision.__name__} needs `reason` and `next: Send | Wait`")
    actions = {}
    for model in get_args(nxt.annotation) or (nxt.annotation,):
        for name, _ in _options(model.model_fields["action"].annotation):
            actions[name] = model
    if set(actions) != {"send", "wait"}:
        raise ValueError(f"next must be a Send or a Wait, got {sorted(actions)}")
    field = actions["wait"].model_fields["kind"]  # one option: its Field is the field's own
    found: dict[str, Kind] = {}
    for kind, info in _options(field.annotation):
        extra = getattr(info or field, "json_schema_extra", None)
        keys = [k for k in KEYS if isinstance(extra, dict) and k in extra]
        if len(keys) != 1:
            raise ValueError(
                f"wait kind {kind!r} needs one of reply_after, follow_up_after (json_schema_extra)"
            )
        found[kind] = Kind(duration(extra[keys[0]]), keys[0] == "follow_up_after")  # type: ignore[index]
    return found


# How long to wait for the person, all of a decision's times at once: quick halves them, patient
# doubles them. A time the person named is kept as they said it.
PATIENCE = {"quick": 0.5, "normal": 1.0, "patient": 2.0}
Patience = Literal["quick", "normal", "patient"]


class TimingSettings(BaseSettings):
    """What operations may change without a release, from the environment (or `.env`):
    TIMING=off turns timing off (the runtime answers `debounce_s` after the last message),
    TIMING_PATIENCE=quick|normal|patient, TIMING_FOLLOW_UPS=0 (no follow-ups) or more."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    enabled: bool = Field(True, validation_alias=AliasChoices("TIMING", "timing"))
    # None: not set, the app's own choice stands (a default here would overrule it unasked).
    patience: Patience | None = Field(
        None, validation_alias=AliasChoices("TIMING_PATIENCE", "timing_patience")
    )
    follow_ups: int | None = Field(
        None, ge=0, validation_alias=AliasChoices("TIMING_FOLLOW_UPS", "timing_follow_ups")
    )

    @field_validator("enabled", mode="before")
    @classmethod
    def _switch(cls, v: Any) -> Any:
        return {"on": True, "off": False}.get(str(v).strip().lower(), v)


def _decider(model_or_decide: Any, notes: str | None = None) -> Decide:
    """A decider as given (an async `(Moment, decision) -> decision`), or one asking this model
    (a Pydantic AI model or its name), its instructions followed by the app's `notes`."""
    if inspect.iscoroutinefunction(model_or_decide) or inspect.iscoroutinefunction(
        getattr(model_or_decide, "__call__", None)  # noqa: B004 (an object whose call is async)
    ):
        return model_or_decide
    instructions = f"{INSTRUCTIONS}\n\n{notes.strip()}" if notes and notes.strip() else INSTRUCTIONS
    return model_decider(model_or_decide, instructions)


class Timing:
    """`Timing(model, waits)`: the app's ways to wait (`reply_after`, `follow_up_after`,
    `no_answer`; or a decision model of its own), chosen by `model` (a Pydantic AI model or its
    name) or any async decider. `patience` scales every time; `follow_ups=0`: none (they are
    answered, never looked at again on our own). `Timing.from_env(model, waits)`: the same, with
    what operations set (`TimingSettings`), or None when TIMING=off."""

    def __init__(
        self,
        model: Any,
        waits: "Sequence[WaitKind] | type[BaseModel] | None" = None,
        *,
        patience: Patience = "normal",
        follow_ups: int = 1,
        timeout_s: float = 10.0,
        tz: str = "UTC",
        most: timedelta = timedelta(hours=24),
        lines: int = 10,
        clock: "Clock | None" = None,
        settle_s: float = 0.0,
        notes: str | None = None,
    ):
        if not waits:
            raise TypeError(
                "Timing needs the app's ways to wait: Timing(model, [reply_after(...), "
                "follow_up_after(...)]) (from meydan.timing; docs/timing.md)"
            )
        decision = waits if isinstance(waits, type) else _decision(*waits)
        if patience not in PATIENCE:
            raise ValueError(f"patience is one of {list(PATIENCE)}, not {patience!r}")
        if follow_ups < 0:
            raise ValueError("follow_ups is 0 or more")
        factor = PATIENCE[patience]
        self.kinds = {
            name: Kind(k.after * factor if k.after is not None else None, k.follow_up)
            for name, k in kinds(decision).items()
        }
        self.patience = patience
        self.decide, self.decision = _decider(model, notes), decision
        # A message is decided at once (settle_s 0): the newest message's decision is the one
        # that counts and an older one is read with it, also when it comes while deciding.
        # settle_s > 0 waits that long for more first: fewer decider calls, every message later.
        self.settle_s = settle_s
        # The app's clock (the time the model is told, and places a time they name in); waits are
        # kept on the database's. They differ only where the app's is moved (meydan.dev).
        self.clock = clock
        zone = clock.zone if clock is not None else tz
        self.timeout_s, self.tz, self.most = timeout_s, ZoneInfo(zone), most
        self.follow_ups, self.lines = follow_ups, lines
        self.engine: Engine | None = None
        self.t: RuntimeTables | None = None
        self.rules: Rules = DEFAULT

    @classmethod
    def from_env(
        cls, model: Any, waits: "Sequence[WaitKind] | type[BaseModel] | None" = None, **options: Any
    ) -> "Timing | None":
        """Timing as operations set it in the environment (`TimingSettings`): None when
        TIMING=off. `options` are the app's (timeout_s, clock, follow_ups, ...); a patience or
        follow-ups the environment sets comes before the app's, one it leaves unset does not."""
        ops = TimingSettings()
        if not ops.enabled:
            return None
        set_ = {k: v for k, v in (("patience", ops.patience), ("follow_ups", ops.follow_ups))
                if v is not None}  # fmt: skip
        return cls(model, waits, **{**options, **set_})

    @property
    def hold_new_s(self) -> float:
        """Each new message is held this long while the decision is made (longer than it may
        take): no turn starts before it."""
        return self.timeout_s + self.settle_s + 3.0

    def bind(self, runtime: "Runtime") -> list[Subscriber]:
        """Called by `Runtime(timing=...)`: its database, and the subscribers it runs."""
        self.engine, self.t, self.rules = runtime.engine, runtime.t, runtime.rules
        channel = runtime.serves
        return [
            Subscriber(f"meydan.timing.wrote:{channel or 'any'}", (INGESTED,), self.they_wrote,
                       channel=channel, lease_s=60),
            Subscriber(f"meydan.timing.replied:{channel or 'any'}", (REPLIED,), self.we_wrote,
                       channel=channel, lease_s=60),
        ]  # fmt: skip

    # They wrote: hold their message until it is time to answer.
    async def they_wrote(self, event: DomainEvent) -> Later | None:
        if event.subject_id is None:
            raise PermanentError("no message")
        found = await asyncio.to_thread(self._message, event.subject_id)
        if found is None:
            return None  # answered already
        conversation_id, channel, received_at, age_s, newer = found
        if self.rules.of(channel).in_pieces is False:
            await asyncio.to_thread(self._hold, event.subject_id, 0, "whole", True)
            return None
        if newer:  # a newer message decides for the whole thought; this one is read with it
            await asyncio.to_thread(self._hold, event.subject_id, 0, NEWER, True)
            return None
        if age_s < self.settle_s:  # more may come right away: decide once it settles
            return Later(self.settle_s - age_s)
        moment = await asyncio.to_thread(self.moment, conversation_id, channel)
        decided = await self._decide(moment)
        again = await asyncio.to_thread(self._message, event.subject_id)
        if again is not None and again[4]:  # a newer one came while deciding: it decides
            await asyncio.to_thread(self._hold, event.subject_id, 0, NEWER, True)
            return None
        if decided is None or decided.next.action == "send":
            why = decided.reason if decided else "answered now (no decision)"
            await asyncio.to_thread(self._hold, event.subject_id, 0, f"send: {why}", True)
            return
        kind = decided.next.kind
        at = self._at(decided.next, received_at, moment)
        if at is None:
            said = f"{kind}: {decided.reason}"
            await asyncio.to_thread(self._hold, event.subject_id, 0, said, False)
            return
        if self.kinds[kind].follow_up:  # the next step is theirs: answer now, look again then
            why = f"follow up ({kind}): {decided.reason}"
            if self.follow_ups == 0:  # no follow-ups: only answered now
                said = f"send ({kind}): {why}"
                await asyncio.to_thread(self._hold, event.subject_id, 0, said, True)
                return
            await asyncio.to_thread(
                self._answer_then_follow_up, event.subject_id, conversation_id, at, kind, why
            )
            return
        said = f"{kind}, until {at.astimezone(self.tz):%H:%M:%S}: {decided.reason}"
        seconds = (at - received_at).total_seconds()
        await asyncio.to_thread(self._hold, event.subject_id, seconds, said, True)

    # The agent wrote: follow up later, if their answer doesn't come.
    async def we_wrote(self, event: DomainEvent) -> None:
        conversation_id = event.subject_id
        if conversation_id is None:
            raise PermanentError("no conversation")
        state = await asyncio.to_thread(self._after_reply, conversation_id)
        if state is None:
            return  # they wrote meanwhile (their message decides), or follow-ups used up
        channel, now = state
        seen = await asyncio.to_thread(self._newest, conversation_id)
        moment = await asyncio.to_thread(self.moment, conversation_id, channel)
        decided = await self._decide(moment)
        if decided is None or decided.next.action == "send":
            return
        # Only a kind whose next step is theirs looks again; "still writing" doesn't apply here.
        follows = self.kinds[decided.next.kind].follow_up
        at = self._at(decided.next, now, moment) if follows else None
        with self._engine().begin() as conn:
            if self._newest(conversation_id, conn) != seen:
                # They wrote, or we did, while it was decided: a follow-up belongs to the newest
                # line, and the newer line's own decision sets it (dev sim, 2026-12-03: one
                # decided before their answer was written after it and outlived the next reply).
                return
            if at is None:
                drop(conn, self._t(), conversation_id)
            else:
                why = f"follow up ({decided.next.kind}): {decided.reason}"
                follow_up(conn, self._t(), conversation_id, at, why)

    def _newest(self, conversation_id: uuid.UUID, conn: Connection | None = None) -> tuple:
        """The conversation's newest lines that each decide again (theirs, the agent's reply):
        what a decision was made from. What code sends after a reply (a form's buttons, a card)
        decides nothing, so it doesn't count."""
        t = self._t()
        i, o = t.inbox, t.outbox
        q_in = select(func.max(i.c.received_at)).where(i.c.conversation_id == conversation_id)
        q_out = select(func.max(o.c.created_at)).where(
            o.c.conversation_id == conversation_id,
            o.c.author == "agent",
            o.c.status.not_in(("failed", "dead", "cancelled", "superseded")),
        )
        if conn is not None:
            return conn.scalar(q_in), conn.scalar(q_out)
        with self._engine().connect() as c:
            return c.scalar(q_in), c.scalar(q_out)

    def _at(self, wait: BaseModel, base: datetime, moment: Moment) -> datetime | None:
        """When to answer or look again, on the database's clock: the time they named, or the
        kind's; None: no time."""
        after = self.kinds[wait.kind].after
        if after is None:
            return None
        until = getattr(wait, "until", None)
        if until is not None:
            if until.tzinfo is None:
                until = until.replace(tzinfo=self.tz)  # without an offset: the app's local time
            until -= moment.ahead  # named on the app's clock
        at = until or base + after
        return min(max(at, base), base + self.most)

    async def _decide(self, moment: Moment) -> Any:
        try:
            decided = await asyncio.wait_for(self.decide(moment, self.decision), self.timeout_s)
            if decided.next.action == "wait" and decided.next.kind not in self.kinds:
                raise ValueError(f"unknown wait kind {decided.next.kind!r}")
            return decided
        except Exception as e:  # noqa: BLE001 (fail loudly in the log, answer gracefully)
            log.warning("timing: the decider failed (%r): falling back", e)
            return None

    def _engine(self) -> Engine:
        if self.engine is None:
            raise RuntimeError("Timing is not bound: pass it as Runtime(timing=...)")
        return self.engine

    def _t(self) -> RuntimeTables:
        if self.t is None:
            raise RuntimeError("Timing is not bound: pass it as Runtime(timing=...)")
        return self.t

    def _answer_then_follow_up(
        self, inbox_id: uuid.UUID, conversation_id: uuid.UUID, at: datetime, kind: str, why: str
    ) -> None:
        with self._engine().begin() as conn:
            if hold(conn, self._t(), inbox_id, 0, f"send ({kind}): {why}"):
                follow_up(conn, self._t(), conversation_id, at, why)

    def _hold(self, inbox_id: uuid.UUID, seconds: float, reason: str, answer: bool) -> None:
        with self._engine().begin() as conn:
            hold(conn, self._t(), inbox_id, seconds, reason, answer=answer)

    def _message(self, inbox_id: uuid.UUID) -> tuple[uuid.UUID, str, datetime, float, bool] | None:
        """Its conversation, channel and arrival; how many seconds ago it came; and whether a
        newer message from them came after it. None once it was answered."""
        i = self._t().inbox
        with self._engine().connect() as conn:
            r = conn.execute(
                select(
                    i.c.conversation_id,
                    i.c.channel,
                    i.c.received_at,
                    i.c.processed_at,
                    func.clock_timestamp().label("now"),
                ).where(i.c.id == inbox_id)
            ).first()
            if r is None or r.processed_at is not None:
                return None
            newer = conn.scalar(
                select(func.count()).where(
                    i.c.conversation_id == r.conversation_id,
                    # after it: later, or in the same delivery and stored after it (uuidv7)
                    or_(
                        i.c.received_at > r.received_at,
                        and_(i.c.received_at == r.received_at, i.c.id > inbox_id),
                    ),
                )
            )
        age = (r.now - r.received_at).total_seconds()
        return r.conversation_id, r.channel, r.received_at, age, bool(newer)

    def _after_reply(self, conversation_id: uuid.UUID) -> tuple[str, datetime] | None:
        """(channel, now) when a follow-up may be set: nothing from them waits, none is set (their
        message chose one), and fewer than `follow_ups` ran since their last message."""
        t = self._t()
        i, tu, cv = t.inbox, t.turns, t.conversations
        with self._engine().connect() as conn:
            channel, now, pending = conn.execute(
                select(cv.c.channel, func.clock_timestamp(), cv.c.follow_up_at).where(
                    cv.c.id == conversation_id
                )
            ).one()
            waiting = conn.scalar(
                select(func.count()).where(
                    i.c.conversation_id == conversation_id, i.c.processed_at.is_(None)
                )
            )
            theirs = conn.scalar(
                select(func.max(i.c.received_at)).where(i.c.conversation_id == conversation_id)
            )
            ran = conn.scalar(
                select(func.count()).where(
                    tu.c.conversation_id == conversation_id,
                    tu.c.status == "replied",
                    tu.c.messages_in == 0,
                    *([tu.c.started_at > theirs] if theirs is not None else []),
                )
            )
        if waiting or pending is not None or ran >= self.follow_ups:
            return None
        return channel, now

    def moment(self, conversation_id: uuid.UUID, channel: str) -> Moment:
        t = self._t()
        i, o = t.inbox, t.outbox
        with self._engine().connect() as conn:
            now = conn.scalar(select(func.clock_timestamp()))
            theirs = conn.execute(
                # received_at: the database's clock, as our lines' (a phone's clock may be off)
                select(i.c.kind, i.c.text, i.c.received_at.label("at"), i.c.id)
                .where(i.c.conversation_id == conversation_id)
                .order_by(i.c.received_at.desc(), i.c.id.desc())
                .limit(self.lines)
            ).all()
            ours = conn.execute(
                select(o.c.message["text"].astext.label("text"), o.c.created_at.label("at"), o.c.id)
                .where(
                    o.c.conversation_id == conversation_id,
                    o.c.status.not_in(("failed", "dead", "cancelled", "superseded")),
                )
                .order_by(o.c.created_at.desc())
                .limit(self.lines)
            ).all()
        # In arrival order; messages that came in one delivery share a time: their ids order them
        rows = [("person", r.text if r.kind == "text" else f"[{r.kind}] {r.text or ''}".strip(),
                 r.at, str(r.id)) for r in theirs]  # fmt: skip
        rows += [("agent", r.text or "", r.at, str(r.id)) for r in ours]
        rows = sorted(rows, key=lambda r: (r[2], r[3]))[-self.lines :]
        lines, before = [], None
        for who, text, at, _ in rows:
            gap = (at - before).total_seconds() if before else 0.0
            lines.append(Line(who, text, round(gap, 1)))
            before = at
        app_now = self.clock.now() if self.clock is not None else now
        ahead = app_now - now if abs(app_now - now) > timedelta(seconds=5) else timedelta(0)
        return Moment(tuple(lines), channel, (now + ahead).astimezone(self.tz), ahead)


# The hold of a message a newer one came after: the state changed, and the newer one's decision
# (which reads both) is the one that counts.
NEWER = "new message came: decided with it, both read together"

INSTRUCTIONS = """You decide when an assistant in a chat should write, so that it answers a
person's whole thought once instead of interrupting, and follows up only when it helps. People
often send one thought as several short messages, make typos and fix them, or step away to check
or ask someone.

You get the conversation's last lines in order (the last is the newest), the seconds between
them, and the time now. If the newest line is the person's: send, or wait and for what; a short
answer ("ok", "yes") to what the assistant asked is a whole thought. If the newest line is the
assistant's: choose a kind that looks again only if looking again helps when they don't answer;
otherwise send, which here means nothing more from the assistant. Each wait kind holds the
assistant back until a time after which waiting longer is pointless; any new message asks you
again.
Interrupting a thought costs more than answering a little late; a needless follow-up costs more
than none. Write your reason first."""


def describe(moment: Moment) -> str:
    lines = [f"Now: {moment.now:%A %Y-%m-%d %H:%M %z}", "Conversation:"]
    for line in moment.lines:
        lines.append(f"- (+{line.gap_s}s) {line.who}: {line.text!r}")
    return "\n".join(lines)


def model_decider(model: Any, instructions: str = INSTRUCTIONS) -> Decide:
    """A decider that asks one model (a Pydantic AI model; the app picks which). The kinds'
    descriptions and times reach the model through the decision's schema."""
    from pydantic_ai import Agent  # noqa: PLC0415

    agents: dict[type[BaseModel], Any] = {}

    async def decide(moment: Moment, decision: type[BaseModel]) -> BaseModel:
        if decision not in agents:
            agents[decision] = Agent(model, output_type=decision, instructions=instructions)
        return (await agents[decision].run(describe(moment))).output

    return decide


__all__ = [
    "INSTRUCTIONS",
    "Decide",
    "Line",
    "Moment",
    "Send",
    "PATIENCE",
    "Timing",
    "TimingSettings",
    "WaitKind",
    "follow_up_after",
    "no_answer",
    "reply_after",
    "describe",
    "duration",
    "model_decider",
    "Kind",
    "kinds",
]

"""The operator: a person on the team stepping into a conversation the agent is having.

The vocabulary, by who starts it:

- **takeover** (a person starts it): they take the conversation over; while it holds, the agent
  does not answer it (the runtime's worker checks, `is_taken_over`), and every message is still
  received and recorded. A takeover has an end (`until`) or lasts until handed back.
- **handback** (a person starts it): they give it back to the agent.
- **handoff** (the machine starts it): the agent hands a conversation to a person
  (`meydan.handoff`). The hold is then held by `AGENT`, and whoever writes or takes it over has it.

And next to it:

- **Reading.** Each reader has a mark per conversation (`seen_until`); what came in after it is
  unread. A reader is a principal as text: a person's actor id, or, for a service key, whom the
  service acts for (`Principal.on_behalf_of`), so a dashboard's users each keep their own marks.
- **Writing.** A person writes as themselves: the message is queued with `author="staff"` and
  their actor, so every reader sees who wrote it. On channels with a customer-service window
  (WhatsApp: 24 hours after their last message) free text is refused once it has closed
  (`WindowClosedError`); a template is the way back.

Staff are actors too. A person known to another application (a dashboard's user) gets an actor
here through an identity in that application (`staff_actor`): scheme "staff", their id there.
The core has no web framework (like `meydan.auth`); `meydan.operator.web` (extra `api`) serves it.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from meydan import conversations
from meydan.channels.base import Address, Outbound
from meydan.rules import DEFAULT, Rules
from meydan.runtime import identity
from meydan.runtime.follow_up import drop as drop_follow_up
from meydan.runtime.handoff import AGENT, WHY
from meydan.runtime.reach import wrote_at
from meydan.runtime.review import waits
from meydan.runtime.tables import RuntimeTables
from meydan.runtime.waiting import given_up_unanswered


class WindowClosedError(Exception):
    """The channel's window for free-form messages has closed: send a template instead, where the
    channel has templates (WhatsApp); on Instagram, wait for the person to write."""


class NotFoundError(Exception):
    """No such conversation, or no message from them to answer."""


@dataclass(frozen=True)
class Answered:
    """A reply that went after what the writer saw: by the agent, or by someone on the team."""

    line: str  # "out:<id>", the thread's line id
    author: str  # "agent" or "staff"
    by: uuid.UUID | None  # the team member (staff), when known
    name: str | None  # their name


class AnsweredMeanwhileError(Exception):
    """Someone answered after what the writer saw (`seen`): show it, then let them send anyway
    (without `seen`), edit or give up. Two replies to one question is what this prevents."""

    def __init__(self, answered: Answered):
        super().__init__(f"answered meanwhile ({answered.author})")
        self.answered = answered


GONE = ("cancelled", "superseded", "failed", "dead")  # replies that never reached them


def answered_since(
    conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, seen: str
) -> Answered | None:
    """The first reply (the agent's or the team's) queued after the line `seen` ("in:<id>" or
    "out:<id>", as the thread shows it). ValueError: not a line of this conversation."""
    kind, _, raw = seen.partition(":")
    try:
        line_id = uuid.UUID(raw)
    except ValueError as e:
        raise ValueError(f"not a line: {seen!r}") from e
    i, o = t.inbox, t.outbox
    if kind == "in":
        at = conn.scalar(
            select(i.c.received_at).where(i.c.id == line_id, i.c.conversation_id == conversation_id)
        )
    elif kind == "out":
        at = conn.scalar(
            select(o.c.created_at).where(o.c.id == line_id, o.c.conversation_id == conversation_id)
        )
    else:
        at = None
    if at is None:
        raise ValueError(f"no line {seen!r} in this conversation")
    row = conn.execute(
        select(o.c.id, o.c.author, o.c.author_actor_id, t.actors.c.name)
        .outerjoin(t.actors, t.actors.c.id == o.c.author_actor_id)
        .where(
            o.c.conversation_id == conversation_id,
            o.c.created_at > at,
            o.c.id != line_id,
            o.c.author.in_(("agent", "staff")),
            o.c.status.not_in(GONE),
            ~waits(t),  # the agent's, not sent: it waits for the team
        )
        .order_by(o.c.created_at)
        .limit(1)
    ).first()
    if row is None:
        return None
    return Answered(f"out:{row.id}", row.author, row.author_actor_id, row.name)


STAFF_READ = "conversation.read"  # a person on the team read it (meydan.bus)


@dataclass(frozen=True)
class Takeover:
    taken_by: str
    until: datetime | None  # None: until handed back
    at: datetime
    # The agent handed it off (meydan.handoff) and no person wrote yet: which handoff, and what
    # the person should know. None: a person took it on their own.
    handoff: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class Window:
    """Whether free-form text may go now: the channel's reply window from their last message."""

    open: bool
    until: datetime | None  # free text allowed until then; None: the channel has no window
    channel: str


@dataclass(frozen=True)
class Desk:
    """What a console's compose box needs for one conversation."""

    may_write: bool  # this reader may write here (their scope)
    window_open: bool  # free text may go now (False also when they never wrote)
    window_until: datetime | None  # until when; None: no window, or they never wrote
    taken_over: bool  # the team has it: the agent doesn't answer
    taken_by: str | None  # who took it over (a reader: an actor id, or whom a service acts for)
    taken_by_name: str | None  # their name, when they are an actor here
    until: datetime | None  # the takeover ends then; None: until handed back
    staff: dict[uuid.UUID, str | None]  # who wrote this conversation's staff messages: names
    handoff: str | None = None  # the agent handed it off: which of the app's handoffs
    handoff_note: str | None = None  # and what the person should know


def window(conn: Connection, runtime, conversation_id: uuid.UUID) -> Window | None:
    """The reply window of a conversation, from their last message; None if they never wrote."""
    i = runtime.t.inbox
    last = conn.execute(
        select(i.c.channel, wrote_at(i).label("wrote_at"), func.now().label("now"))
        .where(i.c.conversation_id == conversation_id)
        .order_by(wrote_at(i).desc())
        .limit(1)
    ).first()
    if last is None:
        return None
    span = runtime.rules.of(last.channel).reply_window  # the channel's rules, meydan/rules.py
    if span is None:
        return Window(True, None, last.channel)
    # from when they wrote, not when it reached us (meydan.runtime.reach.wrote_at)
    return Window(last.now - last.wrote_at <= span, last.wrote_at + span, last.channel)


def desk(conn: Connection, runtime, conversation_id: uuid.UUID, may_write: bool) -> Desk | None:
    """The window, the takeover and the staff authors of a conversation; None if there's none."""
    t = runtime.t
    cv, o, a = t.conversations, t.outbox, t.actors
    if conn.scalar(select(cv.c.id).where(cv.c.id == conversation_id)) is None:
        return None
    w = window(conn, runtime, conversation_id)
    hold = takeover_of(conn, t, conversation_id)
    holder = _actor_id(hold.taken_by) if hold else None
    staff = set(
        conn.scalars(
            select(o.c.author_actor_id).where(
                o.c.conversation_id == conversation_id,
                o.c.author == "staff",
                o.c.author_actor_id.is_not(None),
            )
        )
    )
    wanted = staff | ({holder} if holder else set())
    names = (
        {r.id: r.name for r in conn.execute(select(a.c.id, a.c.name).where(a.c.id.in_(wanted)))}
        if wanted
        else {}
    )
    return Desk(
        may_write=may_write,
        window_open=bool(w and w.open),
        window_until=w.until if w else None,
        taken_over=hold is not None,
        taken_by=hold.taken_by if hold else None,
        taken_by_name=names.get(holder) if holder else None,
        until=hold.until if hold else None,
        staff={k: names.get(k) for k in staff},
        handoff=hold.handoff if hold else None,
        handoff_note=hold.note if hold else None,
    )


def _actor_id(reader: str) -> uuid.UUID | None:
    """A person's reader is their actor id; a service's is whom it acts for (not an actor here)."""
    try:
        return uuid.UUID(reader)
    except ValueError:
        return None


# --- reading -------------------------------------------------------------------------------


def mark_read(
    conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, reader: str
) -> datetime:
    """This reader has seen everything that came in so far. Returns the mark (never moves back).

    Also a fact, `conversation.read` (meydan.bus): a person on the team has the conversation in
    front of them, so the runtime marks what they now saw "seen" on the channel. While a
    conversation is taken over that is the only "seen" its writer gets (meydan.runtime.ingest)."""
    from meydan.bus import emit  # noqa: PLC0415

    r = t.operator_reads
    now = conn.scalar(select(func.now()))
    stmt = insert(r).values(conversation_id=conversation_id, reader=reader[:200], seen_until=now)
    conn.execute(
        stmt.on_conflict_do_update(
            index_elements=[r.c.conversation_id, r.c.reader],
            set_={"seen_until": func.greatest(r.c.seen_until, stmt.excluded.seen_until)},
        )
    )
    cv = t.conversations
    channel = conn.scalar(select(cv.c.channel).where(cv.c.id == conversation_id))
    emit(conn, t, STAFF_READ, subject_id=conversation_id, channel=channel, data={"reader": reader})
    conversations.changed(conn, t, conversation_id, conversations.READ, {"reader": reader[:200]})
    return now


def unread(
    conn: Connection, t: RuntimeTables, reader: str, conversation_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """How many of their messages each conversation has that this reader hasn't seen."""
    if not conversation_ids:
        return {}
    i, r = t.inbox, t.operator_reads
    mark = (
        select(r.c.seen_until)
        .where(r.c.conversation_id == i.c.conversation_id, r.c.reader == reader[:200])
        .scalar_subquery()
    )
    rows = conn.execute(
        select(i.c.conversation_id, func.count())
        .where(
            i.c.conversation_id.in_(conversation_ids),
            (mark.is_(None)) | (i.c.received_at > mark),
        )
        .group_by(i.c.conversation_id)
    )
    return {row[0]: row[1] for row in rows}


# --- holding -------------------------------------------------------------------------------


class AlreadyTakenError(Exception):
    """Someone else has this conversation; taking it over needs `replace`."""

    def __init__(self, hold: "Takeover"):
        super().__init__(f"taken over by {hold.taken_by}")
        self.hold = hold


def takeover(
    conn: Connection,
    t: RuntimeTables,
    conversation_id: uuid.UUID,
    taken_by: str,
    for_: timedelta | None = None,
    *,
    replace: bool = False,
    extend_only: bool = False,
    rules: Rules = DEFAULT,
) -> Takeover:
    """Take a conversation over: the agent stops answering it, for `for_` or until `handback`.

    Someone else's takeover is not overwritten unless `replace` (AlreadyTakenError); one the agent
    handed off is anyone's to take, and stays marked until a person writes. With
    `extend_only` (what writing does) an existing takeover is never shortened: one until handed
    back stays so. The agent's replies queued and not yet sent are cancelled: once a person has
    it, nothing the agent drafted before goes out.

    What the agent had given up on and nobody answered waits again, as what arrives meanwhile
    does: the person answers it, or the agent does once it has the conversation back. Not what
    the channel (`rules`) no longer lets us answer."""
    h, o = t.operator_holds, t.outbox
    conn.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"operator:{conversation_id}", 0)))
    )
    now = conn.scalar(select(func.now()))
    until = now + for_ if for_ is not None else None
    held = takeover_of(conn, t, conversation_id)
    if held is not None and held.taken_by not in (taken_by[:200], AGENT) and not replace:
        raise AlreadyTakenError(held)
    if (
        extend_only
        and held is not None
        and (held.until is None or (until is not None and held.until >= until))
    ):
        until = held.until  # writing never shortens a takeover
    values = {
        "conversation_id": conversation_id,
        "taken_by": taken_by[:200],
        "until": until,
        "at": now,
        "handoff": held.handoff if held else None,
        "handoff_note": held.note if held else None,
    }
    stmt = insert(h).values(values)
    conn.execute(
        stmt.on_conflict_do_update(
            index_elements=[h.c.conversation_id],
            set_={k: v for k, v in values.items() if k != "conversation_id"},
        )
    )
    cancelled = conn.execute(
        update(o)
        .where(
            o.c.conversation_id == conversation_id,
            o.c.author == "agent",
            or_(o.c.status == "pending", waits(t)),
        )
        .values(status="cancelled", wait=None, last_error="taken over by a person", updated_at=now)
        .returning(o.c.id, o.c.conversation_id, o.c.status)
    ).all()
    conversations.statuses(conn, t, cancelled)
    _reopen_given_up(conn, t, conversation_id, rules)
    conversations.changed(conn, t, conversation_id, conversations.TAKEOVER,
                          {"taken_by": taken_by[:200], "until": until})  # fmt: skip
    return Takeover(taken_by[:200], until, now, values["handoff"], values["handoff_note"])


def _reopen_given_up(
    conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID, rules: Rules
) -> None:
    """Messages a turn gave up on wait for an answer again, their tries counted anew. At the
    takeover, not at the handback: a takeover can also run out, and nothing runs then."""
    i = t.inbox
    rows = conn.execute(
        select(i.c.id, i.c.channel, (func.now() - wrote_at(i)).label("age")).where(
            i.c.conversation_id == conversation_id, given_up_unanswered(t)
        )
    ).all()
    can = []
    for r in rows:
        window = rules.of(r.channel).reply_window
        if window is None or r.age <= window:
            can.append(r.id)
    if can:
        conn.execute(
            update(i)
            .where(i.c.id.in_(can))
            .values(processed_at=None, error=None, attempts=0, retry_at=None)
        )


def handback(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID) -> bool:
    """Hand it back to the agent. False: it wasn't taken over. The hold ends and stays written
    until the next one: a handoff given back is not asked for again (meydan.handoff)."""
    h = t.operator_holds
    now = conn.scalar(select(func.now()))
    ended = conn.execute(
        update(h)
        .where(h.c.conversation_id == conversation_id, (h.c.until.is_(None)) | (h.c.until > now))
        .values(until=now)
    )
    if not ended.rowcount:
        return False
    conversations.changed(conn, t, conversation_id, conversations.HANDBACK)
    return True


def takeover_of(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID) -> Takeover | None:
    """The hold on a conversation, if one is in force now."""
    found = takeovers(conn, t, [conversation_id])
    return found.get(conversation_id)


def takeovers(
    conn: Connection, t: RuntimeTables, conversation_ids: list[uuid.UUID]
) -> dict[uuid.UUID, Takeover]:
    if not conversation_ids:
        return {}
    h = t.operator_holds
    rows = conn.execute(
        select(h).where(
            h.c.conversation_id.in_(conversation_ids),
            (h.c.until.is_(None)) | (h.c.until > func.now()),
        )
    )
    return {
        r.conversation_id: Takeover(r.taken_by, r.until, r.at, r.handoff, r.handoff_note)
        for r in rows
    }


def is_taken_over(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID) -> bool:
    """For the worker: a conversation taken over gets no answer from the agent."""
    return takeover_of(conn, t, conversation_id) is not None


# --- staff and writing ---------------------------------------------------------------------

STAFF = "staff"  # the identity scheme of a person known to another application


def staff_actor(conn: Connection, t: RuntimeTables, ref: str, name: str | None = None) -> uuid.UUID:
    """The actor of a person on the team known to another application by `ref` (e.g. a dashboard
    user's id); made the first time, its display name kept up to date when one is given."""
    ident = identity.resolve(conn, t, Address(STAFF, ref[:255]))
    actor = identity.owner(conn, t, ident)
    if actor is None:
        actor = identity.new_actor(conn, t, "person", name)
        identity.claim(conn, t, ident, actor, "imported", evidence={"ref": ref[:255]})
    elif name:
        conn.execute(update(t.actors).where(t.actors.c.id == actor).values(name=name[:255]))
    return actor


def send(
    conn: Connection,
    runtime,
    conversation_id: uuid.UUID,
    text: str,
    by: uuid.UUID,
    *,
    messages: Sequence[Outbound] | None = None,
    take_over_for: timedelta | None = timedelta(minutes=30),
    taken_by: str | None = None,
    seen: str | None = None,
) -> uuid.UUID:
    """A person on the team writes `text` in a conversation, as themselves (`by`, an actor).

    `seen`: the last line they saw ("in:<id>" / "out:<id>"). If the agent or someone on the team
    answered after it, AnsweredMeanwhileError (nothing is sent): they look first. Without `seen`
    it is sent as it is (an app that doesn't want the check, or "send anyway").

    `messages`: send these in its place (several bubbles, a pin), e.g. a draft of the agent's
    (meydan.assist).

    It goes to whoever wrote last, from the endpoint they wrote to, queued like any message (paced,
    retried, its delivery recorded). Writing takes it over for `take_over_for` (None: not),
    so the agent doesn't answer over them. Raises NotFoundError (nobody to answer) or
    WindowClosedError (the channel's free-form window has closed). Returns the turn id."""
    t = runtime.t
    i = t.inbox
    last = conn.execute(
        select(i.c.channel, i.c.to, i.c.sender, i.c.sender_identity_id, i.c.received_at)
        .where(i.c.conversation_id == conversation_id)
        .order_by(i.c.received_at.desc())
        .limit(1)
    ).first()
    if last is None:
        raise NotFoundError("no message from them in this conversation")
    if seen is not None:
        answered = answered_since(conn, t, conversation_id, seen)
        if answered is not None:
            raise AnsweredMeanwhileError(answered)
    w = window(conn, runtime, conversation_id)
    if w is not None and not w.open:
        span = runtime.rules.of(w.channel).reply_window
        raise WindowClosedError(f"{w.channel}: more than {span} since their last message")
    turn = runtime.enqueue(
        conn,
        channel=last.channel,
        conversation_id=conversation_id,
        from_number=last.to,
        to=last.sender,
        recipient_identity_id=last.sender_identity_id,
        messages=list(messages) if messages else [Outbound.text_message(text)],
        author="staff",
        author_actor_id=by,
    )
    # What they wrote before this is answered, by a person: the agent won't answer it later.
    i2 = t.inbox
    conn.execute(
        update(i2)
        .where(i2.c.conversation_id == conversation_id, i2.c.processed_at.is_(None))
        .values(processed_at=func.now())
    )
    if take_over_for is not None:
        takeover(
            conn,
            t,
            conversation_id,
            taken_by or str(by),
            take_over_for,
            replace=True,
            extend_only=True,
            rules=runtime.rules,
        )
    # A person answered: the handoff is done, and the agent does not look again for it.
    h, cv = t.operator_holds, t.conversations
    conn.execute(
        update(h)
        .where(h.c.conversation_id == conversation_id, h.c.handoff.is_not(None))
        .values(handoff=None, handoff_note=None)
    )
    waits = select(cv.c.follow_up_why).where(cv.c.id == conversation_id)
    if (conn.scalar(waits) or "").startswith(WHY):
        drop_follow_up(conn, t, conversation_id)
    return turn

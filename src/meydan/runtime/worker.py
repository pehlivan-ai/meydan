"""Turns: "seen" shortly after a message arrives, then one turn per conversation at a time
(after the latest message's hold, resequenced, single writer), with "typing…", the app's handler,
and failures recorded (poison messages given up after a few attempts). A message that arrives
during a turn supersedes its reply, unless the turn acted (`RuntimeConfig.max_supersede`).
A follow-up that is due runs a turn with no new messages (meydan.runtime.follow_up). Each turn
that sends something records `turn.replied` (meydan.bus)."""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import aggregate_order_by

from meydan import conversations
from meydan.bus import emit
from meydan.channels.base import Address, Inbound, Outbound
from meydan.channels.local import render
from meydan.observe.context import TurnContext, turn_scope
from meydan.observe.record import write_turn
from meydan.runtime.failures import Failure, classify
from meydan.runtime.follow_up import drop as drop_follow_up
from meydan.runtime.follow_up import follow_up
from meydan.runtime.handoff import WHY, came_back, place, waited
from meydan.runtime.reach import wrote_at
from meydan.runtime.review import REVIEW, someone_is_here, waits
from meydan.runtime.tables import RuntimeTables
from meydan.runtime.types import Turn, _clock, _Part
from meydan.wake import AGAIN_S, seconds, sooner

log = logging.getLogger("meydan.runtime")
# A turn sent something (its replies are in the outbox): subject_id is the conversation, data
# {"turn_id", "replies", "follow_up"}. What should come next (meydan.timing) listens to it.
REPLIED = "turn.replied"
# A follow-up turn that sent nothing (meydan.agent.Quiet): {"turn_id", "why", "next"}.
QUIET = "turn.quiet"


def taken_over_now(t: RuntimeTables, conversation_id):
    """A SQL condition: this conversation is taken over by a person now (meydan.operator)."""
    h = t.operator_holds
    return exists().where(
        h.c.conversation_id == conversation_id, (h.c.until.is_(None)) | (h.c.until > func.now())
    )


def _taken_over(conn: Connection, t: RuntimeTables, conversation_id: uuid.UUID) -> bool:
    return bool(conn.scalar(select(taken_over_now(t, conversation_id))))


class Worker(_Part):
    def _ours(self) -> list:
        """Only this runtime's channel's messages (`Runtime.serves`); every one without a name."""
        return [self.t.inbox.c.channel == self.serves] if self.serves else []

    def _latest_reply_after(self):
        """When the conversation's latest unprocessed message lets its turn run (aggregate)."""
        i = self.t.inbox
        at = func.coalesce(
            i.c.reply_after, i.c.received_at + timedelta(seconds=self.cfg.debounce_s)
        )
        latest = func.array_agg(aggregate_order_by(at, i.c.received_at.desc(), i.c.id.desc()))
        return latest[1]

    def _due_conversations(self) -> list[uuid.UUID]:
        i = self.t.inbox
        now = _clock()
        q = (
            select(i.c.conversation_id)
            .where(
                i.c.processed_at.is_(None),
                # A turn put off waits; a new message from the person tries it again at once.
                or_(i.c.retry_at.is_(None), i.c.retry_at <= now),
                # A conversation a person has taken over waits: its messages stay unprocessed and
                # the agent answers what is still unanswered once it is handed back (or ends).
                ~taken_over_now(self.t, i.c.conversation_id),
                *self._ours(),
            )
            .group_by(i.c.conversation_id)
            .having(
                (
                    # The latest message's hold has passed (meydan.runtime.hold)...
                    (self._latest_reply_after() <= now)
                    # ...or the first one has waited long enough.
                    | (func.min(i.c.received_at) <= now - timedelta(seconds=self.cfg.max_wait_s))
                )
                # Every message's content is in the system (a photo kept), or waited for long
                # enough (meydan.runtime.ingest): a turn never answers a photo it can't see yet.
                & func.bool_and(
                    i.c.ingested_at.is_not(None)
                    | (i.c.received_at <= now - timedelta(seconds=self.cfg.ingest_wait_s))
                )
            )
            .order_by(func.min(i.c.received_at))
            .limit(self.cfg.batch)
        )
        with self.engine.connect() as conn:
            return list(conn.scalars(q))

    async def work_once(self) -> int:
        """Run at most one turn for each conversation that's due. Returns turns run."""
        keys = await asyncio.to_thread(self._due_conversations)
        done = 0
        for key in keys:
            done += await self._turn(key)
        for key in await asyncio.to_thread(self._due_follow_ups):
            done += await self._follow_up_turn(key)
        return done

    def next_due(self, since_s: float) -> float | None:
        """In how many seconds a turn may come due (`meydan.wake.work`): the next of all the times
        `_due_conversations` and `_due_follow_ups` compare with now. One that turns out not to
        open a turn costs a look, no more. One that is due and got no turn is held by someone
        else (`_lock`)."""
        i, h, cv = self.t.inbox.name, self.t.operator_holds.name, self.t.conversations.name
        sql = text(f"""
            SELECT extract(epoch FROM min(at) - clock_timestamp()) FROM (
                SELECT v.at FROM {i} i LEFT JOIN {h} h ON h.conversation_id = i.conversation_id,
                LATERAL (VALUES
                    (coalesce(i.reply_after, i.received_at + make_interval(secs => :debounce))),
                    (i.received_at + make_interval(secs => :max_wait)),
                    (CASE WHEN i.ingested_at IS NULL
                          THEN i.received_at + make_interval(secs => :ingest) END),
                    (i.retry_at),
                    (h.until)
                ) v(at)
                WHERE i.processed_at IS NULL
                  AND (CAST(:serves AS text) IS NULL OR i.channel = :serves)
                UNION ALL
                SELECT v.at FROM {cv} c LEFT JOIN {h} h ON h.conversation_id = c.id,
                LATERAL (VALUES (c.follow_up_at), (h.until)) v(at)
                WHERE c.follow_up_at IS NOT NULL
                  AND (CAST(:serves AS text) IS NULL OR c.channel = :serves)
            ) times
            WHERE at > clock_timestamp() - make_interval(secs => :since)
        """)  # noqa: S608 - table names come from our own metadata, values are bound
        with self.engine.connect() as conn:
            due = seconds(
                conn.scalar(sql, {
                    "debounce": self.cfg.debounce_s, "max_wait": self.cfg.max_wait_s,
                    "ingest": self.cfg.ingest_wait_s, "serves": self.serves, "since": since_s,
                })
            )  # fmt: skip
        # Asked after the times: what comes due between the two is in one of the answers.
        if self._due_conversations() or self._due_follow_ups():
            return sooner(due, AGAIN_S)
        return due

    def _due_follow_ups(self) -> list[uuid.UUID]:
        """Conversations whose follow-up is due and where nothing from the person waits."""
        cv, i = self.t.conversations, self.t.inbox
        waiting = exists().where(i.c.conversation_id == cv.c.id, i.c.processed_at.is_(None))
        q = (
            select(cv.c.id)
            .where(
                cv.c.follow_up_at <= _clock(),
                ~waiting,
                ~taken_over_now(self.t, cv.c.id),
                *([cv.c.channel == self.serves] if self.serves else []),
            )
            .order_by(cv.c.follow_up_at)
            .limit(self.cfg.batch)
        )
        with self.engine.connect() as conn:
            return list(conn.scalars(q))

    def _lock(self, conn: Connection, key: uuid.UUID) -> bool:
        lock = func.pg_try_advisory_xact_lock(func.hashtextextended(f"conversation:{key}", 0))
        return bool(conn.scalar(select(lock)))  # False: another worker is in a turn for it

    def _claim(self, conn: Connection, key: uuid.UUID) -> list[dict[str, Any]] | None:
        if not self._lock(conn, key):
            return None
        i = self.t.inbox
        rows = conn.execute(
            self._rows()
            .where(i.c.conversation_id == key, i.c.processed_at.is_(None))
            .order_by(i.c.sent_at, i.c.id)  # Resequencer: the sender's order, not arrival
        ).mappings()
        return [dict(r) for r in rows]

    def _rows(self):
        """Inbox rows with who sent them, on which endpoint, and the actor they are now."""
        i, ident, cv, cl = self.t.inbox, self.t.identities, self.t.conversations, self.t.claims
        ep = ident.alias("endpoint")
        return (
            select(
                i,
                ident.c.scheme.label("sender_scheme"),
                ident.c.scope.label("sender_scope"),
                ep.c.scheme.label("to_scheme"),
                ep.c.scope.label("to_scope"),
                cl.c.actor_id,
                # Seconds since "seen", on the database clock (None: not read yet).
                func.extract("epoch", _clock() - i.c.read_at).label("since_read"),
            )
            .join(ident, ident.c.id == i.c.sender_identity_id)
            .join(cv, cv.c.id == i.c.conversation_id)
            .join(ep, ep.c.id == cv.c.endpoint_identity_id)
            .outerjoin(
                cl,
                (cl.c.identity_id == i.c.sender_identity_id)
                & (cl.c.state == "active")
                & cl.c.valid_to.is_(None),
            )
        )

    def turn_of(self, key: uuid.UUID) -> tuple[Turn, uuid.UUID] | None:
        """See `Runtime.turn_of`. Reads only: no lock, nothing is taken."""
        i = self.t.inbox
        with self.engine.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    self._rows()
                    .where(i.c.conversation_id == key, i.c.processed_at.is_(None))
                    .order_by(i.c.sent_at, i.c.id)
                ).mappings()
            ]
            if rows:
                return _turn_from_rows(key, rows), rows[-1]["id"]
            newest = self._rows().where(i.c.conversation_id == key).order_by(i.c.sent_at.desc())
            last = conn.execute(newest.limit(1)).mappings().first()
        if last is None:
            return None
        return replace(_turn_from_rows(key, [dict(last)]), messages=()), last["id"]

    async def _turn(self, key: uuid.UUID) -> int:
        conn = await asyncio.to_thread(self.engine.connect)
        try:
            trans = conn.begin()
            rows = await asyncio.to_thread(self._claim, conn, key)
            if not rows:
                trans.rollback()
                return 0
            ids = [r["id"] for r in rows]
            if await asyncio.to_thread(_taken_over, conn, self.t, key):
                trans.rollback()  # taken over meanwhile: left for after the handback
                return 0
            turn = _turn_from_rows(key, rows)
            last = rows[-1]["message_id"]
            if rows[-1]["hold_reason"] not in (None, "new"):  # "new": nothing decided it
                turn = replace(turn, why=rows[-1]["hold_reason"])
            done, unsent, superseded = await asyncio.to_thread(self._not_said, conn, key)
            if done or unsent:
                turn = replace(turn, done=done, unsent=unsent)
            if left_out := await asyncio.to_thread(self._left_out, conn, key):
                turn = replace(turn, left_out=left_out)
            since = min(r["received_at"] for r in rows)
            if back := await asyncio.to_thread(came_back, conn, self.t, key, since):
                turn = replace(turn, handed_off=back)
            started_at = await asyncio.to_thread(conn.scalar, select(_clock()))
            ctx = TurnContext(uuid.uuid4(), key, turn.actor_id)
            ctx.came_back = back.name if back else None
            ctx.waited = await asyncio.to_thread(waited, conn, self.t, key, since)
            await asyncio.to_thread(conversations.thinking, self.engine, key, ctx.turn_id)
            refresh = None
            if self.presence.typing:
                await self._read_then_wait(conn, turn, rows)
                await self._typing(turn.to, last, key)
                await asyncio.to_thread(self._stamp, conn, ids, "typing_at")
                if self.presence.typing_refresh_s:
                    refresh = asyncio.create_task(self._keep_typing(turn.to, last, key))
            try:
                with turn_scope(ctx):
                    replies = await self.handler(turn)
            except Exception as e:
                trans.rollback()
                log.exception("turn failed for %s", key)
                await asyncio.to_thread(self._record_failure, turn, ids, e, ctx, started_at)
                return 0
            finally:
                if refresh is not None:
                    refresh.cancel()

            held = someone_is_here(self.rt, key)  # they see it first (meydan.runtime.review)

            def commit() -> bool:
                # Taken over while the agent was thinking: its reply does not go out, and the
                # messages wait for after the handback (checked in the reply's own transaction).
                if _taken_over(conn, self.t, key):
                    trans.rollback()
                    return False
                # Handed to a person, silently: their messages wait for that person (or for the
                # time to end). The reply is kept for the agent's next turn.
                if ctx.handoff is not None and ctx.handoff[0].silent:
                    if not place(conn, self.t, key, *ctx.handoff):
                        trans.rollback()  # a person is taking it right now
                        return False
                    conversations.statuses(conn, self.t, superseded)
                    trans.commit()
                    self._record_superseded(turn, ids, ctx, started_at, replies, "handed off")
                    return False
                # The person wrote again while the agent was thinking: the next turn answers all.
                # Not after a handoff: the reply tells them, and the team has the rest.
                if ctx.handoff is None and self._superseded(conn, key, ids, rows, ctx):
                    trans.rollback()
                    self._record_superseded(turn, ids, ctx, started_at, replies)
                    return False
                conversations.statuses(conn, self.t, superseded)  # now, at the commit stage
                self.enqueue(
                    conn,
                    channel=turn.channel,
                    conversation_id=key,
                    from_number=turn.to,
                    to=turn.sender.value,
                    recipient_identity_id=turn.sender_identity_id,
                    messages=replies,
                    turn_id=ctx.turn_id,
                    author="agent",  # the turn's own reply
                    wait=REVIEW if held else None,
                )
                self._mark_processed(conn, ids)
                if ctx.handoff is not None and not place(conn, self.t, key, *ctx.handoff):
                    trans.rollback()  # a person is taking it right now
                    return False
                write_turn(
                    conn,
                    self.t,
                    ctx,
                    channel=turn.channel,
                    started_at=started_at,
                    status="replied",
                    messages_in=len(ids),
                    messages_out=len(replies),
                )
                self._replied(conn, turn, ctx, len(replies), follow_up=False)
                trans.commit()
                return True

            return 1 if await asyncio.to_thread(commit) else 0
        finally:
            await asyncio.to_thread(conn.close)

    def _not_said(self, conn: Connection, key: uuid.UUID) -> tuple[list[str], list[str], list]:
        """What this turn takes over: the agent's replies still waiting to be sent (the person
        wrote again first: they become `superseded`), and since the last reply that went out,
        what turns did and what they were going to say. In the turn's transaction: a turn that
        fails leaves them as they were. The rows it superseded are returned to be published at
        the turn's commit, not now: the model thinks in between, and nothing may hold the
        conversation's row meanwhile."""
        o, tu = self.t.outbox, self.t.turns
        superseded = conn.execute(
            update(o)
            .where(
                o.c.conversation_id == key,
                or_(o.c.status == "pending", waits(self.t)),
                o.c.author == "agent",
            )
            .values(
                status="superseded",
                last_error="the person wrote again before it was sent",
            )
            .returning(o.c.id, o.c.conversation_id, o.c.status)
        ).all()
        went = conn.execute(
            select(o.c.id, o.c.created_at)
            .where(
                o.c.conversation_id == key,
                o.c.author == "agent",
                o.c.status.in_(("sent", "delivered", "read")),
            )
            .order_by(o.c.id.desc())
            .limit(1)
        ).first()
        unsent = conn.scalars(
            select(o.c.message)
            .where(
                o.c.conversation_id == key,
                o.c.status == "superseded",
                *([o.c.id > went.id] if went else []),
            )
            .order_by(o.c.id)
        ).all()
        actions = conn.scalars(
            select(tu.c.actions)
            .where(
                tu.c.conversation_id == key,
                tu.c.actions.is_not(None),
                *([tu.c.started_at > went.created_at] if went else []),
            )
            .order_by(tu.c.started_at)
        ).all()
        done = list(dict.fromkeys(a for each in actions if each for a in each))
        return done, [render(Outbound.from_payload(m)) for m in unsent], superseded

    def _left_out(self, conn: Connection, key: uuid.UUID) -> list[str]:
        """What the agent's last reply in this conversation could not send (`left_out`)."""
        e = self.t.events
        data = conn.scalar(
            select(e.c.data).where(e.c.kind == REPLIED, e.c.subject_id == key)
            .order_by(e.c.at.desc()).limit(1)
        )  # fmt: skip
        return list((data or {}).get("left_out") or [])

    def _replied(self, conn: Connection, turn: Turn, ctx, n: int, *, follow_up: bool) -> None:
        if n:
            emit(
                conn, self.t, REPLIED, key=str(ctx.turn_id), subject_id=turn.conversation_id,
                channel=turn.channel,
                data={"turn_id": str(ctx.turn_id), "replies": n, "follow_up": follow_up,
                      **({"filled": list(ctx.filled)} if ctx.filled else {}),
                      **({"left_out": list(ctx.left_out)} if ctx.left_out else {})},
            )  # fmt: skip

    async def _follow_up_turn(self, key: uuid.UUID) -> int:
        """The agent looks at the conversation again: a turn with no new messages, `Turn.why`
        saying why. A message from the person that arrives meanwhile takes over (its turn
        answers), unless this turn acted."""
        conn = await asyncio.to_thread(self.engine.connect)
        try:
            trans = conn.begin()
            found = await asyncio.to_thread(self._claim_follow_up, conn, key)
            if found is None:
                trans.rollback()
                return 0
            why, last = found
            if last is None:  # nobody to write to: nothing ever came in
                await asyncio.to_thread(drop_follow_up, conn, self.t, key)
                trans.commit()
                return 0
            turn = replace(_turn_from_rows(key, [last]), messages=(), why=why)
            back = None
            if why and why.startswith(WHY):  # the time of a handoff is up
                back = await asyncio.to_thread(came_back, conn, self.t, key, None)
                turn = replace(turn, handed_off=back)
            started_at = await asyncio.to_thread(conn.scalar, select(_clock()))
            ctx = TurnContext(uuid.uuid4(), key, turn.actor_id)
            ctx.came_back = back.name if back else None
            await asyncio.to_thread(conversations.thinking, self.engine, key, ctx.turn_id)
            if self.presence.typing:
                await self._typing(turn.to, last["message_id"], key)
            try:
                with turn_scope(ctx):
                    replies = await self.handler(turn)
            except Exception as e:
                trans.rollback()
                log.exception("follow-up turn failed for %s", key)
                await asyncio.to_thread(self._follow_up_failed, turn, ctx, started_at, e)
                return 0

            held = someone_is_here(self.rt, key)

            def commit() -> bool:
                if _taken_over(conn, self.t, key):
                    trans.rollback()
                    return False
                i = self.t.inbox
                wrote = exists().where(i.c.conversation_id == key, i.c.processed_at.is_(None))
                if conn.scalar(select(wrote)):
                    trans.rollback()  # they wrote meanwhile: their message decides what's next
                    self._record_superseded(turn, [], ctx, started_at, replies)
                    return False
                silent = ctx.handoff is not None and ctx.handoff[0].silent
                if replies and not silent:
                    self.enqueue(
                        conn, channel=turn.channel, conversation_id=key, from_number=turn.to,
                        to=turn.sender.value, recipient_identity_id=turn.sender_identity_id,
                        messages=replies, turn_id=ctx.turn_id, author="agent",
                        wait=REVIEW if held else None,
                    )  # fmt: skip
                if ctx.look_again is not None:  # it stayed quiet and said when to look again
                    follow_up(conn, self.t, key, *ctx.look_again)
                else:
                    drop_follow_up(conn, self.t, key)
                if ctx.handoff is not None and not place(conn, self.t, key, *ctx.handoff):
                    trans.rollback()  # a person is taking it right now
                    return False
                if not replies and ctx.quiet is not None:  # what a console shows: why nothing
                    nxt = ctx.look_again[0].isoformat() if ctx.look_again else None
                    emit(
                        conn, self.t, QUIET, key=str(ctx.turn_id), subject_id=key,
                        channel=turn.channel,
                        data={"turn_id": str(ctx.turn_id), "why": ctx.quiet, "next": nxt},
                    )  # fmt: skip
                write_turn(
                    conn, self.t, ctx, channel=turn.channel, started_at=started_at,
                    status="replied", messages_in=0, messages_out=0 if silent else len(replies),
                )  # fmt: skip
                self._replied(conn, turn, ctx, 0 if silent else len(replies), follow_up=True)
                trans.commit()
                return True

            return 1 if await asyncio.to_thread(commit) else 0
        finally:
            await asyncio.to_thread(conn.close)

    def _claim_follow_up(
        self, conn: Connection, key: uuid.UUID
    ) -> tuple[str | None, dict[str, Any] | None] | None:
        """(why, the conversation's latest message) when its follow-up is still due, else None."""
        if not self._lock(conn, key):
            return None
        cv, i = self.t.conversations, self.t.inbox
        # No row lock: the advisory lock keeps turns apart, and a message arriving now must
        # not wait for this turn to drop the follow-up (its turn decides; see commit).
        due = conn.execute(
            select(cv.c.follow_up_why).where(cv.c.id == key, cv.c.follow_up_at <= _clock())
        ).first()
        waiting = exists().where(i.c.conversation_id == key, i.c.processed_at.is_(None))
        if due is None or conn.scalar(select(waiting)):
            return None
        last = (
            conn.execute(
                self._rows().where(i.c.conversation_id == key).order_by(i.c.sent_at.desc()).limit(1)
            )
            .mappings()
            .first()
        )
        return due.follow_up_why, dict(last) if last else None

    def _follow_up_failed(
        self, turn: Turn, ctx: TurnContext, started_at: datetime, exc: BaseException
    ) -> None:
        """Recorded and dropped: a follow-up is not retried (a person's message is, not ours)."""
        with self.engine.begin() as conn:
            drop_follow_up(conn, self.t, turn.conversation_id)
            write_turn(
                conn, self.t, ctx, channel=turn.channel, started_at=started_at, status="failed",
                messages_in=0, messages_out=0, error=f"follow-up: {exc!r}"[:500],
            )  # fmt: skip

    def _superseded(
        self, conn: Connection, key: uuid.UUID, ids: list, rows: list[dict[str, Any]], ctx
    ) -> bool:
        """A newer message waits and this burst was superseded fewer than `max_supersede` times.
        A turn that acted is superseded too: its reply is kept as not sent, and the next turn is
        told what was done (`Turn.done`, `Turn.unsent`)."""
        if self.cfg.max_supersede <= 0:
            return False
        i, tu = self.t.inbox, self.t.turns
        newer = exists().where(
            i.c.conversation_id == key, i.c.processed_at.is_(None), i.c.id.not_in(ids)
        )
        if not conn.scalar(select(newer)):
            return False
        first = min(r["received_at"] for r in rows)
        times = conn.scalar(
            select(func.count()).where(
                tu.c.conversation_id == key,
                tu.c.status == "superseded",
                tu.c.started_at >= first,
            )
        )
        return times < self.cfg.max_supersede

    def _record_superseded(
        self,
        turn: Turn,
        ids: list,
        ctx: TurnContext,
        started_at: datetime,
        replies: Sequence[Outbound],
        why: str = "superseded",
    ) -> None:
        """Its model calls still cost money: recorded, with what it did, and its reply kept as
        not sent (outbox `superseded`) for the next turn to be told."""
        dropped = len(replies)
        with self.engine.begin() as conn:
            if replies:
                self.enqueue(
                    conn, channel=turn.channel, conversation_id=turn.conversation_id,
                    from_number=turn.to, to=turn.sender.value,
                    recipient_identity_id=turn.sender_identity_id, messages=replies,
                    turn_id=ctx.turn_id, author="agent",
                )  # fmt: skip
                o = self.t.outbox
                moved = conn.execute(
                    update(o)
                    .where(o.c.turn_id == ctx.turn_id)
                    .values(status="superseded")
                    .returning(o.c.id, o.c.conversation_id, o.c.status)
                ).all()
                conversations.statuses(conn, self.t, moved)
            write_turn(
                conn,
                self.t,
                ctx,
                channel=turn.channel,
                started_at=started_at,
                status="superseded",
                messages_in=len(ids),
                messages_out=0,
                error=f"{why}: {dropped} messages not sent",
            )

    async def _read_then_wait(
        self, conn: Connection, turn: Turn, rows: list[dict[str, Any]]
    ) -> None:
        """Make sure the person has seen "seen" before "typing…", with the configured gap."""
        since = rows[-1]["since_read"]
        if since is None:  # the reader hasn't marked it yet (or read receipts are off)
            mark_read = getattr(self.channel, "mark_read", None)
            if mark_read is not None and self.presence.read_after_s is not None:
                try:
                    await mark_read(turn.to, rows[-1]["message_id"])
                except Exception:
                    log.warning("read receipt failed for %s", turn.conversation_id, exc_info=True)
                await asyncio.to_thread(self._stamp, conn, [r["id"] for r in rows], "read_at")
                since = 0.0
            else:
                return  # typing alone also marks read on WhatsApp; nothing to wait for
        wait = self.presence.typing_after_read_s - float(since)
        if wait > 0:
            await asyncio.sleep(wait)

    async def _typing(self, to: str, message_id: str, key: uuid.UUID) -> None:
        try:  # cosmetic: never let it break a turn
            await self.channel.typing(to, message_id)
        except Exception:
            log.warning("typing indicator failed for %s", key, exc_info=True)

    async def _keep_typing(self, to: str, message_id: str, key: uuid.UUID) -> None:
        """Re-send "typing…" while a slow turn is still running (channels drop it after a while)."""
        every = self.presence.typing_refresh_s or 0
        while every > 0:
            await asyncio.sleep(every)
            await self._typing(to, message_id, key)

    def _stamp(self, conn: Connection, ids: list, column: str) -> None:
        i = self.t.inbox
        conn.execute(
            update(i).where(i.c.id.in_(ids), i.c[column].is_(None)).values({column: _clock()})
        )

    def _mark_processed(self, conn: Connection, ids: list, error: str | None = None) -> None:
        i = self.t.inbox
        conn.execute(update(i).where(i.c.id.in_(ids)).values(processed_at=_clock(), error=error))

    def _record_failure(
        self,
        turn: Turn,
        ids: list,
        exc: BaseException,
        ctx: TurnContext,
        started_at: datetime,
    ) -> None:
        """Count the attempt, then try again later, a little later, or give up, by what failed
        (`meydan.runtime.failures`). Only `retry` failures count toward `max_turn_attempts`: an
        hour of a provider being down is not a poison message."""
        i = self.t.inbox
        kind, group, retry_after = classify(exc)
        with self.engine.begin() as conn:
            attempts, first, now = conn.execute(
                select(func.max(i.c.attempts) + 1, func.min(wrote_at(i)), _clock()).where(
                    i.c.id.in_(ids)
                )
            ).one()
            window = self.rules.of(turn.channel).reply_window
            horizon = first + (window or timedelta(seconds=self.cfg.give_up_after_s))
            waits = self.cfg.retry_waits_s
            if group == "transient":
                wait = max(waits[min(attempts, len(waits)) - 1], retry_after or 0)
                retry_at = now + timedelta(seconds=wait)
                gave_up = retry_at >= horizon
            elif group == "retry":
                retry_at = now + timedelta(seconds=min(self.cfg.retry_wait_s * attempts, 60))
                gave_up = attempts >= self.cfg.max_turn_attempts
            else:  # human, permanent
                retry_at, gave_up = None, True
            failure = Failure(kind, group, exc, attempts, gave_up, retry_after)
            error = f"{kind}: {exc!r}"[:500]
            conn.execute(
                update(i)
                .where(i.c.id.in_(ids))
                .values(attempts=attempts, error=error, retry_at=None if gave_up else retry_at)
            )
            replies: Sequence[Outbound] = []
            if gave_up:
                self._mark_processed(conn, ids, error=f"gave up, {error}"[:500])
                if self.on_failure:
                    replies = self.on_failure(turn, failure)
            elif attempts == 1 and self.on_delay:  # put off: said once, not at every try
                replies = self.on_delay(turn, failure)
            if replies:
                self.enqueue(
                    conn,
                    channel=turn.channel,
                    conversation_id=turn.conversation_id,
                    from_number=turn.to,
                    to=turn.sender.value,
                    recipient_identity_id=turn.sender_identity_id,
                    messages=replies,
                    turn_id=ctx.turn_id,
                )
            # A failed turn is recorded too: the model calls it made still cost money.
            write_turn(
                conn,
                self.t,
                ctx,
                channel=turn.channel,
                started_at=started_at,
                status="gave_up" if gave_up else "failed",  # put off or not: `error` says why
                messages_in=len(ids),
                messages_out=len(replies),
                error=error,
            )


def _inbound(r: dict[str, Any]) -> Inbound:
    return Inbound(
        channel=r["channel"],
        message_id=r["message_id"],
        to=Address(r["to_scheme"], r["to"], r["to_scope"]),
        sender=Address(r["sender_scheme"], r["sender"], r["sender_scope"]),
        sent_at=r["sent_at"],
        kind=r["kind"],
        text=r["text"],
        payload=r["payload"] or {},
        sender_name=r["sender_name"],
        reply_to=r["reply_to"],
        media=r.get("media"),
    )


def _turn_from_rows(key: uuid.UUID, rows: list[dict[str, Any]]) -> Turn:
    msgs = [_inbound(r) for r in rows]
    last = rows[-1]  # answer the address that wrote last (it may have changed mid-burst)
    name = next((r["sender_name"] for r in reversed(rows) if r["sender_name"]), None)
    return Turn(
        conversation_id=key,
        channel=last["channel"],
        to=last["to"],
        sender=msgs[-1].sender,
        sender_identity_id=last["sender_identity_id"],
        actor_id=last["actor_id"],
        sender_name=name,
        messages=msgs,
    )

"""Sending: queue a turn's messages (paced like typing), then deliver them in order per
conversation, holding templates that aren't sendable, retrying with backoff, dead-lettering."""

import asyncio
import logging
import random
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, func, insert, literal, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from meydan import conversations, problems
from meydan.channels.base import Choice, Outbound, SendError
from meydan.runtime import templates
from meydan.runtime.types import _clock, _Part
from meydan.wake import AGAIN_S, seconds, sooner

log = logging.getLogger("meydan.runtime")


def backoff(attempt: int, min_wait_s: float = 0) -> float:
    # Full jitter on 2^n, capped at a minute; channel floors (e.g. WhatsApp pair rate
    # limit) grow as min_wait * 4^(n-1), as Meta recommends.
    jittered = random.uniform(0, min(60.0, 2.0**attempt))
    floor = min_wait_s * 4 ** (attempt - 1) if min_wait_s else 0
    return max(jittered, floor, 0.5)


AUTHORS = ("agent", "staff", "system")
WAITS = (None, "window", "review")  # what a held message may wait for besides its template
# How long a channel's id for an uploaded file is used (WhatsApp keeps uploads 30 days).
UPLOAD_TTL = timedelta(days=29)


def queue_fallback(conn: Connection, t: Any, row: dict[str, Any]) -> bool:
    """Queue a message's fallback in its place, as the next thing in its conversation, and forget
    it on the row so it is queued once. False: the message has none."""
    message = row["message"] or {}
    fallback = message.get("fallback")
    if not fallback:
        return False
    o = t.outbox
    queued = conn.execute(
        insert(o).values(
            channel=row["channel"], conversation_id=row["conversation_id"],
            recipient_identity_id=row["recipient_identity_id"], from_number=row["from_number"],
            to=row["to"], turn_id=row["turn_id"], seq=row["seq"], message=fallback,
            ref=fallback.get("ref"), author=row["author"], author_actor_id=row["author_actor_id"],
            created_at=_clock(), next_attempt_at=_clock(),
        ).returning(o.c.id, o.c.conversation_id, o.c.status, o.c.author, o.c.turn_id,
                    o.c.created_at)
    ).one()  # fmt: skip
    conversations.out_line(conn, t, queued)
    forget_fallback(conn, t, o.c.id == row["id"])
    return True


def forget_fallback(conn: Connection, t: Any, where: Any) -> None:
    """Drop the fallback kept on rows: it is a copy of what the message says (a timetable's names,
    say), kept only while the message might still fail."""
    o = t.outbox
    conn.execute(
        update(o)
        .where(where, o.c.message.has_key("fallback"))
        .values(message=o.c.message.op("-")(literal("fallback")))
    )


def release_window(
    conn: Connection, t: Any, conversation_id: uuid.UUID, actor_id: uuid.UUID | None
) -> int:
    """Someone wrote: what waits for their reply window goes back in line, due now (oldest
    first, as queued). Theirs = held for the window in this conversation, or to an address they
    own. Past its `not_after` it is cancelled instead. Run as each new message is stored."""
    o, c = t.outbox, t.claims
    theirs = o.c.conversation_id == conversation_id
    if actor_id is not None:
        owned = select(c.c.identity_id).where(
            c.c.actor_id == actor_id, c.c.state == "active", c.c.valid_to.is_(None)
        )
        theirs = theirs | o.c.recipient_identity_id.in_(owned)
    waiting = (o.c.status == "held") & (o.c.wait == "window") & theirs
    late = (o.c.not_after.is_not(None)) & (o.c.not_after <= func.now())
    moved = conn.execute(
        update(o).where(waiting, ~late)
        .values(status="pending", wait=None, last_error=None,
                next_attempt_at=func.clock_timestamp(), updated_at=func.now())
        .returning(o.c.id, o.c.conversation_id, o.c.status)
    ).all()  # fmt: skip
    gone = conn.execute(
        update(o).where(waiting, late)
        .values(status="cancelled", last_error="not_after passed", updated_at=func.now())
        .returning(o.c.id, o.c.conversation_id, o.c.status)
    ).all()  # fmt: skip
    conversations.statuses(conn, t, [*moved, *gone])
    return len(moved)


def expire(conn: Connection, t: Any, serves: str | None = None) -> int:
    """Messages past their `not_after` that haven't gone (pending or held) are cancelled."""
    o = t.outbox
    where = (o.c.not_after.is_not(None)) & (o.c.not_after <= func.now()) \
        & o.c.status.in_(("pending", "held"))  # fmt: skip
    if serves:
        where = where & (o.c.channel == serves)
    gone = conn.execute(
        update(o).where(where)
        .values(status="cancelled", last_error="not_after passed", updated_at=func.now())
        .returning(o.c.id, o.c.conversation_id, o.c.status)
    ).all()  # fmt: skip
    conversations.statuses(conn, t, gone)
    return len(gone)


class Outbox(_Part):
    def enqueue(
        self,
        conn: Connection,
        *,
        channel: str,
        conversation_id: uuid.UUID,
        from_number: str,
        to: str,
        messages: Sequence[Outbound],
        recipient_identity_id: uuid.UUID | None = None,
        start_at: datetime | None = None,
        turn_id: uuid.UUID | None = None,
        author: str = "system",
        author_actor_id: uuid.UUID | None = None,
        wait: str | None = None,
        not_after: datetime | None = None,
    ) -> uuid.UUID | None:
        """Queue one outbound turn (one or more messages), paced like someone typing them.

        `author`: who wrote them, kept on each row (agent | staff | system); staff names the
        person (`author_actor_id`). Returns the turn id. Without `start_at` the turn starts now on
        the database clock.

        `wait="window"`: free-form words for someone whose reply window is closed. They are held,
        out of the line, and go when the person next writes (`release_window`, run as each new
        message is stored), e.g. after a template that asks them to answer. Inside the window they
        go at once. `not_after`: past it they are not sent at all (cancelled), whatever they wait
        for (the window, a template in review).

        `wait="review"`: held for someone on the team who is in the conversation
        (meydan.runtime.review)."""
        if not messages:
            return None
        if wait not in WAITS:
            raise ValueError(f"wait must be one of {WAITS}")
        waiting = wait == "window" and not self._window(conn, {
            "channel": channel, "conversation_id": conversation_id,
            "recipient_identity_id": recipient_identity_id,
        })  # fmt: skip
        why = {"window": "waiting for the reply window", "review": "waiting for the team"}.get(wait)
        waiting = waiting or wait == "review"
        if author not in AUTHORS:
            raise ValueError(f"author must be one of {AUTHORS}")
        if (author == "staff") != (author_actor_id is not None):
            raise ValueError("a staff message names its author, and only a staff message does")
        turn_id = turn_id or uuid.uuid4()
        offset = timedelta()
        rows = []
        for seq, m in enumerate(messages):
            if seq:
                gap = len(m.text or "") / self.cfg.chars_per_second
                offset += timedelta(seconds=min(gap, self.cfg.max_bubble_gap_s))
            rows.append(
                {
                    "channel": channel,
                    "conversation_id": conversation_id,
                    "recipient_identity_id": recipient_identity_id,
                    "from_number": from_number,
                    "to": to,
                    "turn_id": turn_id,
                    "seq": seq,
                    "message": m.to_payload(),
                    "ref": m.ref,
                    "author": author,
                    "author_actor_id": author_actor_id,
                    "created_at": _clock(),
                    "next_attempt_at": (start_at + offset) if start_at else _clock() + offset,
                    "not_after": not_after,
                    **({"status": "held", "wait": wait,
                        "last_error": why} if waiting else {}),
                }
            )  # fmt: skip
        o = self.t.outbox
        for row in rows:  # one statement per row: `next_attempt_at` may be a SQL expression
            queued = conn.execute(
                insert(o).values(row)
                .returning(o.c.id, o.c.conversation_id, o.c.status, o.c.author, o.c.turn_id,
                    o.c.created_at)
            ).one()  # fmt: skip
            conversations.out_line(conn, self.t, queued)
        return turn_id

    def _lock_next(self, conn: Connection) -> dict[str, Any] | None:
        # The head of each conversation's queue only, so bubbles go out in order; SKIP LOCKED
        # lets several senders work on different conversations at once. The agent's reply waits
        # while a newer message from the person is unanswered: the next turn answers both, and
        # takes over what was not sent (worker); answered without a turn, it goes out.
        row = self._next(conn, "FOR UPDATE OF o SKIP LOCKED")
        return dict(row) if row else None

    def _next(self, conn: Connection, lock: str = ""):
        return (
            conn.execute(
                text(
                    f"""
                SELECT o.* FROM {self.t.outbox.name} o
                JOIN (SELECT DISTINCT ON (conversation_id) id FROM {self.t.outbox.name}
                      WHERE status = 'pending'
                        AND (CAST(:serves AS text) IS NULL OR channel = :serves)
                      ORDER BY conversation_id, id) head
                  ON head.id = o.id
                WHERE o.next_attempt_at <= now()
                  AND NOT (o.author = 'agent' AND EXISTS (
                      SELECT 1 FROM {self.t.inbox.name} i
                      WHERE i.conversation_id = o.conversation_id AND i.processed_at IS NULL
                        AND i.received_at > o.created_at))
                ORDER BY o.next_attempt_at
                LIMIT 1
                {lock}
                """
                ),
                {"serves": self.serves},  # only this runtime's channel's replies
            )
            .mappings()
            .first()
        )

    def _settle(self, conn: Connection, row: dict[str, Any], values: dict[str, Any]) -> None:
        """A message that died goes out as its fallback, if it has one. One that left on a channel
        that reports no deliveries (Telegram) can't be known to fail later: its fallback is
        forgotten now; elsewhere a delivery receipt forgets it (inbound)."""
        status = values.get("status")
        if status == "dead":
            problems.not_delivered(conn, self.t, row, values.get("last_error"))
            if queue_fallback(conn, self.t, row) and "message" in values:
                values["message"] = {k: v for k, v in values["message"].items() if k != "fallback"}
        elif status == "sent" and "delivered" not in self.rt.rules.of(row["channel"]).receipts:
            forget_fallback(conn, self.t, self.t.outbox.c.id == row["id"])
            if "message" in values:
                values["message"] = {k: v for k, v in values["message"].items() if k != "fallback"}

    def _save_attempt(self, conn: Connection, row: dict[str, Any], values: dict[str, Any]) -> None:
        o = self.t.outbox
        conn.execute(update(o).where(o.c.id == row["id"]).values(**values))
        status = values.get("status")
        if status not in (None, row["status"]):  # sent, dead, held: a new tick
            tick = {"message": f"out:{row['id']}", "status": status}
            conversations.changed(conn, self.t, row["conversation_id"], conversations.STATUS, tick)
        conn.commit()

    async def send_once(self) -> int:
        """Send due messages (head of each conversation). Returns how many were attempted."""
        attempted = 0
        await asyncio.to_thread(self._expire)
        while attempted < self.cfg.batch:
            conn = await asyncio.to_thread(self.engine.connect)
            try:
                conn.begin()
                row = await asyncio.to_thread(self._lock_next, conn)
                if row is None:
                    conn.rollback()
                    return attempted
                attempted += 1
                row = await asyncio.to_thread(self._as_reachable, conn, row)
                values = await asyncio.to_thread(self._template_check, conn, row)
                if values is None:
                    values = await self._attempt(row)
                    if row.get("_instead"):  # what went is the free-form one, its template behind
                        values.setdefault("message", row["message"])
                await asyncio.to_thread(self._settle, conn, row, values)
                await asyncio.to_thread(self._save_attempt, conn, row, values)
            finally:
                await asyncio.to_thread(conn.close)
        return attempted

    def next_due(self, since_s: float) -> float | None:
        """In how many seconds the next message that waits may go, or is past its `not_after`
        (`meydan.wake.work`). One that could go now and did not is held by someone else."""
        o = self.t.outbox
        now = func.clock_timestamp()
        after = now - timedelta(seconds=since_s)
        ours = [o.c.channel == self.serves] if self.serves else []
        goes = select(func.min(o.c.next_attempt_at)).where(
            o.c.status == "pending", o.c.next_attempt_at > after, *ours
        )
        ends = select(func.min(o.c.not_after)).where(
            o.c.status.in_(("pending", "held")), o.c.not_after > after, *ours
        )
        first = func.least(goes.scalar_subquery(), ends.scalar_subquery())
        with self.engine.connect() as conn:
            due = seconds(conn.scalar(select(func.extract("epoch", first - now))))
            conn.rollback()  # `_next` compares with now(), the start of its transaction
            # Asked after the times: what comes due between the two is in one of the answers.
            return sooner(due, AGAIN_S) if self._next(conn) else due

    def _expire(self) -> None:
        with self.engine.begin() as conn:
            n = expire(conn, self.t, self.serves)
        if n:
            log.info("outbox: %d message(s) past not_after cancelled", n)

    def _as_reachable(self, conn: Connection, row: dict[str, Any]) -> dict[str, Any]:
        """What this person can be sent now, the way that reaches them soonest and costs least. A
        template goes as the same words and buttons, free-form, when the person's reply window is
        open and either its template is still in review or free-form costs less
        (`template_in_window`), or when it is in review and we can't know whether the window is
        open (an address nobody owns yet: they may have written to us under another
        one). The template stays behind as its fallback: if the channel says the window is
        closed, it goes in its place (held until approved). Known to be outside the window, a
        sendable template whose window we can't know, or one that can't be said free-form (a
        link button, a header image, a one-time code): the template, as before. The row's
        message is replaced in memory; `_instead` marks it."""
        m = row["message"]
        if m.get("kind") != "template" or m.get("window_tried") or m.get("otp") is not None:
            return row
        if m.get("url_suffix") or m.get("media"):
            return row
        message = Outbound.from_payload(m)
        verdict, _ = templates.verdict(conn, self.t, row["channel"], message)
        if verdict == "fail" or not message.text:
            return row
        window = self._window(conn, row)
        no_templates = self.rt.rules.of(row["channel"]).reply_window is None
        if not no_templates:
            if window is False or (window is None and verdict == "send"):
                return row
            if verdict == "send" and not self._free_form_pays(conn, row, message):
                return row  # sendable, and as cheap as free-form (or the app wants the template)
        # the titles the message carries (a touchpoint's), else the channel's for the template
        titles = list(message.titles) or templates.buttons(conn, self.t, row["channel"], message)
        if message.buttons and len(titles) != len(message.buttons):
            return row  # buttons we can't name: the template only
        if message.buttons:
            choices = [Choice(p, title) for p, title in zip(message.buttons, titles, strict=True)]
            instead = Outbound.choices_message(message.text, choices, ref=message.ref)
        else:
            instead = Outbound.text_message(message.text, ref=message.ref)
        payload = instead.to_payload()
        if message.touchpoint:
            payload["touchpoint"] = message.touchpoint
        payload["fallback"] = None if no_templates else {**m, "window_tried": True}
        log.info("outbox %s: template %s sent free-form (window %s)", row["id"],
                 message.template, "open" if window else "unknown")  # fmt: skip
        return {**row, "message": payload, "_instead": True}

    def _free_form_pays(self, conn: Connection, row: dict[str, Any], message: Outbound) -> bool:
        """Whether a sendable template should go free-form inside the window (`template_in_window`).
        WhatsApp (per-message pricing, from October 1, 2026): a free-form (service) message costs
        what a utility template costs in that market, without volume tiers; marketing templates
        cost more. So "cheapest" turns only marketing ones."""
        policy = self.cfg.template_in_window
        if policy == "free_form":
            return True
        if policy == "template":
            return False
        return templates.category(conn, self.t, row["channel"], message) == "MARKETING"

    def _window(self, conn: Connection, row: dict[str, Any]) -> bool | None:
        """Whether the person this goes to is inside the channel's reply window: True (they wrote
        within it), False (known, and they didn't), None (we can't know: an address nobody owns
        yet). A channel without a window: True."""
        from meydan.runtime.identity import owner  # here: identity imports the outbox's tables
        from meydan.runtime.reach import reach

        if self.rt.rules.of(row["channel"]).reply_window is None:
            return True
        p = self.t.participants
        identity = row.get("recipient_identity_id") or conn.scalar(
            select(p.c.identity_id)
            .where(p.c.conversation_id == row["conversation_id"], p.c.role == "peer")
            .limit(1)
        )
        actor = owner(conn, self.t, identity) if identity else None
        if actor is None:
            return None
        where = reach(conn, self.t, self.rt.rules, actor, channel=row["channel"])
        return bool(where and where.window_open)

    def _template_check(self, conn: Connection, row: dict[str, Any]) -> dict[str, Any] | None:
        """None: go ahead. Otherwise the row's new state: held out of the line until its
        template is sendable again, or dead if the template won't come back."""
        message = Outbound.from_payload(row["message"])
        if message.kind != "template":
            return None
        verdict, why = templates.verdict(conn, self.t, row["channel"], message)
        if verdict == "send":
            return None
        if verdict == "fail":
            log.warning("dead letter %s: %s", row["id"], why)
        status = "held" if verdict == "hold" else "dead"
        return {"status": status, "last_error": why, "updated_at": _clock()}

    async def _attempt(self, row: dict[str, Any]) -> dict[str, Any]:
        attempts = row["attempts"] + 1
        base = {"attempts": attempts, "updated_at": _clock()}
        try:
            message = Outbound.from_payload(row["message"])
            if message.media:  # an image, or a template's image header
                message = await self._with_media(row, message)
            wamid = await self.channel.send(row["from_number"], row["to"], message)
        except SendError as e:
            if not e.retryable or attempts >= self.cfg.max_send_attempts:
                log.warning("dead letter %s: %s", row["id"], e.reason)
                dead = base | {"status": "dead", "last_error": e.reason}
                if row["message"].get("otp"):
                    dead["message"] = {**row["message"], "otp": "******"}
                return dead
            wait = self.rt._backoff(attempts, e.min_wait_s)
            return base | {
                "last_error": e.reason,
                "next_attempt_at": _clock() + timedelta(seconds=wait),
            }
        sent = base | {
            "status": "sent",
            "channel_message_id": wamid,
            "sent_at": _clock(),
            "last_error": None,
        }
        if row["message"].get("otp"):  # a one-time code isn't kept once it has left
            sent["message"] = {**row["message"], "otp": "******"}
        return sent

    async def _with_media(self, row: dict[str, Any], message: Outbound) -> Outbound:
        """The image or video as the channel takes it: an id for a file it already has (uploaded
        once per sending number, reused while Meta keeps it), or else the file itself."""
        from meydan import media  # here: meydan.media imports the runtime's tables

        u, key, store = self.t.media_uploads, message.media, self.rt.media_store
        where = (u.c.media_key == key, u.c.channel == row["channel"],
                 u.c.from_number == row["from_number"])  # fmt: skip

        def cached() -> str | None:
            with self.engine.connect() as c:
                return c.scalar(
                    select(u.c.channel_media_id).where(
                        *where, u.c.uploaded_at > func.now() - UPLOAD_TTL
                    )
                )

        def read() -> tuple[bytes, str]:
            with self.engine.connect() as c:
                return media.load(c, self.t, key, store=store)

        def remember(media_id: str) -> None:
            with self.engine.begin() as c:
                c.execute(
                    pg_insert(u)
                    .values(media_key=key, channel=row["channel"], from_number=row["from_number"],
                            channel_media_id=media_id)
                    .on_conflict_do_update(
                        index_elements=[u.c.media_key, u.c.channel, u.c.from_number],
                        set_={"channel_media_id": media_id, "uploaded_at": func.now()},
                    )
                )  # fmt: skip

        try:
            upload = getattr(self.channel, "upload", None)
            if upload is None:  # a channel that takes the file with the message
                data, mime = await asyncio.to_thread(read)
                return replace(message, media_bytes=data, media_mime=mime)
            media_id = await asyncio.to_thread(cached)
            if media_id is None:
                data, mime = await asyncio.to_thread(read)
                media_id = await upload(row["from_number"], data, mime)
                await asyncio.to_thread(remember, media_id)
            return replace(message, channel_media_id=media_id)
        except media.MediaMissingError as e:
            raise SendError(f"{message.kind}: no file {e}", retryable=False) from None

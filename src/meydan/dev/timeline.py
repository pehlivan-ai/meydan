"""What the dev page shows of a synthetic actor's conversation, and skipping its waits.

`timeline` is two views of one conversation: what the person sees (their messages, seen, the
replies as they were sent) and what happened inside (why each message waited, each turn, a
follow-up waiting). `skip` moves time ahead for that conversation: its waits (holds and a
follow-up) come closer by some seconds, or the soonest comes now, and the app's clock, when it
is a `meydan.clock.Ahead`, moves as far, so the agent reads the time it would be then.
"""

from datetime import timedelta
from typing import Any

from sqlalchemy import Connection, func, select, update

from meydan.channels.base import Outbound
from meydan.channels.local import render
from meydan.clock import Ahead, Clock
from meydan.runtime.core import Runtime
from meydan.wake import wake

# Fictional numbers (555-0100 to 0199 are reserved for fiction): never a real person's.
FICTIONAL = "+120255501"
PATTERN = r"^\+120255501\d{2}$"


def conversations(conn: Connection, runtime: Runtime, sender: str) -> list:
    i = runtime.t.inbox
    return list(conn.scalars(select(i.c.conversation_id).where(i.c.sender == sender).distinct()))


def app_time(clock: Clock | None) -> dict[str, Any] | None:
    """The app's clock and how far it was moved ahead (None: no clock given)."""
    if clock is None:
        return None
    ahead = clock.source.by if isinstance(clock.source, Ahead) else timedelta(0)
    return {"now": clock.now(), "ahead_s": ahead.total_seconds(), "zone": clock.zone}


def card(message: Outbound) -> dict[str, Any] | None:
    """What a message shows beyond its text, as the channel draws it: a link's button, a pin, a
    contact card, a picture, a template's name; and the touchpoint it says. None for plain text."""
    shown: dict[str, Any] = {"type": message.kind}
    if message.kind == "link":
        shown.update(label=message.url_label or "Open", url=message.url)
    elif message.kind == "location":
        shown.update(place=message.place, address=message.address, lat=message.lat,
                     lng=message.lng)  # fmt: skip
    elif message.kind == "contact":
        shown.update(name=message.contact_name, phone=message.contact_phone,
                     org=message.contact_org, title=message.contact_title)  # fmt: skip
    elif message.kind == "image":
        shown.update(media=message.media)
    elif message.kind == "template":
        shown.update(template=message.template, params=message.params,
                     url_suffix=message.url_suffix)  # fmt: skip
    elif not message.touchpoint:
        return None
    shown["touchpoint"] = message.touchpoint
    return shown


def said(message: Outbound) -> tuple[str, list[dict[str, str]]]:
    """A reply as the person sees it: its text, and what they can tap (each with what a tap sends
    back: a choice's id, a quick reply's payload)."""
    if message.kind == "choices":
        taps = [{"id": c.id, "title": c.title} for c in message.choices]
        return message.body or message.text or "", taps
    text = {
        "link": message.body or message.text,
        "image": message.caption or "",
        "location": "",
        "contact": "",
        "template": message.text,  # a template's words when it went free-form, else its card
    }.get(message.kind, render(message))
    if message.buttons:
        titles = list(message.titles) or list(message.buttons)
        taps = [{"id": p, "title": t} for p, t in zip(message.buttons, titles, strict=False)]
        return text, taps
    return text, []


def timeline(runtime: Runtime, sender: str, clock: Clock | None = None) -> dict[str, Any]:
    """The conversation of `sender` in time order: `messages` (the chat) and `events` (inside),
    the follow-up waiting if any, the database's clock now, and the app's (`clock`)."""
    t = runtime.t
    i, o, tu, cv = t.inbox, t.outbox, t.turns, t.conversations
    with runtime.engine.connect() as conn:
        now = conn.scalar(select(func.clock_timestamp()))
        ids = conversations(conn, runtime, sender)
        if not ids:
            return {"now": now, "messages": [], "events": [], "follow_up": None,
                    "app": app_time(clock)}  # fmt: skip
        messages: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        shown = getattr(runtime.channel, "typing_shown", {})  # a LocalChannel's
        typing_at = None
        for r in conn.execute(select(i).where(i.c.conversation_id.in_(ids))).mappings():
            if (at := shown.get(r["message_id"])) and (typing_at is None or at > typing_at):
                typing_at = at
            messages.append({
                "at": r["received_at"], "from": "person", "text": r["text"], "kind": r["kind"],
                "seen": r["read_at"], "typing": r["typing_at"],
            })  # fmt: skip
            events.append({
                "at": r["received_at"], "kind": "message", "text": r["text"],
                "hold": r["hold_reason"], "until": r["reply_after"],
                "answered": r["processed_at"] is not None,
            })  # fmt: skip
        for r in conn.execute(select(o).where(o.c.conversation_id.in_(ids))).mappings():
            out = Outbound.from_payload(r["message"])
            if r["status"] == "superseded":  # never sent: the person wrote again first
                events.append({"at": r["created_at"], "kind": "unsent", "text": render(out)})
                continue
            if r["sent_at"] is None and r["status"] not in ("failed", "dead"):
                continue  # not on the person's screen yet: the app paces its bubbles
            text, buttons = said(out)
            messages.append({
                "at": r["sent_at"] or r["created_at"], "from": "agent", "status": r["status"],
                "text": text, "buttons": buttons, "id": r["channel_message_id"],
                "card": card(out),
            })  # fmt: skip
        for r in conn.execute(select(tu).where(tu.c.conversation_id.in_(ids))).mappings():
            events.append({
                "at": r["started_at"], "kind": "turn", "status": r["status"],
                "follow_up": r["messages_in"] == 0, "finished": r["finished_at"],
                "seconds": (r["finished_at"] - r["started_at"]).total_seconds(),
                "replies": r["messages_out"], "actions": r["actions"] or [],
                "cost": float(r["cost_usd"]) if r["cost_usd"] is not None else None,
                "error": r["error"],
            })  # fmt: skip
        ev = t.events
        for r in conn.execute(
            select(ev.c.at, ev.c.data).where(ev.c.kind == "turn.quiet", ev.c.subject_id.in_(ids))
        ).mappings():
            data = r["data"] or {}
            events.append({"at": r["at"], "kind": "quiet", "why": data.get("why"),
                           "next": data.get("next")})  # fmt: skip
        pending = conn.execute(
            select(cv.c.follow_up_at, cv.c.follow_up_why)
            .where(cv.c.id.in_(ids), cv.c.follow_up_at.is_not(None))
            .order_by(cv.c.follow_up_at)
        ).first()
    messages.sort(key=lambda m: m["at"])
    events.sort(key=lambda e: e["at"])
    if clock is not None and isinstance(clock.source, Ahead):  # on the app's clock, as it was
        for x in (*messages, *events):
            x["shown"] = x["at"] + clock.source.by_at(x["at"])
    follow_up = {"at": pending[0], "why": pending[1]} if pending else None
    return {"now": now, "messages": messages, "events": events, "follow_up": follow_up,
            "typing_at": typing_at, "app": app_time(clock)}  # fmt: skip


def skip(
    runtime: Runtime, sender: str, seconds: float | None = None, clock: Clock | None = None
) -> dict[str, float]:
    """Move time ahead for this conversation: its waits come `seconds` closer, or (None) the
    soonest comes now and the others as much closer. The app's clock moves as far when it is an
    `Ahead`. Returns how many waits moved and by how many seconds."""
    t = runtime.t
    i, cv = t.inbox, t.conversations
    with runtime.engine.begin() as conn:
        ids = conversations(conn, runtime, sender)
        if not ids:
            return {"moved": 0, "seconds": 0.0}
        held = i.c.reply_after
        waiting = (i.c.conversation_id.in_(ids), i.c.processed_at.is_(None), held.is_not(None))
        due = cv.c.follow_up_at
        if seconds is None:  # the soonest wait comes now
            now = conn.scalar(select(func.clock_timestamp()))
            soonest = [
                conn.scalar(select(func.min(held)).where(*waiting)),
                conn.scalar(select(func.min(due)).where(cv.c.id.in_(ids))),
            ]
            soonest = [s for s in soonest if s is not None]
            seconds = max((min(soonest) - now).total_seconds(), 0.0) if soonest else 0.0
        by = timedelta(seconds=seconds)
        moved = conn.execute(update(i).where(*waiting).values(reply_after=held - by)).rowcount
        moved += conn.execute(
            update(cv).where(cv.c.id.in_(ids), due.is_not(None)).values(follow_up_at=due - by)
        ).rowcount
        wake(conn, "runtime")
    if clock is not None and isinstance(clock.source, Ahead):
        clock.source.move(seconds)
    return {"moved": moved, "seconds": seconds}

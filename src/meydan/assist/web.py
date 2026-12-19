"""Assist over HTTP, beside the operator's routes (extra `api`): a draft, a change, and sending it.

    app.include_router(assist_routes(auth, Assist(runtime)), prefix="/assist")

Nothing happens until it is asked for. A screen shows `messages` as they would look when sent (the
shape of a thread's lines), gives them back as the person left them, and sends. Who may: whoever
may write (`meydan.operator.web`). What a draft attached (a pin) is kept here, in this process, for
a while: the screen names it by its `attachment` and can send nothing else as one.
"""

import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import insert, select

from meydan import operator
from meydan.assist import Assist, Draft
from meydan.auth.core import Principal
from meydan.auth.web import Auth
from meydan.channels.base import Outbound
from meydan.observe.query import as_shown
from meydan.operator.web import READ, WRITE, reader

log = logging.getLogger("meydan.assist")
KEPT = 500  # attachments remembered at once, the oldest forgotten first


class Piece(BaseModel):
    """One message as it is on the person's screen."""

    text: str | None = Field(None, max_length=4096)
    attachment: str | None = Field(None, max_length=64)  # one a draft gave, by its name
    theirs: bool = False  # the person wrote or changed it


class Pieces(BaseModel):
    messages: list[Piece] = Field(min_length=1, max_length=10)


class ReviseRequest(Pieces):
    note: str = Field(min_length=1, max_length=1000)  # what to change, in their own words


class SendRequest(Pieces):
    name: str | None = Field(None, max_length=255)  # who is writing, as their team calls them


class DraftOut(BaseModel):
    messages: list[dict[str, Any]]  # each: `text` or `attachment`, and the parts a thread draws
    proposed: list[dict[str, Any]]  # what the agent would have done: {tool, args}
    answers: uuid.UUID  # their newest message it was written for
    said: str  # one line from whoever changed it


def routes(
    auth: Auth, assist: Assist, *, take_over_after_writing: timedelta | None = timedelta(minutes=30)
) -> APIRouter:
    router = APIRouter(tags=["assist"])
    writes = Annotated[Principal, Depends(auth.require(*READ, WRITE))]
    runtime = assist.runtime
    engine, t = runtime.engine, runtime.t
    kept: OrderedDict[str, Outbound] = OrderedDict()

    def shown(d: Draft | None, channel: str) -> DraftOut:
        if d is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Nobody wrote here.")
        out = []
        for m in d.messages:
            name = None
            if m.kind != "text":
                name = uuid.uuid4().hex
                kept[name] = m
                while len(kept) > KEPT:
                    kept.popitem(last=False)
            out.append({"attachment": name} | as_shown(m.to_payload(), channel))
        return DraftOut(
            messages=out, answers=d.answers, said=d.said,
            proposed=[{"tool": tool, "args": args} for tool, args in d.proposed],
        )  # fmt: skip

    def taken(pieces: list[Piece]) -> list[Outbound]:
        out = []
        for p in pieces:
            if p.attachment is not None:
                if p.attachment not in kept:
                    raise HTTPException(status.HTTP_409_CONFLICT, "attachment forgotten")
                out.append(kept[p.attachment])
            elif p.text and p.text.strip():
                out.append(Outbound.text_message(p.text.strip()))
        if not out:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "nothing to send")
        return out

    async def tried(writing: Awaitable[Draft | None]) -> Draft | None:
        """A model that is down or late is said as such: the person writes it themselves."""
        try:
            return await writing
        except Exception as e:
            log.exception("no draft")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no draft now") from e

    def opened(person: Principal, conversation_id: uuid.UUID, action: str) -> str:
        """The conversation's channel; who had the agent read it for them is in the audit trail."""
        cv = t.conversations
        with engine.begin() as conn:
            channel = conn.scalar(select(cv.c.channel).where(cv.c.id == conversation_id))
            if channel is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
            conn.execute(
                insert(t.audit).values(actor_id=person.actor_id, action=action,
                                       subject_id=conversation_id, on_behalf_of=person.on_behalf_of)
            )  # fmt: skip
        return channel

    @router.post("/conversations/{conversation_id}/draft")
    async def draft(person: writes, conversation_id: uuid.UUID) -> DraftOut:
        """What the agent would say now. Nothing is sent and nothing is done."""
        channel = await run_in_threadpool(opened, person, conversation_id, "assist:draft")
        return shown(await tried(assist.draft(conversation_id)), channel)

    @router.post("/conversations/{conversation_id}/revise")
    async def revise(person: writes, conversation_id: uuid.UUID, body: ReviseRequest) -> DraftOut:
        """The messages on the screen, changed as the person said."""
        channel = await run_in_threadpool(opened, person, conversation_id, "assist:revise")
        mine = {n for n, p in enumerate(body.messages) if p.theirs}
        messages = taken(body.messages)
        d = await tried(assist.revise(conversation_id, messages, body.note, theirs=mine))
        return shown(d, channel)

    @router.post("/conversations/{conversation_id}/send")
    async def send(
        person: writes, conversation_id: uuid.UUID, body: SendRequest
    ) -> operator.Takeover | None:
        """Send them as the person, who then has the conversation (as writing does)."""
        messages = taken(body.messages)

        def go() -> operator.Takeover | None:
            with engine.begin() as conn:
                by = (
                    operator.staff_actor(conn, t, person.on_behalf_of, body.name)
                    if person.on_behalf_of
                    else person.actor_id
                )
                operator.send(
                    conn, runtime, conversation_id, "", by, messages=messages,
                    take_over_for=take_over_after_writing, taken_by=reader(person),
                )  # fmt: skip
                conn.execute(
                    insert(t.audit).values(
                        actor_id=person.actor_id, action="operator:send",
                        subject_id=conversation_id, on_behalf_of=person.on_behalf_of)
                )  # fmt: skip
                return operator.takeover_of(conn, t, conversation_id)

        try:
            return await run_in_threadpool(go)
        except operator.NotFoundError as e:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from e
        except operator.WindowClosedError as e:
            raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e

    return router

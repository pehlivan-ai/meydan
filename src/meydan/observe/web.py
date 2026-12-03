"""HTTP surface for the read models (extra `api`): mount next to meydan.auth.web.

    app.include_router(observe_routes(auth, Visibility.trusted("ops")), prefix="/observe")

Every endpoint needs a signed-in principal; scopes are enforced by the read models themselves
(403), and a conversation you may not see is a 404, like one that doesn't exist. `/stream` is
the same models' changes, live (meydan.conversations): ids and statuses, filtered per reader.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.sse import EventSourceResponse

from meydan.auth.core import Principal
from meydan.auth.web import Auth
from meydan.conversations import PREFIX, PRESENCE, hears, reader, reader_name
from meydan.live import Presence
from meydan.live import web as live_web
from meydan.observe import query
from meydan.observe.query import (
    NEED_TO_KNOW,
    ConversationDetail,
    ConversationRow,
    CostReport,
    EndpointRow,
    NotAllowedError,
    Overview,
    Problem,
    TemplateRow,
)
from meydan.visibility import Visibility


def routes(auth: Auth, visibility: Visibility = NEED_TO_KNOW, media_store=None) -> APIRouter:
    """The read models over HTTP, showing what `visibility` allows each person. `media_store`:
    where the bytes of the files we send live (meydan.media; Postgres unless given)."""
    router = APIRouter(tags=["observe"])
    signed_in = Annotated[Principal, Depends(auth.signed_in)]

    def read(fn, *args, **kwargs):
        try:
            with auth.engine.begin() as conn:
                return fn(conn, auth.t, *args, visibility=visibility, **kwargs)
        except NotAllowedError as e:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed.") from e

    @router.get("/overview")
    def overview(
        person: signed_in, hours: Annotated[int, Query(ge=1, le=24 * 30)] = 24
    ) -> Overview:
        """Turns, cost, latency and delivery health over the last hours."""
        return read(query.overview, person, hours)

    @router.get(
        "/stream", response_class=EventSourceResponse, dependencies=[Depends(live_web.available)]
    )
    async def stream(person: signed_in):
        """Every change of a conversation this reader may see, as it happens (meydan.conversations:
        `ready`, then `conversation.*` events with ids and statuses, `reset` to read again). For
        the team (`conversations:read:all`) the stream is also their presence: `ready` says
        `{connection, you, present}` and `presence.conversation.*` tells who is looking or
        writing where."""
        sees_all = visibility.sees(person, "all_conversations")
        who = reader(person)

        def mine() -> set[str]:
            with auth.engine.connect() as conn:
                return {str(c) for c in query.own_conversations(conn, auth.t, person.actor_id)}

        def name() -> str | None:
            with auth.engine.connect() as conn:
                return reader_name(conn, auth.t, who)

        own = set() if sees_all else await run_in_threadpool(mine)
        allow = hears(sees_all, visibility.sees(person, "agent_details"), own)
        if not sees_all:  # outside the team: their own messages and ticks, no presence
            async for e in live_web.events(auth.engine, PREFIX, allow=allow):
                yield e
            return
        async for e in live_web.events(
            auth.engine, [PREFIX, PRESENCE], allow=allow,
            presence=Presence.of(auth.engine), who=who, name=await run_in_threadpool(name),
        ):  # fmt: skip
            yield e

    @router.get("/conversations")
    def conversations(
        person: signed_in, limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[ConversationRow]:
        """Conversations, most recent first (yours only, unless you may read all)."""
        return read(query.conversations, person, limit)

    @router.get("/conversations/{conversation_id}")
    def conversation(person: signed_in, conversation_id: uuid.UUID) -> ConversationDetail:
        """Transcript and each turn's timeline, tokens and cost."""
        found = read(query.conversation, person, conversation_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
        return found

    @router.get("/media/{key}", response_class=Response)
    def media(person: signed_in, key: str) -> Response:
        """A file we sent (an image), shown as the conversation it went out in is shown."""
        found = read(query.media, person, key, store=media_store)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")
        data, mime = found
        return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})

    @router.get("/costs")
    def costs(person: signed_in, days: Annotated[int, Query(ge=1, le=366)] = 30) -> CostReport:
        """Cost per day and per model."""
        return read(query.costs, person, days)

    @router.get("/problems")
    def problems(
        person: signed_in, hours: Annotated[int, Query(ge=1, le=24 * 30)] = 72
    ) -> list[Problem]:
        """Failed turns and dead letters, newest first."""
        return read(query.problems, person, hours)

    @router.get("/templates")
    def templates(person: signed_in) -> list[TemplateRow]:
        """Message templates: review status, category, quality, messages held for them."""
        return read(query.templates, person)

    @router.get("/endpoints")
    def endpoints(person: signed_in) -> list[EndpointRow]:
        """Our numbers and email addresses: status, quality, limit, health checks."""
        return read(query.endpoints, person)

    return router

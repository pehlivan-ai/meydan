"""meydan.live over HTTP (extra `api`): a subscription served as Server-Sent Events.

    @router.get("/orders/stream", response_class=EventSourceResponse)
    async def orders(person: signed_in):
        mine = lambda e: e.data.get("owner") == str(person.actor_id)
        async for e in live.web.events(engine, "order", allow=mine):
            yield e

FastAPI's own SSE (0.135+) does the wire: keep-alive comments every 15 s, no caching, no proxy
buffering, and stopping when the browser leaves. This adds the hub, `ready` and `reset`.

The stream says `ready` first (listening now: load the state), then each event under its own
name as `{"key", "version", "data"}` with its id, and `reset` whenever events may have been
missed (load again). docs/live.md has the browser side: hold events while loading, then apply
only versions newer than what was loaded.

Who may watch is said on every stream: `allow=` a rule, or `allow=anyone` for what is public on
purpose. Checks that need the database go in the route's dependencies, before the stream starts.
"""

from collections.abc import AsyncIterator, Iterable
from typing import Any

from fastapi import HTTPException, status
from fastapi.sse import ServerSentEvent
from sqlalchemy import Engine

from meydan.live.events import READY, RESET, Event
from meydan.live.fanout import Allow
from meydan.live.hub import Hub
from meydan.live.links import InvalidLinkError, Link, Links


def anyone(event: Event) -> bool:
    """Everyone who can reach the route sees every event: for what is public on purpose."""
    return True


def frame(event: Event) -> ServerSentEvent:
    """One event as the browser gets it."""
    if event.name == RESET:
        return ServerSentEvent(event=RESET, data={})
    return ServerSentEvent(
        event=event.name,
        id=event.id,
        data={"key": event.key, "version": event.version, "data": event.data},
    )


async def events(
    source: Hub | Engine,
    names: str | Iterable[str],
    *,
    allow: Allow,
    key: Any = None,
    latest: bool = False,
    buffer: int = 256,
    retry_ms: int | None = None,
) -> AsyncIterator[ServerSentEvent]:
    """The stream for one watcher: `ready`, then events, with `reset` when some were missed.
    `allow` is required (a rule, or `anyone`). `latest`: a slow watcher gets only the newest
    version per thing. `retry_ms`: how long a browser waits before reconnecting."""
    hub = source if isinstance(source, Hub) else Hub.of(source)
    rule = None if allow is anyone else allow
    async with hub.subscribe(names, key=key, allow=rule, latest=latest, buffer=buffer) as sub:
        yield ServerSentEvent(event=READY, data={}, retry=retry_ms)
        async for event in sub:
            yield frame(event)


def link(links: Links):
    """A dependency that opens the link in the path or query (`token`): the `Link`, or 404
    (malformed, not ours, expired: all the same to the holder)."""

    def opened(token: str) -> Link:
        try:
            return links.open(token)
        except InvalidLinkError as e:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.") from e

    return opened


__all__ = ["anyone", "events", "frame", "link"]

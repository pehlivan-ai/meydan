"""Development: write to your own app as a synthetic actor, on your machine (extras `runtime` +
`api`).

    app.include_router(dev.routes(runtime, to=Address("wa-pnid", phone_number_id)), prefix="/dev")
    # then open http://localhost:<port>/dev/

Each message you write goes through `runtime.receive` from a fictional number, so the synthetic
actor is settled, routed and remembered like anyone who writes. The page has two sides:

- The conversation, as the person sees it on the app's channel: their messages with "seen", the
  replies as they were sent (paced as the app paces them), "typing…" while a turn runs.
- The console: why each message waited (`hold_reason`), each turn (replied, superseded, failed;
  a follow-up when the agent looked again on its own), its time and cost, and what waits now
  (a hold, a follow-up). Its buttons move time ahead: to the next wait, or +1 min, +10 min, +1 h
  (`timeline.skip`); with the app's clock given (`routes(..., clock=)`, an `Ahead` source), it
  moves too, so the agent reads the time it would be then.

Only with a `LocalChannel`: nothing leaves the machine, and a real channel refuses the page.
Parts: `timeline` (what the page shows, skipping waits), `page/` (the page itself).
"""

import secrets
import uuid
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from meydan.channels.base import Address, Inbound
from meydan.channels.local import LocalChannel, LocalChannelError
from meydan.clock import Clock
from meydan.dev.timeline import FICTIONAL, PATTERN, skip, timeline
from meydan.runtime.core import Runtime

PAGE = files("meydan.dev") / "page"
ASSETS = {"style.css": "text/css", "app.js": "text/javascript"}


class Tapped(BaseModel):
    id: str = Field(min_length=1, max_length=256)  # what the tap sends back (a choice's id)
    reply_to: str | None = Field(None, max_length=256)  # the message it was on


class Written(BaseModel):
    sender: str = Field(alias="from", pattern=PATTERN)
    text: str = Field(min_length=1, max_length=4096)
    tapped: Tapped | None = None  # a button pressed, as a channel delivers it


class Skip(BaseModel):
    sender: str = Field(alias="from", pattern=PATTERN)
    seconds: float | None = Field(None, gt=0, le=86400)  # None: everything waiting runs now


def routes(runtime: Runtime, *, to: Address, clock: Clock | None = None) -> APIRouter:
    """The page's routes. `clock`: the app's; when its source is a `meydan.clock.Ahead`, moving
    time ahead moves it too, so the agent reads the time it would be then."""
    if not isinstance(runtime.channel, LocalChannel):
        raise LocalChannelError("meydan.dev needs a LocalChannel: it must never meet real people")
    channel = runtime.serves or runtime.channel.name
    router = APIRouter(tags=["dev"])

    @router.get("/", response_class=HTMLResponse)
    def page() -> str:
        return (PAGE / "index.html").read_text(encoding="utf-8")

    @router.post("/actors")
    def new_actor() -> dict[str, str]:
        """A fictional number to write from: a new synthetic actor from its first message."""
        return {"address": f"{FICTIONAL}{secrets.randbelow(100):02d}"}

    @router.post("/messages")
    async def write(m: Written) -> dict[str, str]:
        mid = f"dev.{uuid.uuid4().hex}"
        kind, payload, reply_to = "text", {}, None
        if (
            m.tapped is not None
        ):  # a pressed button: what `meydan.channels.base.reply_payload` reads
            kind, reply_to = "button", m.tapped.reply_to
            payload = {"type": "button", "button": {"payload": m.tapped.id, "text": m.text}}
        inbound = Inbound(
            channel,
            mid,
            to,
            Address("tel", m.sender),
            datetime.now(UTC),
            kind,
            m.text,
            payload,
            reply_to=reply_to,
        )

        def store() -> None:
            with runtime.engine.begin() as conn:
                runtime.receive(conn, [inbound], [])

        await run_in_threadpool(store)
        return {"id": mid}

    @router.get("/timeline")
    def read(sender: str) -> dict[str, Any]:
        """What happened in the conversation of `sender`, in time order."""
        if not sender.startswith(FICTIONAL):
            raise HTTPException(400, "only fictional numbers")
        return timeline(runtime, sender, clock)

    @router.post("/skip")
    def move(s: Skip) -> dict[str, float]:
        """Move time ahead for this conversation: by `seconds`, or to its soonest wait."""
        return skip(runtime, s.sender, s.seconds, clock)

    @router.get("/media/{key}")
    def picture(key: str) -> Response:
        """A picture an agent sent (meydan.media), to show it in the chat as the person sees it."""
        from meydan import media  # noqa: PLC0415

        with runtime.engine.connect() as conn:
            try:
                data, mime = media.load(conn, runtime.t, key)
            except media.MediaMissingError as e:
                raise HTTPException(404) from e
        return Response(data, media_type=mime)

    @router.get("/{name}")  # last: the routes above come first
    def asset(name: str) -> Response:
        if name not in ASSETS:
            raise HTTPException(404)
        return Response((PAGE / name).read_text(encoding="utf-8"), media_type=ASSETS[name])

    return router


__all__ = ["FICTIONAL", "routes", "skip", "timeline"]

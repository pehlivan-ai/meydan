"""A Meydan App's door for integrations (extra `api`): plain HTTP and JSON, for any language.

    app.include_router(integration_routes(integrations, url=...), prefix="/link")

    GET  /invite/<code>                             -> the page to hand to whoever connects it
    POST /pair       {"code", "key"}                -> {"integration", "trial", "cursor"}
    GET  /protocols                                 -> what you may send and receive, with schemas
    POST /send       {"type", "id", "at", "data"}   -> {"status": "accepted"} or the answer
                     {"type", "re", "data"}            your answer to a question
    POST /read       {"after": cursor, "wait"?: 25} -> {"messages", "cursor", "more", "missed"}
    POST /cancel     {}

Who you are: `x-integration` and a Standard Webhooks `v2a` signature whose endpoint id is
`<integration>/<path>` ("…/send"). A refusal is {"error": "..."}: 400 put it right, 401 not
known here. On anything else, or no answer, send the same again with the same `id`.
"""

import asyncio
import inspect
import json
import logging
from collections import Counter
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import TypeAdapter, ValidationError

from meydan.integrations.address import check, safe
from meydan.integrations.core import EXTERNAL_SYSTEM, Integrations, Page
from meydan.integrations.errors import NotConnectedError, RefusedError
from meydan.integrations.mailbox import WAKE
from meydan.integrations.page import page
from meydan.live import Hub

log = logging.getLogger(__name__)

BODY_MAX = 256 * 1024
WAIT_MAX = 25  # seconds; most proxies cut a silent request at 30 or 60
WAITS_EACH = 4  # held requests per integration and process; beyond that they are answered at once
WHEN = TypeAdapter(datetime)


def _only(d: dict, *allowed: str) -> None:
    if extra := set(d) - set(allowed):
        raise RefusedError(
            f"unknown: {', '.join(sorted(extra))[:200]} (allowed: {', '.join(allowed)})"
        )


def _text(d: dict, key: str, *, needed: bool = True) -> str | None:
    v = d.get(key)
    if v is None and not needed:
        return None
    if not isinstance(v, str) or not v:
        raise RefusedError(f"{key}: a text is needed")
    return v


def _number(d: dict, key: str, default: int) -> int:
    v = d.get(key, default)
    if type(v) is not int:
        raise RefusedError(f"{key}: a whole number")
    return v


def routes(integrations: Integrations, *, url: str | None = None) -> APIRouter:
    """`url`: where this is served from outside, prefix included (`https://app.example/link`), for
    the invitation page; without it, what the request says (wrong behind a proxy that ends TLS).
    An address where the words could be read on the way is refused (`address`), here and not on the
    day someone connects."""
    if url is not None:
        url = check(url).rstrip("/")

    async def invite(code: str, request: Request) -> PlainTextResponse:
        def look():
            with integrations.engine.connect() as conn:
                return integrations.peers.invitation(conn, code)

        head = {"cache-control": "no-store", "content-type": "text/markdown; charset=utf-8"}
        inv = await asyncio.to_thread(look)
        if inv is None:
            text = "This invitation is unknown, used or too old. Ask for a new one.\n"
            return PlainTextResponse(text, 404, headers=head)
        base = url or str(request.url).rsplit("/invite/", 1)[0]
        if not safe(base):  # behind a proxy that ends TLS, the request says http
            log.error("integrations: %s is not https; give routes(url=...) the real address", base)
            text = "This Meydan App does not know its own https address. Tell its owner.\n"
            return PlainTextResponse(text, 500, headers=head)
        return PlainTextResponse(
            page(integrations.plays, base, code, inv, integrations.wires(inv.allow)), headers=head
        )

    def pair(name: None, d: dict) -> dict:
        _only(d, "code", "key")
        with integrations.engine.begin() as conn:
            return integrations.pair(conn, _text(d, "code"), _text(d, "key", needed=False))

    def protocols(name: str, d: dict) -> dict:
        with integrations.engine.begin() as conn:
            only = integrations.spoken(conn, name)
        return {
            "protocols": [
                {"name": p.name, "you": p.other(ours), "about": p.about, "messages": messages}
                for p, ours in integrations.plays.items()
                if (messages := p.schemas(p.other(ours), only))
            ]
        }

    def send(name: str, d: dict) -> dict:
        kind = _text(d, "type")
        if "re" in d:
            _only(d, "type", "re", "data")
            return integrations.receive(name, f"{kind}_answer", _text(d, "re"), d.get("data"))[0]
        _only(d, "type", "id", "at", "data")
        try:
            at = WHEN.validate_python(_text(d, "at")) if d.get("at") is not None else None
        except ValidationError:
            raise RefusedError("at: not a time (ISO 8601, with a time zone)") from None
        return integrations.receive(name, kind, _text(d, "id"), d.get("data"), at)[0]

    waiting: Counter[str] = Counter()

    async def read(name: str, d: dict) -> dict:
        """Answers at once if there is something; otherwise holds the request until there is, or
        `wait` seconds passed. So a question arrives at once, at a system that has no address."""
        _only(d, "after", "limit", "wait")
        after = _text(d, "after", needed=False)
        limit, wait = _number(d, "limit", 100), min(_number(d, "wait", 0), WAIT_MAX)

        async def look() -> Page:
            return await asyncio.to_thread(integrations.read, name, after, limit)

        def out(p: Page) -> dict:
            return {"messages": p.messages, "cursor": p.cursor, "more": p.more, "missed": p.missed}

        if after is None or wait <= 0 or waiting[name] >= WAITS_EACH:
            return out(await look())
        waiting[name] += 1
        try:
            async with (
                Hub.of(integrations.engine).subscribe(WAKE, key=name, latest=True) as heard,
                asyncio.timeout(wait) as clock,
            ):
                while True:  # listening before looking: nothing falls in between
                    page = await look()
                    if page.messages or page.missed or page.more:
                        return out(page)
                    await anext(heard)
        except TimeoutError:
            if not clock.expired():
                raise
            return out(await look())
        finally:
            waiting[name] -= 1

    def cancel(name: str, d: dict) -> dict:
        _only(d)
        with integrations.engine.begin() as conn:
            integrations.cancel(conn, name, by=EXTERNAL_SYSTEM)
        return {"status": "cancelled"}

    def door(path: str, act: Callable, *, known: bool = True) -> Callable:
        def enter(head: dict, body: bytes) -> tuple[str | None, dict]:
            name = integrations.peers.who(head, body, path) if known else None
            try:
                d = json.loads(body) if body else {}
            except ValueError:
                d = None
            if not isinstance(d, dict):
                why = "the body is not a JSON object"
                if name:
                    integrations.peers.note(name, path, why)
                raise RefusedError(why)
            return name, d

        async def endpoint(request: Request) -> JSONResponse:
            body, name = b"", None
            async for part in request.stream():
                body += part
                if len(body) > BODY_MAX:
                    return JSONResponse({"error": "too large"}, 413)
            try:
                name, d = await asyncio.to_thread(enter, dict(request.headers), body)
                if inspect.iscoroutinefunction(act):
                    return JSONResponse(await act(name, d))
                return JSONResponse(await asyncio.to_thread(act, name, d))
            except NotConnectedError as e:
                return JSONResponse({"error": str(e)}, 401)
            except RefusedError as e:
                if name and act is not send:  # `receive` keeps its own
                    await asyncio.to_thread(integrations.peers.note, name, path, str(e))
                return JSONResponse({"error": str(e)}, 400)

        return endpoint

    router = APIRouter(tags=["integrations"], include_in_schema=False)
    router.add_api_route("/invite/{code}", invite, methods=["GET"])
    router.add_api_route("/pair", door("pair", pair, known=False), methods=["POST"])
    router.add_api_route("/protocols", door("protocols", protocols), methods=["GET"])
    for path, act in (("send", send), ("read", read), ("cancel", cancel)):
        router.add_api_route(f"/{path}", door(path, act), methods=["POST"])
    return router


__all__ = ["BODY_MAX", "WAIT_MAX", "routes"]

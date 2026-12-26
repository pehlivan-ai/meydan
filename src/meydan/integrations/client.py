"""The system's side, in Python: another meydan app, a script, or a test standing in for a system
that isn't there yet. In any other language the invitation page is all it takes.

    me = Client.pair("https://app.example/link", code)     # keep me.keys, a secret
    me.say(finished, Item(name="shoe"), id="sale-42")      # a question returns its answer
    for m in me.read(wait=25):
        me.answer(m, Count(left=3))

In a test, no server: `Client.pair("/link", code, http=TestClient(app))`.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel

from meydan.bridge import headers, new_keypair
from meydan.integrations.address import check
from meydan.integrations.errors import NotConnectedError, RefusedError
from meydan.integrations.protocol import Kind


@dataclass(frozen=True)
class Keys:
    """What the external system keeps. `signing_key` is a secret."""

    integration: str
    signing_key: str


class Client:
    def __init__(self, url: str, keys: Keys, cursor: str | None, *, http: Any = None):
        if not url.startswith("/"):  # a path alone: a test, with `http` standing in for the app
            check(url)
        self.url, self.keys, self.cursor = url.rstrip("/"), keys, cursor
        self.http = http if http is not None else httpx.Client(timeout=40)

    @classmethod
    def pair(cls, url: str, code: str, *, http: Any = None) -> "Client":
        signing_key, public = new_keypair()
        me = cls(url, Keys("", signing_key), None, http=http)
        met = me.call("pair", {"code": code, "key": public})
        me.keys, me.cursor = Keys(met["integration"], signing_key), met["cursor"]
        return me

    def call(self, path: str, body: dict) -> dict:
        """One signed request. Raises `NotConnectedError` or `RefusedError` with the Meydan App's
        words; anything else is worth trying again with the same `id`."""
        request = self.http.build_request("POST", f"{self.url}/{path}", json=body)
        if me := self.keys.integration:
            signed = headers(
                None, request.content, signing_key=self.keys.signing_key, endpoint_id=f"{me}/{path}"
            )
            request.headers.update({"x-integration": me, **signed})
        answer = self.http.send(request, follow_redirects=False)
        if answer.status_code in (400, 401):
            error = NotConnectedError if answer.status_code == 401 else RefusedError
            raise error(answer.json()["error"])
        answer.raise_for_status()
        return answer.json()

    def say(
        self, kind: Kind, data: BaseModel | None = None, *, id: str | None = None,
        at: datetime | None = None,
    ) -> BaseModel | None:  # fmt: skip
        """Say, ask or request. Give an `id` of your own to be able to say it again safely."""
        out = self.call("send", {
            "type": kind.wire, "id": id or f"msg_{uuid.uuid4().hex}",
            "at": (at or datetime.now(UTC)).isoformat(),
            "data": data.model_dump(mode="json") if data is not None else {},
        })  # fmt: skip
        return kind.answer.model_validate(out) if kind.answer else None

    def read(self, wait: int = 0) -> list[dict]:
        """What the Meydan App said since last time. The next read says that these arrived."""
        page = self.call("read", {"after": self.cursor, "wait": wait})
        self.cursor = page["cursor"]
        return page["messages"]

    def answer(self, message: dict, data: BaseModel) -> None:
        self.call("send", {
            "type": message["type"], "re": message["id"], "data": data.model_dump(mode="json"),
        })  # fmt: skip

"""Signed links to watch one thing without a session (the valet key pattern).

A person opens the link a message carried: their order, their place in a queue. Nothing is
stored: the link says what and until when, signed (HMAC-SHA256) with the app's secret. It
opens events only, never the data behind them. It can't be taken back one by one: keep links
short-lived, and rotate the secret (`previous=`) to end them all.
"""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from meydan.live.events import check_key, check_name


@dataclass(frozen=True)
class Link:
    """What a link lets its holder watch: events under `name` for one `key`, until."""

    name: str
    key: str
    until: datetime


class InvalidLinkError(Exception):
    """A link that is malformed, signed with another secret, or past its time."""


class Links:
    def __init__(self, secret: str | bytes, *, previous: Iterable[str | bytes] = ()):
        self._keys = [_derive(secret), *(_derive(p) for p in previous)]

    def token(self, name: str, key: Any, valid_for: timedelta) -> str:
        """A token for events under `name` with this `key`, good for `valid_for`."""
        if valid_for <= timedelta(0):
            raise ValueError("live: a link is valid for some time")
        key = check_key(key)
        if key is None:
            raise ValueError("live: a link watches one thing: give its key")
        until = int(time.time() + valid_for.total_seconds())
        body = json.dumps({"n": check_name(name), "k": key, "e": until}, separators=(",", ":"))
        return f"{_b64(body.encode())}.{_b64(_sign(self._keys[0], body.encode()))}"

    def open(self, token: str) -> Link:
        """What the token lets its holder watch; InvalidLinkError if it doesn't."""
        try:
            body_s, mac_s = token.split(".")
            body, mac = _unb64(body_s), _unb64(mac_s)
        except (ValueError, AttributeError) as e:
            raise InvalidLinkError("malformed") from e
        if not any(hmac.compare_digest(_sign(k, body), mac) for k in self._keys):
            raise InvalidLinkError("not ours")
        try:
            d = json.loads(body)
            name, key, until = d["n"], d["k"], int(d["e"])
        except (ValueError, KeyError, TypeError) as e:
            raise InvalidLinkError("malformed") from e
        if until <= time.time():
            raise InvalidLinkError("expired")
        return Link(name, key, datetime.fromtimestamp(until, UTC))


def _derive(secret: str | bytes) -> bytes:
    raw = secret.encode() if isinstance(secret, str) else secret
    if len(raw) < 32:
        raise ValueError("live: a link secret is at least 32 bytes (secrets.token_urlsafe(32))")
    return hashlib.sha256(b"meydan.live.links\0" + raw).digest()


def _sign(key: bytes, body: bytes) -> bytes:
    return hmac.new(key, body, hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

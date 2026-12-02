"""What travels: an event says the current state of one thing, with its version (docs/live.md).

An event states a value ("the order is ready", version 7), not a change ("one more"). Then a
watcher that sees it twice, or after a snapshot that already had it, ends up the same, and keeping
only the newest per key (`latest`) loses nothing. Its version is the thing's own (a counter or
an updated time raised in the same UPDATE), so a watcher can tell whether its snapshot or the
event is newer.
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from meydan.ids import uuid7

MAX_BYTES = 7999  # Postgres: a payload "must be shorter than 8000 bytes" (all of it, as sent)
KEY_MAX = 200
READY, RESET = "ready", "reset"  # what a watcher hears besides events; no event takes these names
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*$")


@dataclass(frozen=True)
class Event:
    """One thing's state: a dotted `name` (`order.status`), the thing's `key`, its `version`,
    and small `data`. `id` is unique and grows with time."""

    name: str
    data: dict[str, Any] = field(default_factory=dict)
    key: str | None = None
    version: int | None = None
    id: str = ""

    @classmethod
    def new(
        cls,
        name: str,
        data: dict[str, Any] | None = None,
        *,
        key: Any = None,
        version: int | None = None,
    ) -> "Event":
        """A checked event with a fresh id. Raises ValueError for a bad name, key or version."""
        return cls(check_name(name), dict(data or {}), check_key(key), _check_version(version),
                   str(uuid7()))  # fmt: skip

    def to_payload(self) -> str:
        """The event as it travels. ValueError if too large, TypeError if `data` isn't JSON."""
        body = json.dumps(
            {"id": self.id, "name": self.name, "key": self.key, "version": self.version,
             "data": self.data},
            default=_json, ensure_ascii=False, separators=(",", ":"),
        )  # fmt: skip
        size = len(body.encode())
        if size > MAX_BYTES:
            raise ValueError(
                f"live: {self.name} is {size} bytes (at most {MAX_BYTES}): publish ids and a "
                "status, and let the watcher read the rest"
            )
        return body

    @classmethod
    def from_payload(cls, payload: str) -> "Event":
        d = json.loads(payload)
        return cls(d["name"], d.get("data") or {}, d.get("key"), d.get("version"), d["id"])

    def newer_than(self, other: "Event") -> bool:
        """Whether this replaces `other` for the same thing: a higher version, or, without
        versions, the later one."""
        if self.version is not None and other.version is not None:
            return self.version > other.version
        return True


def check_name(name: str) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise ValueError(
            f"live: event name {name!r}: lowercase words joined by dots (`order.status`)"
        )
    if name in (READY, RESET):
        raise ValueError(f"live: {name!r} is what a watcher hears from meydan; name it otherwise")
    return name


def check_key(key: Any) -> str | None:
    if key is None:
        return None
    key = str(key)
    if not key or len(key) > KEY_MAX or "\n" in key or "\r" in key:
        raise ValueError(f"live: a key is one line of 1 to {KEY_MAX} characters")
    return key


def _check_version(version: int | None) -> int | None:
    if version is None:
        return None
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError("live: a version is a whole number, 0 or more (the thing's own counter)")
    return version


def _json(value: Any) -> Any:
    if isinstance(value, uuid.UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(f"live: {type(value).__name__} is not JSON; publish ids and plain values")

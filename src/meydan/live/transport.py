"""How events travel between processes: the port, and its Postgres adapter.

A transport sends a payload inside the caller's transaction and listens for payloads from every
process. Listening never ends: it says `LISTENING` once it listens (again), `LOST` when the
connection drops, and yields each payload in between. What was published while it was lost is
gone; the hub tells its watchers to read again.

Postgres is the only adapter, on purpose: a notification is part of the transaction, and every
meydan app has Postgres. Another one (history to recover from, storage for large events, another
broker) implements the same two methods.
"""

import asyncio
import enum
import logging
import re
from collections.abc import AsyncIterator
from typing import Protocol

from sqlalchemy import Connection, Engine, text
from sqlalchemy.engine import URL, make_url

log = logging.getLogger(__name__)

CHANNEL = "meydan_live"  # one Postgres channel; names are inside the payload


class Signal(enum.Enum):
    LISTENING = "listening"  # (re)connected and listening: from here on nothing is missed
    LOST = "lost"  # the connection dropped: anything published until LISTENING is missed


class Transport(Protocol):
    def send(self, conn: Connection, payload: str) -> None:
        """Send in the caller's transaction: out once it commits, never if it rolls back."""
        ...

    def listen(self) -> AsyncIterator["Signal | str"]:
        """Signals and payloads, in commit order, for as long as it is iterated."""
        ...


def conninfo(source: "Engine | URL | str") -> str:
    """A libpq connection string from an engine or a SQLAlchemy URL (`postgresql+psycopg://`)."""
    if isinstance(source, Engine):
        url = source.url
    elif isinstance(source, str):
        url = make_url(source)
    else:
        url = source
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


class PostgresTransport:
    """LISTEN/NOTIFY on one channel. One listening connection per `listen()`; a dropped one is
    tried again with backoff, and an idle one is checked every `ping_s`."""

    def __init__(
        self,
        source: "Engine | URL | str | None" = None,
        *,
        channel: str = CHANNEL,
        connect_timeout_s: float = 10.0,
        ping_s: float = 30.0,
        max_backoff_s: float = 30.0,
    ):
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", channel):
            raise ValueError("live: a channel is a lowercase Postgres name (letters, digits, _)")
        self.conninfo = conninfo(source) if source is not None else None
        self.channel = channel
        self.connect_timeout_s = connect_timeout_s
        self.ping_s = ping_s
        self.max_backoff_s = max_backoff_s

    def send(self, conn: Connection, payload: str) -> None:
        conn.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": self.channel, "payload": payload},
        )

    async def listen(self) -> AsyncIterator[Signal | str]:
        if self.conninfo is None:
            raise ValueError("live: a transport that listens needs the database (an engine or URL)")
        import psycopg  # here: the `runtime` extra; publishing needs only SQLAlchemy

        delay = 0.5
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self.conninfo,
                    autocommit=True,
                    connect_timeout=max(2, int(self.connect_timeout_s)),
                ) as conn:
                    await conn.execute(f"LISTEN {self.channel}")
                    delay = 0.5
                    yield Signal.LISTENING
                    while True:
                        async for n in conn.notifies(timeout=self.ping_s):
                            yield n.payload
                        await conn.execute("SELECT 1")  # idle: is the connection still there?
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — any failure: listen again after a while
                log.warning("live: listening stopped (%s); again in %.1f s", e, delay)
            yield Signal.LOST
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.max_backoff_s)

"""Live: something changed, and everyone watching it hears at once (docs/live.md).

    with engine.begin() as conn:                              # where it happened
        ...
        live.publish(conn, "order.status", {"status": "ready"}, key=ref, version=row.version)

    async with live.Hub.of(engine).subscribe("order", key=ref) as sub:
        async for event in sub:                               # name, key, version, data
            ...

An event states the current value of one thing with its version, published in the
transaction that changed it (an outbox: names and shapes of its own, not the tables). Each
process that serves watchers listens once (`Hub`) and fans each event out to the subscriptions it
matches, by name, key and the app's rule (`allow`).

Live is for timeliness, never integrity. An event reaches the watchers connected when it
commits, at most once. One that may have missed some (too far behind, or the connection dropped)
hears `reset`: read the state again. What must happen whatever goes wrong is a row, a bus
subscriber or a message, never only a live event; counts come from the state, never from counting
events.

Parts, each with one job, and the seam where meydan grows when an app needs it:

    events     Event: state + version; checked, at most 7999 bytes        typed events per name
    transport  Transport port; PostgresTransport (NOTIFY, reconnects)      history, large events
    fanout     Selector, Fifo / Latest buffers, Subscription, Fanout       other buffer policies
    hub        Hub: a transport to a fan-out, once per process; stats
    links      Links: signed links to watch one thing without a session    revocable links
    web        SSE for browsers (extra `api`)                              other edges

Shapes borrowed, with thanks: DDIA ch. 12–13 (derived state pushed to the device, compaction,
timeliness vs integrity), Thialfi and Centrifugo (version, and "read again" when continuity is
lost), Rails Action Cable (one LISTEN per process), encode/broadcaster (a transport port), EIP
(selective consumer, valet key).
"""

from typing import Any

from sqlalchemy import Connection, Engine

from meydan.live.events import MAX_BYTES, READY, RESET, Event
from meydan.live.fanout import Allow, Subscription
from meydan.live.hub import Hub, LiveUnavailableError, Stats
from meydan.live.links import InvalidLinkError, Link, Links
from meydan.live.presence import Member, Presence
from meydan.live.transport import CHANNEL, PostgresTransport, Transport

_SEND = PostgresTransport()


def publish(
    conn: Connection,
    name: str,
    data: dict[str, Any] | None = None,
    *,
    key: Any = None,
    version: int | None = None,
) -> Event:
    """Publish in this transaction: heard once it commits, never if it rolls back. `version` is
    the thing's own (raised in the same UPDATE): watchers keep the newest."""
    event = Event.new(name, data, key=key, version=version)
    _SEND.send(conn, event.to_payload())
    return event


def publish_now(
    engine: Engine,
    name: str,
    data: dict[str, Any] | None = None,
    *,
    key: Any = None,
    version: int | None = None,
) -> Event:
    """Publish on its own, for truth that lives outside this database (a loop reading a source).
    After a write of yours, publish in that write's transaction instead: two writers publishing
    apart can be heard in the opposite order."""
    with engine.begin() as conn:
        return publish(conn, name, data, key=key, version=version)


__all__ = [
    "CHANNEL",
    "MAX_BYTES",
    "READY",
    "RESET",
    "Allow",
    "Event",
    "Hub",
    "InvalidLinkError",
    "Link",
    "Links",
    "LiveUnavailableError",
    "Member",
    "Presence",
    "PostgresTransport",
    "Stats",
    "Subscription",
    "Transport",
    "publish",
    "publish_now",
]

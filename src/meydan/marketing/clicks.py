"""Clicks: the ad a person came from, as their message carried it (meydan.marketing).

A message that starts from an ad carries where it came from: on WhatsApp, the message's
`referral` (Meta: "Click-to-WhatsApp ads"), with the click's id (`ctwa_clid`), the ad's id and
its headline. Meta asks the business to keep the click id with the conversation and send it back
with a conversion; this keeps it with the person, once per message, from `message.ingested`.
"""

import asyncio
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert

from meydan.bus import DomainEvent, Subscriber
from meydan.runtime import identity
from meydan.runtime.ingest import INGESTED

if TYPE_CHECKING:
    from meydan.marketing import MarketingTables
    from meydan.runtime.tables import RuntimeTables


@dataclass(frozen=True)
class Click:
    """Where a message came from, as the channel told it."""

    network: str  # "meta"
    click_id: str | None  # Meta: ctwa_clid
    source_type: str | None = None  # "ad", "post"
    source_id: str | None = None
    source_url: str | None = None
    headline: str | None = None
    body: str | None = None


@dataclass(frozen=True)
class Kept:
    """A click as it was kept, with whom it came from."""

    id: uuid.UUID
    actor_id: uuid.UUID | None
    click: Click
    at: datetime


def whatsapp_referral(payload: Mapping[str, Any] | None) -> Click | None:
    """A WhatsApp Cloud API message's `referral` (Meta's webhook reference: messages, referral),
    or None when it came from nowhere in particular."""
    ref = (payload or {}).get("referral")
    if not isinstance(ref, Mapping):
        return None

    def text(key: str) -> str | None:
        v = ref.get(key)
        return str(v) if v not in (None, "") else None

    return Click(
        network="meta",
        click_id=text("ctwa_clid"),
        source_type=text("source_type"),
        source_id=text("source_id"),
        source_url=text("source_url"),
        headline=text("headline"),
        body=text("body"),
    )


Parser = Callable[[Mapping[str, Any] | None], Click | None]


class Clicks:
    """Keeps the clicks messages carry: `Runtime(..., subscribers=clicks.subscribers())`.
    `parsers`: a channel's name and how to read a click from its message (WhatsApp's built in)."""

    def __init__(
        self,
        engine: Engine,
        runtime: "RuntimeTables",
        tables: "MarketingTables",
        *,
        parsers: Mapping[str, Parser] | None = None,
        name: str = "marketing.clicks",
    ):
        self.engine, self.rt, self.t = engine, runtime, tables.clicks
        self.parsers = dict(parsers) if parsers is not None else {"whatsapp": whatsapp_referral}
        self.name = name

    def subscribers(self) -> list[Subscriber]:
        return [Subscriber(self.name, (INGESTED,), self._handle)]

    async def _handle(self, fact: DomainEvent) -> None:
        await asyncio.to_thread(self.keep, fact.subject_id)

    def keep(self, inbox_id: uuid.UUID | None) -> Kept | None:
        """The click one received message carried, kept once (None: it carried none)."""
        if inbox_id is None:
            return None
        i = self.rt.inbox
        with self.engine.begin() as conn:
            m = conn.execute(
                select(i.c.channel, i.c.payload, i.c.sender_identity_id, i.c.sent_at)
                .where(i.c.id == inbox_id)
            ).one_or_none()  # fmt: skip
            parse = self.parsers.get(m.channel) if m else None
            click = parse(m.payload) if parse else None
            if m is None or click is None:
                return None
            actor = identity.owner(conn, self.rt, m.sender_identity_id)
            row = conn.execute(
                insert(self.t)
                .values(
                    inbox_id=inbox_id,
                    identity_id=m.sender_identity_id,
                    actor_id=actor,
                    channel=m.channel,
                    network=click.network,
                    click_id=click.click_id,
                    source_type=click.source_type,
                    source_id=click.source_id,
                    source_url=click.source_url,
                    headline=click.headline,
                    body=click.body,
                    at=m.sent_at,
                )  # fmt: skip
                .on_conflict_do_nothing(index_elements=[self.t.c.inbox_id])
                .returning(self.t.c.id)
            ).one_or_none()
            return Kept(row.id, actor, click, m.sent_at) if row else None

    def last(
        self,
        conn: Connection,
        actor_id: uuid.UUID,
        *,
        before: datetime,
        within: timedelta | None = None,
        network: str = "meta",
    ) -> Kept | None:
        """The person's latest click with a click id on this network before `before` (a conversion
        goes back with the click that led to it); with `within`, no older than that."""
        t = self.t
        row = conn.execute(
            select(t)
            .where(
                t.c.actor_id == actor_id,
                t.c.network == network,
                t.c.click_id.is_not(None),
                t.c.at <= before,
                *([t.c.at > before - within] if within is not None else []),
            )  # fmt: skip
            .order_by(t.c.at.desc())
            .limit(1)
        ).one_or_none()
        if row is None:
            return None
        click = Click(
            network=row.network, click_id=row.click_id, source_type=row.source_type,
            source_id=row.source_id, source_url=row.source_url, headline=row.headline,
            body=row.body,
        )  # fmt: skip
        return Kept(row.id, row.actor_id, click, row.at)

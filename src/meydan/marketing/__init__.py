"""Marketing: where people came from, and the business's conversions told back to the ad networks
that brought them (docs/marketing.md). Experimental.

What is particular to an ad network lives here, and only here. It takes its inputs from the rest
of meydan: messages (`message.ingested`) for where someone came from, and conversions
(`meydan.outcomes`) for what they came to. It never reads a person's own outcomes.

- `clicks`: the ad click a message carried (WhatsApp's referral: `ctwa_clid`, the ad), kept with
  the person it came from;
- `signals`: each conversion the app maps (`"app.trial_booked" -> "LeadSubmitted"`) goes to the
  network with the person's latest click, once; it waits while the network is not set up, and
  is let go once it is too old for the network to take;
- `meta`: Meta's Conversions API for business messaging.
"""

from dataclasses import dataclass

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from meydan import data
from meydan.ids import uuid7

SIGNAL_STATES = ("sent", "skipped", "expired", "failed")


@dataclass(frozen=True)
class MarketingTables:
    clicks: Table
    signals: Table


def define_tables(
    metadata: MetaData, *, prefix: str = "meydan_", name: str = "marketing"
) -> MarketingTables:
    """`<name>_clicks` and `<name>_signals`, on the app's metadata; the app's migrations create
    them. They refer to meydan's runtime tables (inbox, identities, actors), which carry `prefix`.
    Both are about people (a click id is one person's), so neither leaves the system."""
    clicks = Table(
        f"{name}_clicks",
        metadata,
        Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7),
        Column(
            "inbox_id",
            UUID(as_uuid=True),
            ForeignKey(f"{prefix}inbox.id"),
            nullable=False,
            unique=True,
        ),  # fmt: skip
        Column(
            "identity_id", UUID(as_uuid=True), ForeignKey(f"{prefix}identities.id"), nullable=False
        ),  # fmt: skip
        Column("actor_id", UUID(as_uuid=True), ForeignKey(f"{prefix}actors.id")),  # as settled then
        Column("channel", Text, nullable=False),
        Column("network", Text, nullable=False),  # "meta"
        Column("click_id", Text),  # Meta: ctwa_clid; none for a post or a click without one
        Column("source_type", Text),  # "ad", "post"
        Column("source_id", Text),  # the ad's id when it was an ad
        Column("source_url", Text),
        Column("headline", Text),
        Column("body", Text),
        Column("at", DateTime(timezone=True), nullable=False),  # when the message was sent
        Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    Index(f"ix_{name}_clicks_actor", clicks.c.actor_id, clicks.c.at)
    signals = Table(
        f"{name}_signals",
        metadata,
        Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7),
        Column("outcome_id", UUID(as_uuid=True), nullable=False),
        Column("network", Text, nullable=False),
        Column("event_name", Text, nullable=False),
        Column("state", Text, nullable=False),
        Column("reason", Text),  # why skipped, expired or failed
        Column("click_id", Text),
        Column("response", JSONB),  # what the network said (never the token)
        Column("at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        UniqueConstraint("outcome_id", "network", name=f"uq_{name}_signals_once"),
        CheckConstraint(
            "state IN (" + ", ".join(repr(s) for s in SIGNAL_STATES) + ")", name="state"
        ),
    )
    data.classify((clicks, signals), data.personal())
    return MarketingTables(clicks, signals)


from meydan.marketing.clicks import Click, Clicks, whatsapp_referral  # noqa: E402
from meydan.marketing.meta import MetaConversions, SignalError  # noqa: E402
from meydan.marketing.signals import Signals  # noqa: E402

__all__ = [
    "Click",
    "Clicks",
    "MarketingTables",
    "MetaConversions",
    "SignalError",
    "Signals",
    "define_tables",
    "whatsapp_referral",
]

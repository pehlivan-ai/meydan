"""Runtime tables, defined on the instance's own MetaData so its Alembic migrates them.

    from meydan.runtime import define_tables
    runtime_tables = define_tables(Base.metadata)

Postgres 16+. Ids are time-ordered UUIDs made by meydan (`meydan.ids.uuid7`), so `ORDER BY id`
is insertion order even within one transaction; insert through SQLAlchemy, which supplies them.

Two groups (docs/identity.md):
- **Who:** actors (person, agent, org), identities (immutable addresses on a channel) and claims
  (append-only evidence that an identity belongs to an actor; the only place who-is-who is decided).
- **What was said:** conversations with their participants (identities), the inbox and the outbox.
  Messages point to identities, never to actors, so re-linking identities never rewrites history.
- **What it took:** one row per turn (timing, status, tokens, cost) and one per model call
  (docs/observe.md), written in the same transaction as the reply.
- **Who may use the app:** sign-ins (proof of control through a channel), sessions and grants
  (docs/auth.md). Secrets are stored only as hashes. A grant is a scope, or a role on an object
  (e.g. `manager` on `club:42`); roles are evaluated by OpenFGA, kept in sync through an outbox
  (docs/access.md).
"""

from dataclasses import dataclass

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from meydan import data
from meydan.ids import uuid7

# held: a template message waiting for its template to become sendable again (out of the line).
# cancelled: an agent reply not yet sent when a person took the conversation over (meydan.operator).
# superseded: never sent, the person wrote again first (the next turn is told what it was).
OUTBOX_STATUSES = (
    "pending", "held", "sent", "delivered", "read", "failed", "dead", "cancelled", "superseded"
)  # fmt: skip
ACTOR_KINDS = ("person", "agent", "org")
CLAIM_STATES = ("proposed", "active")
EXPECTATION_STATES = ("pending", "answered", "expired", "cancelled", "undeliverable")
CLAIM_END_REASONS = ("revoked", "superseded", "dismissed", "expired")
CONVERSATION_KINDS = ("direct", "thread", "group")
PARTICIPANT_ROLES = ("self", "peer", "observer")
TURN_STATUSES = ("replied", "failed", "gave_up", "superseded")
PROBLEM_SOURCES = ("model", "channel", "provider", "app")
DELIVERY_STATUSES = ("pending", "sent", "gone", "failed")
COST_SOURCES = ("provider", "estimate", "mixed")
# pending: to be handled; done: handled; ignored: no handler for its type (kept, visible);
# dead: a handler refused it for good, or it failed too often (docs/bridges.md).
BRIDGE_EVENT_STATUSES = ("pending", "done", "ignored", "dead")
CONNECTION_STATUSES = ("on", "off")
# What the Meydan App said to an external system (docs/integrations.md): waiting, not read yet;
# read: it came back from beyond it; answered: it was a question; dropped: the integration ended
# first.
BRIDGE_OUTGOING_STATUSES = ("waiting", "read", "answered", "dropped")
# A subscriber's copy of a fact (meydan.bus): pending, to be handled (from next_at); running,
# claimed until lease_until; done; dead: refused for good, or failed max_attempts times.
EVENT_DELIVERY_STATUSES = ("pending", "running", "done", "dead")
# How they prove their requests to us: whsec, a shared secret (Standard Webhooks v1); whpk, their
# public key (v2a, ed25519). Only these verify a request (bridge.connections.credentials).
INBOUND_CREDENTIAL_KINDS = ("whsec", "whpk")
# For calling them and checking what they sign their own way: token, what we present to their API
# (a bearer token, an API key); hmac, a secret they sign their results with (algorithm and format
# are the app's). Never used to verify a request to us.
OUTBOUND_CREDENTIAL_KINDS = ("token", "hmac")
CREDENTIAL_KINDS = INBOUND_CREDENTIAL_KINDS + OUTBOUND_CREDENTIAL_KINDS
# ours: we generated it and handed it over; theirs: they generated it and gave it to us.
CREDENTIAL_ORIGINS = ("ours", "theirs")


@dataclass(frozen=True)
class RuntimeTables:
    actors: Table
    identities: Table
    claims: Table
    conversations: Table
    participants: Table
    inbox: Table
    outbox: Table
    turns: Table
    usage: Table
    sign_ins: Table
    sessions: Table
    grants: Table
    audit: Table
    access_outbox: Table
    access_state: Table
    templates: Table
    touchpoints: Table
    endpoints: Table
    expectations: Table
    operator_reads: Table
    operator_holds: Table
    notify_subscriptions: Table
    notifications: Table
    notify_deliveries: Table
    media: Table
    media_blobs: Table
    media_uploads: Table
    bridge_events: Table
    connections: Table
    connection_credentials: Table
    bridge_rejections: Table
    bridge_outgoing: Table
    connection_invitations: Table
    events: Table
    event_subscriptions: Table
    event_deliveries: Table
    problems: Table


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def define_tables(metadata: MetaData, prefix: str = "meydan_") -> RuntimeTables:
    def id_col() -> Column:
        return Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7)

    def ref(table: str, **kw) -> ForeignKey:
        return ForeignKey(f"{prefix}{table}.id", **kw)

    def now_col(name: str) -> Column:
        return Column(name, DateTime(timezone=True), nullable=False, server_default=func.now())

    actors = Table(
        f"{prefix}actors",
        metadata,
        id_col(),
        Column("kind", String(20), nullable=False),
        Column("name", String(255)),  # display only
        now_col("created_at"),
        now_col("updated_at"),
        CheckConstraint(_in("kind", ACTOR_KINDS), name="kind"),
    )

    identities = Table(
        f"{prefix}identities",
        metadata,
        id_col(),
        # tel | wa-bsuid | wa-pnid | mailto | agent | ... (the connector's address scheme)
        Column("scheme", String(30), nullable=False),
        # Namespace that makes `value` unique where the channel scopes it (e.g. the Meta business
        # portfolio for BSUIDs); "" when the value is global (tel, mailto).
        Column("scope", String(100), nullable=False, server_default=""),
        Column("value", String(255), nullable=False),  # normalized: E.164, lowercased email, ...
        Column(
            "attrs", JSONB, nullable=False, server_default=text("'{}'::jsonb")
        ),  # names: no keys
        now_col("first_seen_at"),
        now_col("last_seen_at"),
        Column("retired_at", DateTime(timezone=True)),  # superseded or closed; history stays
        UniqueConstraint("scheme", "scope", "value"),
    )

    claims = Table(
        f"{prefix}claims",
        metadata,
        id_col(),
        Column("identity_id", UUID(as_uuid=True), ref("identities"), nullable=False),
        Column("actor_id", UUID(as_uuid=True), ref("actors"), nullable=False),
        Column("state", String(20), nullable=False),
        # first_contact | channel_cooccurrence | endpoint | imported | proof_of_control | ...
        Column("basis", String(40), nullable=False),
        Column("evidence", JSONB, nullable=False, server_default=text("'{}'::jsonb")),  # refs only
        Column("by_actor_id", UUID(as_uuid=True), ref("actors")),  # who decided; null = a rule
        Column("batch_id", UUID(as_uuid=True)),  # claims written together are undone together
        now_col("valid_from"),
        Column("valid_to", DateTime(timezone=True)),
        Column("end_reason", String(20)),
        CheckConstraint(_in("state", CLAIM_STATES), name="state"),
        CheckConstraint(
            f"end_reason IS NULL OR {_in('end_reason', CLAIM_END_REASONS)}", name="end"
        ),
    )
    # Exactly one current owner per identity.
    Index(
        f"uq_{prefix}claims_owner",
        claims.c.identity_id,
        unique=True,
        postgresql_where=(claims.c.state == "active") & claims.c.valid_to.is_(None),
    )
    Index(f"ix_{prefix}claims_actor", claims.c.actor_id)

    conversations = Table(
        f"{prefix}conversations",
        metadata,
        id_col(),
        Column("kind", String(20), nullable=False, server_default="direct"),
        Column("channel", String(20), nullable=False),
        # Our side: the number/mailbox/agent the conversation happens on (reply affinity).
        Column("endpoint_identity_id", UUID(as_uuid=True), ref("identities"), nullable=False),
        Column("thread_key", String(255)),  # email thread root, group id, ...; null for direct
        now_col("created_at"),
        # The agent looks at the conversation again then, unless the person writes first
        # (meydan.runtime.follow_up); why, for that turn (`Turn.why`).
        Column("follow_up_at", DateTime(timezone=True)),
        Column("follow_up_why", Text),
        # Raised with every change a watcher sees (meydan.conversations.changed): a snapshot
        # carries it, each live event its new value, so a watcher keeps only what is newer.
        Column("version", BigInteger, nullable=False, server_default="0"),
        # When the last message, either way, was stored: raised with the version
        # (meydan.conversations.changed), so the list is ordered without reading any message.
        now_col("last_message_at"),
        CheckConstraint(_in("kind", CONVERSATION_KINDS), name="kind"),
    )
    Index(
        f"ix_{prefix}conversations_last_message",
        conversations.c.last_message_at,
        conversations.c.id,
    )
    Index(
        f"uq_{prefix}conversations_thread",
        conversations.c.channel,
        conversations.c.thread_key,
        unique=True,
        postgresql_where=conversations.c.thread_key.is_not(None),
    )

    participants = Table(
        f"{prefix}participants",
        metadata,
        Column(
            "conversation_id",
            UUID(as_uuid=True),
            ref("conversations", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("identity_id", UUID(as_uuid=True), ref("identities"), nullable=False),
        Column("role", String(20), nullable=False, server_default="peer"),
        now_col("joined_at"),
        Column("left_at", DateTime(timezone=True)),
        PrimaryKeyConstraint("conversation_id", "identity_id"),
        CheckConstraint(_in("role", PARTICIPANT_ROLES), name="role"),
    )
    Index(f"ix_{prefix}participants_identity", participants.c.identity_id)

    inbox = Table(
        f"{prefix}inbox",
        metadata,
        id_col(),
        Column("channel", String(20), nullable=False),
        Column("message_id", String(255), nullable=False),
        Column("conversation_id", UUID(as_uuid=True), ref("conversations"), nullable=False),
        Column("sender_identity_id", UUID(as_uuid=True), ref("identities"), nullable=False),
        # Address values, kept beside the identities for replies and logs (both are immutable).
        Column("to", String(64), nullable=False),  # our endpoint the person wrote to
        Column("sender", String(255), nullable=False),
        Column("sender_name", String(255)),
        Column("kind", String(30), nullable=False),
        Column("text", Text, nullable=False, server_default=""),
        Column("payload", JSONB(none_as_null=True)),
        Column("reply_to", String(255)),  # the channel_message_id of ours it answers, if any
        # A photo they sent, once kept in meydan.media (the worker fetches it before the turn);
        # cleared when the file is forgotten (`media.forget_received`).
        Column("media", Text, ForeignKey(f"{prefix}media.key", ondelete="SET NULL")),
        Column("sent_at", DateTime(timezone=True), nullable=False),
        now_col("received_at"),
        # Presence timeline (database clock): when we showed "seen" and "typing…" for it.
        Column("read_at", DateTime(timezone=True)),
        Column("typing_at", DateTime(timezone=True)),
        # Set when a turn consumed this message (or gave up on it).
        Column("processed_at", DateTime(timezone=True)),
        # Its content is in the system (text at once; a photo once kept, or given up on): only then
        # is it "seen" and only then does it join a turn (meydan.bus, docs/bus.md).
        Column("ingested_at", DateTime(timezone=True)),
        Column("attempts", Integer, nullable=False, server_default="0"),
        Column("error", Text),
        # A turn that failed for a passing reason waits until then (`meydan.runtime.failures`).
        Column("retry_at", DateTime(timezone=True)),
        # Held (meydan.runtime.hold): as the latest message, its turn runs no sooner than this
        # (None: `debounce_s` after it arrived), and why.
        Column("reply_after", DateTime(timezone=True)),
        Column("hold_reason", Text),
        # Idempotent Receiver: channels deliver at least once.
        UniqueConstraint("channel", "message_id"),
    )
    # A conversation's messages (every turn reads them), a person's, and the latest of all.
    Index(f"ix_{prefix}inbox_conversation", inbox.c.conversation_id, inbox.c.received_at)
    Index(f"ix_{prefix}inbox_sender", inbox.c.sender_identity_id)
    Index(f"ix_{prefix}inbox_received", inbox.c.received_at)
    Index(
        f"ix_{prefix}inbox_unprocessed",
        inbox.c.conversation_id,
        inbox.c.received_at,
        postgresql_where=inbox.c.processed_at.is_(None),
    )
    Index(
        f"ix_{prefix}inbox_reply_to",
        inbox.c.reply_to,
        postgresql_where=inbox.c.reply_to.is_not(None),
    )

    outbox = Table(
        f"{prefix}outbox",
        metadata,
        id_col(),
        Column("channel", String(20), nullable=False),
        Column("conversation_id", UUID(as_uuid=True), ref("conversations"), nullable=False),
        Column("recipient_identity_id", UUID(as_uuid=True), ref("identities")),
        Column("from_number", String(64), nullable=False),  # reply affinity
        Column("to", String(255), nullable=False),
        # One outbound turn (an agent's reply) can be several messages, e.g. WhatsApp bubbles.
        Column("turn_id", UUID(as_uuid=True)),
        Column("seq", Integer, nullable=False, server_default="0"),
        Column("message", JSONB, nullable=False),  # Outbound.to_payload()
        Column("ref", String(255)),  # Outbound.ref: the app's key for what it's about
        # Who wrote it, recorded when it is queued, never guessed later (a turn id is no proof:
        # reminders and codes get one too): agent (a turn's reply) | staff (a person on the team,
        # `author_actor_id`) | system (codes, reminders, notices the app sends on its own).
        Column("author", String(10), nullable=False, server_default="system"),
        Column("author_actor_id", UUID(as_uuid=True), ref("actors")),
        Column("status", String(20), nullable=False, server_default="pending"),
        # What a held message waits for besides its template (docs/templates.md): "window" =
        # the person's reply window; it goes when they next write (outbound.release_window).
        Column("wait", String(20)),
        # Not after: past it the message is not sent at all (cancelled), held or pending.
        Column("not_after", DateTime(timezone=True)),
        Column("channel_message_id", String(255), unique=True),  # e.g. wamid once sent
        Column("attempts", Integer, nullable=False, server_default="0"),
        # Not before: paces bubbles and schedules retries. Always computed on the database clock.
        now_col("next_attempt_at"),
        Column("last_error", Text),
        now_col("created_at"),
        Column("sent_at", DateTime(timezone=True)),
        # Receipt times (the channel's clock), each kept from the first receipt that showed it.
        Column("delivered_at", DateTime(timezone=True)),
        Column("read_at", DateTime(timezone=True)),
        now_col("updated_at"),
        CheckConstraint(_in("status", OUTBOX_STATUSES), name="status"),
    )
    Index(f"ix_{prefix}outbox_conversation", outbox.c.conversation_id, outbox.c.created_at)
    Index(
        f"ix_{prefix}outbox_pending",
        outbox.c.conversation_id,
        outbox.c.id,
        postgresql_where=outbox.c.status == "pending",
    )
    Index(f"ix_{prefix}outbox_ref", outbox.c.ref, postgresql_where=outbox.c.ref.is_not(None))
    Index(
        f"ix_{prefix}outbox_waiting",
        outbox.c.recipient_identity_id,
        postgresql_where=(outbox.c.status == "held") & (outbox.c.wait.is_not(None)),
    )
    Index(
        f"ix_{prefix}outbox_not_after",
        outbox.c.not_after,
        postgresql_where=outbox.c.not_after.is_not(None) & outbox.c.status.in_(("pending", "held")),
    )
    turns = Table(
        f"{prefix}turns",
        metadata,
        # The turn's id is also the outbox's turn_id for the reply it produced.
        Column("id", UUID(as_uuid=True), primary_key=True),
        Column("conversation_id", UUID(as_uuid=True), ref("conversations"), nullable=False),
        Column("actor_id", UUID(as_uuid=True), ref("actors")),  # who it was for, as settled then
        Column("channel", String(20), nullable=False),
        Column("started_at", DateTime(timezone=True), nullable=False),
        Column("finished_at", DateTime(timezone=True), nullable=False),
        Column("status", String(20), nullable=False),
        Column("error", Text),
        Column("messages_in", Integer, nullable=False, server_default="0"),
        Column("messages_out", Integer, nullable=False, server_default="0"),
        Column("model_calls", Integer, nullable=False, server_default="0"),
        Column("model", String(120)),  # the last model that answered
        Column("input_tokens", Integer, nullable=False, server_default="0"),
        Column("output_tokens", Integer, nullable=False, server_default="0"),
        Column("cost_usd", Numeric(14, 8)),  # None: no cost known
        Column("cost_source", String(20)),
        # What it did (the tools that changed something), e.g. ["book"]: told to the next turn
        # when this one's reply was not sent.
        Column("actions", JSONB(none_as_null=True)),
        CheckConstraint(_in("status", TURN_STATUSES), name="status"),
        CheckConstraint(f"cost_source IS NULL OR {_in('cost_source', COST_SOURCES)}", name="cost"),
    )
    Index(f"ix_{prefix}turns_conversation", turns.c.conversation_id, turns.c.started_at)
    Index(f"ix_{prefix}turns_started", turns.c.started_at)

    usage = Table(
        f"{prefix}usage",
        metadata,
        id_col(),
        Column("turn_id", UUID(as_uuid=True), ref("turns", ondelete="CASCADE"), nullable=False),
        now_col("at"),
        Column("provider", String(60)),
        Column("model", String(120)),
        Column("input_tokens", Integer, nullable=False, server_default="0"),
        Column("output_tokens", Integer, nullable=False, server_default="0"),
        Column("cache_read_tokens", Integer, nullable=False, server_default="0"),
        Column("cache_write_tokens", Integer, nullable=False, server_default="0"),
        Column("reasoning_tokens", Integer, nullable=False, server_default="0"),
        Column("cost_usd", Numeric(14, 8)),
        Column("cost_source", String(20)),
        CheckConstraint(
            f"cost_source IS NULL OR {_in('cost_source', COST_SOURCES[:2])}", name="cost"
        ),
    )
    Index(f"ix_{prefix}usage_turn", usage.c.turn_id)

    sign_ins = Table(
        f"{prefix}sign_ins",
        metadata,
        id_col(),
        # "received": the person sends us the code shown in the browser; "sent": we send a code
        # to their address and they type it into the browser (meydan.auth, docs/auth.md).
        Column("method", String(10), nullable=False, server_default="received"),
        Column("code_hash", String(64), nullable=False, unique=True),  # sent: salted per browser
        Column("browser_hash", String(64), nullable=False, unique=True),  # what the browser holds
        Column("audience", String(40), nullable=False),  # e.g. "ops": the scope a signer must hold
        now_col("created_at"),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("confirmed_at", DateTime(timezone=True)),
        Column("actor_id", UUID(as_uuid=True), ref("actors")),  # who confirmed it
        Column("identity_id", UUID(as_uuid=True), ref("identities")),  # from which address
        Column("claimed_at", DateTime(timezone=True)),  # when the browser got its session
        Column("attempts", Integer, nullable=False, server_default="0"),  # wrong codes typed
        Column("rejected_at", DateTime(timezone=True)),  # "I didn't request a code"
    )
    Index(f"ix_{prefix}sign_ins_identity", sign_ins.c.identity_id, sign_ins.c.created_at)

    sessions = Table(
        f"{prefix}sessions",
        metadata,
        id_col(),
        Column("token_hash", String(64), nullable=False, unique=True),
        Column("actor_id", UUID(as_uuid=True), ref("actors"), nullable=False),
        Column("audience", String(40), nullable=False),
        now_col("created_at"),
        now_col("last_seen_at"),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("revoked_at", DateTime(timezone=True)),
        Column("label", String(200)),  # e.g. the browser, for "where am I signed in"
    )
    Index(f"ix_{prefix}sessions_actor", sessions.c.actor_id)

    grants = Table(
        f"{prefix}grants",
        metadata,
        id_col(),
        Column("actor_id", UUID(as_uuid=True), ref("actors"), nullable=False),
        Column("scope", String(80), nullable=False),  # a scope ("ops") or a role ("manager")
        Column("object", String(255)),  # the role's object, e.g. "club:42"; None for a scope
        Column("granted_by", UUID(as_uuid=True), ref("actors")),  # None: granted by an operator CLI
        now_col("created_at"),
        Column("revoked_at", DateTime(timezone=True)),
    )
    Index(
        f"uq_{prefix}grants_open",
        grants.c.actor_id,
        grants.c.scope,
        func.coalesce(grants.c.object, ""),
        unique=True,
        postgresql_where=grants.c.revoked_at.is_(None),
    )

    # Who read what that wasn't theirs (e.g. someone else's messages), and when.
    audit = Table(
        f"{prefix}audit",
        metadata,
        id_col(),
        now_col("at"),
        Column("actor_id", UUID(as_uuid=True), ref("actors"), nullable=False),
        Column("action", String(60), nullable=False),  # e.g. "read:messages"
        Column("subject_id", UUID(as_uuid=True)),  # e.g. the conversation
        # A service key reading for someone (X-On-Behalf-Of): who, as the service said it.
        Column("on_behalf_of", String(200)),
    )
    Index(f"ix_{prefix}audit_actor", audit.c.actor_id, audit.c.at)

    # Role assignments waiting to be mirrored to OpenFGA (written with the grant, synced after).
    access_outbox = Table(
        f"{prefix}access_outbox",
        metadata,
        id_col(),
        Column("op", String(10), nullable=False),  # "write" | "delete"
        Column("user", String(255), nullable=False),  # e.g. "actor:<uuid>"
        Column("relation", String(80), nullable=False),
        Column("object", String(255), nullable=False),
        now_col("created_at"),
        Column("synced_at", DateTime(timezone=True)),
        Column("attempts", Integer, nullable=False, server_default="0"),
        Column("last_error", Text),
        CheckConstraint(_in("op", ("write", "delete")), name="op"),
    )
    Index(
        f"ix_{prefix}access_outbox_pending",
        access_outbox.c.id,
        postgresql_where=access_outbox.c.synced_at.is_(None),
    )

    # Which OpenFGA store and model this instance uses (and the model's hash, to rewrite on change).
    access_state = Table(
        f"{prefix}access_state",
        metadata,
        Column("key", String(40), primary_key=True),
        Column("value", String(255), nullable=False),
        now_col("updated_at"),
    )

    # The channel's message templates as it last described them (webhooks and syncs). The
    # sender checks them before sending a template: send, hold until sendable, or give up.
    templates = Table(
        f"{prefix}templates",
        metadata,
        id_col(),
        Column("channel", String(20), nullable=False),
        Column("account", String(64), nullable=False, server_default=""),
        Column("name", String(512), nullable=False),
        Column("language", String(20), nullable=False),
        Column("external_id", String(64)),
        Column("status", String(30)),  # the channel's words: APPROVED, PENDING, PAUSED, ...
        Column("category", String(30)),
        Column("upcoming_category", String(30)),
        Column("quality", String(20)),
        Column("reason", Text),
        # What it says (from the channel's list): the body with placeholders, the buttons' labels.
        Column("body", Text),
        Column("buttons", JSONB),
        Column("status_at", DateTime(timezone=True)),  # channel time of the status we keep
        now_col("updated_at"),
        UniqueConstraint("channel", "name", "language"),
    )

    # The app's touchpoints (meydan.touchpoints): the defined moments it speaks to people, in
    # each language, written once and sent on any channel. The app's definitions are the
    # source; `Touchpoints.sync` keeps this table equal to them (one place, in the database).
    touchpoints = Table(
        f"{prefix}touchpoints",
        metadata,
        id_col(),
        Column("name", Text, nullable=False),
        Column("language", Text, nullable=False),
        Column("category", Text, nullable=False),  # utility | marketing | authentication
        Column("purpose", Text),  # what it is for, as the app says it
        Column("body", Text, nullable=False),  # with {{named}} placeholders
        Column("buttons", JSONB, nullable=False, server_default="[]"),  # [{key, title}]
        Column("link", JSONB),  # {title, url}: a link button, its url ending in {{suffix}}
        Column("template", Text),  # its WhatsApp template's name (None: free-form only)
        Column("digest", Text, nullable=False),  # of what it says: changes are visible
        now_col("updated_at"),
        UniqueConstraint("name", "language"),
    )

    # Our own addresses (meydan.runtime.endpoints): the numbers we send from, the email
    # addresses people write to, with their health as the channel or a check last reported it.
    endpoints = Table(
        f"{prefix}endpoints",
        metadata,
        id_col(),
        Column("channel", String(20), nullable=False),
        Column("scheme", String(20), nullable=False),  # wa-pnid | mailto | ...
        Column("value", String(320), nullable=False),
        Column("account", String(255)),
        Column("display", String(320)),
        Column("name", String(255)),
        Column("status", String(40)),
        Column("quality", String(20)),
        Column("limit", String(40)),
        Column("details", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
        Column("reported_at", DateTime(timezone=True)),  # source time of what we keep
        now_col("created_at"),
        now_col("updated_at"),
        UniqueConstraint("scheme", "value"),
    )

    # What we're waiting for (meydan.runtime.expect): a durable promise an incoming message
    # completes. pending -> answered | expired | cancelled | undeliverable, once.
    expectations = Table(
        f"{prefix}expectations",
        metadata,
        id_col(),
        Column("kind", String(40), nullable=False),  # the app's name for it: "invite", "rsvp"
        Column("channel", String(20), nullable=False),
        # Who must answer (its owner at answer time); None: anyone may.
        Column("identity_id", UUID(as_uuid=True), ref("identities")),
        Column("key", String(255)),  # the app's key for "the same thing" (on_pending policy)
        # The answer carries the token (a button payload); only its hash is kept.
        Column("token_hash", String(64), nullable=False, unique=True),
        Column("options", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
        Column("data", JSONB, nullable=False, server_default=text("'{}'::jsonb")),  # the app's
        Column("state", String(20), nullable=False, server_default="pending"),
        Column("answer", String(80)),
        Column("answered_by", UUID(as_uuid=True), ref("actors")),
        Column("answered_at", DateTime(timezone=True)),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("turn_id", UUID(as_uuid=True)),  # the message that asked (ask), if any
        Column("created_by", UUID(as_uuid=True), ref("actors")),
        now_col("created_at"),
        now_col("updated_at"),
        Column("closed_at", DateTime(timezone=True)),
        CheckConstraint(_in("state", EXPECTATION_STATES), name="state"),
    )
    Index(
        f"ix_{prefix}expectations_pending_key",
        expectations.c.kind,
        expectations.c.key,
        postgresql_where=expectations.c.state == "pending",
    )
    Index(
        f"ix_{prefix}expectations_pending_due",
        expectations.c.expires_at,
        postgresql_where=expectations.c.state == "pending",
    )

    # The desk (meydan.operator): people on the team working the conversations.
    # How far each reader has read a conversation; unread is what came in after `seen_until`. A
    # reader is a principal as text: a person's actor id, or whom a service read for.
    operator_reads = Table(
        f"{prefix}operator_reads",
        metadata,
        Column("conversation_id", UUID(as_uuid=True), ref("conversations"), primary_key=True),
        Column("reader", String(200), primary_key=True),
        Column("seen_until", DateTime(timezone=True), nullable=False),
    )
    # A conversation someone on the team has taken over: while it holds, the agent does not
    # answer (the messages are still received and recorded). `until` None: until handed back.
    operator_holds = Table(
        f"{prefix}operator_holds",
        metadata,
        Column("conversation_id", UUID(as_uuid=True), ref("conversations"), primary_key=True),
        Column("taken_by", String(200), nullable=False),
        Column("until", DateTime(timezone=True)),
        now_col("at"),
        # Handed off by the agent (meydan.handoff): which of the app's handoffs, and what the
        # person should know. Kept while a person who took it has not written. Null: a takeover.
        Column("handoff", String(60)),
        Column("handoff_note", Text),
    )

    # Notifications (meydan.notify): to the team's own devices, not to the people we talk with.
    # A device that said yes (Web Push). `subscriber` is a principal as text, like a reader.
    notify_subscriptions = Table(
        f"{prefix}notify_subscriptions",
        metadata,
        id_col(),
        Column("subscriber", String(200), nullable=False),
        Column("endpoint", Text, nullable=False, unique=True),  # the push service's URL for it
        Column("p256dh", String(200), nullable=False),  # the device's public key (RFC 8291)
        Column("auth", String(64), nullable=False),  # the shared auth secret (RFC 8291)
        now_col("created_at"),
        Column("last_ok_at", DateTime(timezone=True)),
    )
    Index(f"ix_{prefix}notify_subscriptions_subscriber", notify_subscriptions.c.subscriber)
    # What was said, once; `kind` is the app's word for it (e.g. "new_person").
    notifications = Table(
        f"{prefix}notifications",
        metadata,
        id_col(),
        Column("kind", String(64), nullable=False),
        Column("payload", JSONB, nullable=False),
        now_col("created_at"),
    )
    # One row per device it goes to. A device that is gone (404/410) takes its rows with it.
    notify_deliveries = Table(
        f"{prefix}notify_deliveries",
        metadata,
        Column("notification_id", UUID(as_uuid=True), ref("notifications"), nullable=False),
        Column(
            "subscription_id",
            UUID(as_uuid=True),
            ref("notify_subscriptions", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("status", String(16), nullable=False, server_default="pending"),
        Column("attempts", Integer, nullable=False, server_default="0"),
        now_col("next_at"),
        Column("sent_at", DateTime(timezone=True)),
        Column("last_error", Text),
        PrimaryKeyConstraint("notification_id", "subscription_id"),
        CheckConstraint(_in("status", DELIVERY_STATUSES), name="status"),
    )
    Index(
        f"ix_{prefix}notify_deliveries_due",
        notify_deliveries.c.next_at,
        postgresql_where=notify_deliveries.c.status == "pending",
    )

    # Media we send (meydan.media): one row per file, keyed by its SHA-256, saying which store
    # holds its bytes. `media_blobs` is the Postgres store's; another store keeps them elsewhere.
    media = Table(
        f"{prefix}media",
        metadata,
        Column("key", Text, primary_key=True),  # SHA-256 of the bytes, hex
        Column("mime", Text, nullable=False),
        Column("size", BigInteger, nullable=False),
        Column("store", Text, nullable=False),  # MediaStore.name that holds the bytes
        now_col("created_at"),
    )
    media_blobs = Table(
        f"{prefix}media_blobs",
        metadata,
        Column("key", Text, ForeignKey(f"{prefix}media.key", ondelete="CASCADE"), primary_key=True),
        Column("data", LargeBinary, nullable=False),
    )
    # A channel's own id for a file it was given (WhatsApp: a media id, per sending number, kept
    # 30 days by Meta), so a file goes up once and is sent by id after that.
    media_uploads = Table(
        f"{prefix}media_uploads",
        metadata,
        Column("media_key", Text, ForeignKey(f"{prefix}media.key", ondelete="CASCADE"),
               nullable=False),
        Column("channel", Text, nullable=False),
        Column("from_number", Text, nullable=False),
        Column("channel_media_id", Text, nullable=False),
        now_col("uploaded_at"),
        PrimaryKeyConstraint("media_key", "channel", "from_number"),
    )  # fmt: skip

    # Bridges (meydan.bridge): facts an outside system tells us, stored once before we answer,
    # then handled by a worker. `connection` is the app's name for that system; `event_id` is
    # the sender's id for the event (unique per connection: a repeat is stored once).
    bridge_events = Table(
        f"{prefix}bridge_events",
        metadata,
        id_col(),
        Column("connection", String(64), nullable=False),
        Column("event_id", String(255), nullable=False),
        Column("type", String(120), nullable=False),
        Column("payload", JSONB, nullable=False),  # the whole body as sent
        Column("sent_at", DateTime(timezone=True), nullable=False),  # its signed timestamp
        now_col("received_at"),
        Column("status", String(16), nullable=False, server_default="pending"),
        Column("attempts", Integer, nullable=False, server_default="0"),
        now_col("next_at"),
        Column("handled_at", DateTime(timezone=True)),
        Column("last_error", Text),
        # Said by an external system (meydan.integrations): on trial, it never reaches a handler;
        # and the Meydan App's answer to a question or request, given again to a repeat.
        Column("trial", Boolean, nullable=False, server_default=text("false")),
        Column("answer", JSONB(none_as_null=True)),
        UniqueConstraint("connection", "event_id"),
        CheckConstraint(_in("status", BRIDGE_EVENT_STATUSES), name="status"),
    )
    Index(
        f"ix_{prefix}bridge_events_due",
        bridge_events.c.next_at,
        postgresql_where=bridge_events.c.status == "pending",
    )

    # Connections (meydan.bridge.connections): outside systems linked to the instance, by the
    # app's name for them, and how each proves itself. Secrets are sealed (meydan.vault), never
    # stored in the clear; `fingerprint` shows which one is which without revealing it.
    connections = Table(
        f"{prefix}connections",
        metadata,
        Column("name", String(64), primary_key=True),
        Column("status", String(8), nullable=False, server_default="on"),
        # v2a: the id the sender gave to our endpoint (it is part of what they sign).
        Column("endpoint_id", String(64)),
        Column("note", Text),
        # An integration (meydan.integrations): the message types that may pass, both ways. None: a
        # plain connection, whose events go to the bridge's handlers.
        Column("allow", JSONB(none_as_null=True)),
        Column("trial", Boolean, nullable=False, server_default=text("false")),
        Column("seen_at", DateTime(timezone=True)),  # its last proven request (to about 30 s)
        Column("ended_at", DateTime(timezone=True)),
        Column("ended_by", String(20)),  # meydan_app | external_system
        now_col("created_at"),
        now_col("updated_at"),
        CheckConstraint(_in("status", CONNECTION_STATUSES), name="status"),
    )
    connection_credentials = Table(
        f"{prefix}connection_credentials",
        metadata,
        id_col(),
        Column(
            "connection",
            String(64),
            ForeignKey(f"{prefix}connections.name", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("kind", String(8), nullable=False),
        Column("origin", String(8), nullable=False),
        Column("sealed", Text, nullable=False),
        Column("fingerprint", String(16), nullable=False),
        now_col("valid_from"),
        Column("valid_until", DateTime(timezone=True)),  # None: until retired
        Column("created_by", String(200)),  # a principal as text
        now_col("created_at"),
        CheckConstraint(_in("kind", CREDENTIAL_KINDS), name="kind"),
        CheckConstraint(_in("origin", CREDENTIAL_ORIGINS), name="origin"),
    )
    Index(f"ix_{prefix}connection_credentials_connection", connection_credentials.c.connection)
    # Requests a known connection sent that were refused (bad signature, old timestamp, no type):
    # what the other side needs to see while setting up. No body is kept, only why. Kept 30 days.
    bridge_rejections = Table(
        f"{prefix}bridge_rejections",
        metadata,
        id_col(),
        Column("connection", String(64), nullable=False),
        Column("status", Integer, nullable=False),
        Column("reason", String(200), nullable=False),
        Column("webhook_id", String(255)),
        now_col("at"),
    )
    Index(f"ix_{prefix}bridge_rejections_connection_at", bridge_rejections.c.connection,
          bridge_rejections.c.at)  # fmt: skip
    # What the Meydan App says to an external system, kept until that system reads it (it calls,
    # always). `seq` is its cursor, so one integration's rows must commit in order (Mailbox.put).
    bridge_outgoing = Table(
        f"{prefix}bridge_outgoing",
        metadata,
        Column("seq", BigInteger, Identity(), primary_key=True),
        Column("connection", String(64), nullable=False),
        Column("message_id", String(255), nullable=False),
        Column("type", String(120), nullable=False),
        Column("data", JSONB(none_as_null=True)),  # emptied after a while (Integrations.forget)
        Column("answer", JSONB(none_as_null=True)),
        Column("status", String(16), nullable=False, server_default="waiting"),
        now_col("at"),
        Column("done_at", DateTime(timezone=True)),
        UniqueConstraint("connection", "message_id"),
        CheckConstraint(_in("status", BRIDGE_OUTGOING_STATUSES), name="status"),
    )
    Index(f"ix_{prefix}bridge_outgoing_connection_seq", bridge_outgoing.c.connection,
          bridge_outgoing.c.seq)  # fmt: skip
    # Codes handed to an external system so that it can connect itself: good once, for a while.
    # Only the hash.
    connection_invitations = Table(
        f"{prefix}connection_invitations",
        metadata,
        Column("code_hash", String(64), primary_key=True),
        Column("connection", String(64), nullable=False),
        Column("allow", JSONB, nullable=False),
        Column("trial", Boolean),  # None: as it was before; a new one starts on trial
        Column("replaces", Boolean, nullable=False),
        Column("created_by", String(200)),  # a principal as text
        now_col("created_at"),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("used_at", DateTime(timezone=True)),
    )

    # Facts and their subscribers (meydan.bus, docs/bus.md): a fact is written once where it
    # happened (`emit`, in that transaction); each subscription whose kinds and channel match gets
    # its own delivery row, claimed with SKIP LOCKED, retried with backoff, dead after max_attempts.
    events = Table(
        f"{prefix}events",
        metadata,
        id_col(),
        Column("kind", String(120), nullable=False),  # "message.received", "app.something"
        Column("key", String(255)),  # the producer's idempotency key: one fact per (kind, key)
        Column("subject_id", UUID(as_uuid=True)),  # what it is about (an inbox row, a turn)
        Column("channel", String(20)),  # whose runtime it concerns; None: every channel
        Column("data", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
        now_col("at"),
        UniqueConstraint("kind", "key"),
    )
    Index(f"ix_{prefix}events_at", events.c.at)
    # Who wants which facts: written by each process at start (Events.register), so a fact emitted
    # in one process reaches a subscriber that runs in another. Removed with Events.unsubscribe.
    event_subscriptions = Table(
        f"{prefix}event_subscriptions",
        metadata,
        Column("name", String(120), primary_key=True),
        Column("kinds", ARRAY(String(120)), nullable=False),
        Column("channel", String(20)),  # None: facts of every channel
        Column("delay_s", Float, nullable=False, server_default="0"),  # not before at + delay_s
        Column("max_attempts", Integer, nullable=False, server_default="8"),
        now_col("registered_at"),
    )
    event_deliveries = Table(
        f"{prefix}event_deliveries",
        metadata,
        id_col(),
        Column("event_id", UUID(as_uuid=True), ref("events", ondelete="CASCADE"), nullable=False),
        Column(
            "subscriber",
            String(120),
            ForeignKey(f"{prefix}event_subscriptions.name", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("status", String(16), nullable=False, server_default="pending"),
        Column("attempts", Integer, nullable=False, server_default="0"),
        Column("max_attempts", Integer, nullable=False),
        now_col("next_at"),
        Column("lease_until", DateTime(timezone=True)),
        Column("last_error", Text),
        Column("done_at", DateTime(timezone=True)),
        UniqueConstraint("subscriber", "event_id"),
        CheckConstraint(_in("status", EVENT_DELIVERY_STATUSES), name="status"),
        CheckConstraint("(status IN ('done', 'dead')) = (done_at IS NOT NULL)", name="finished"),
    )
    # Claim: a subscriber's due rows, the time as a key column (fast with many deferred rows).
    Index(
        f"ix_{prefix}event_deliveries_due",
        event_deliveries.c.subscriber,
        event_deliveries.c.next_at,
        postgresql_where=event_deliveries.c.status == "pending",
    )
    Index(
        f"ix_{prefix}event_deliveries_lease",
        event_deliveries.c.lease_until,
        postgresql_where=event_deliveries.c.status == "running",
    )
    Index(
        f"ix_{prefix}event_deliveries_done",
        event_deliveries.c.done_at,
        postgresql_where=event_deliveries.c.done_at.is_not(None),
    )
    Index(f"ix_{prefix}event_deliveries_event", event_deliveries.c.event_id)

    # What went wrong (meydan.problems): one row per problem, named by its kind; the app's policy
    # says who knows. A message that did not reach the person is one (`message_id`).
    problems = Table(
        f"{prefix}problems",
        metadata,
        id_col(),
        now_col("at"),
        Column("kind", String(120), nullable=False),  # "message.not_delivered", "myapp.x"
        Column("source", String(20), nullable=False),
        Column("subject", String(255)),  # what it is about, the app's words: "checkout:<id>"
        Column("conversation_id", UUID(as_uuid=True), ref("conversations")),
        Column("message_id", UUID(as_uuid=True), ref("outbox")),  # our message it is about
        Column("detail", JSONB(none_as_null=True)),  # for the team: a channel's code, a reason
        CheckConstraint(_in("source", PROBLEM_SOURCES), name="source"),
        CheckConstraint("kind ~ '^[a-z][a-z0-9_]*(\\.[a-z][a-z0-9_]*)+$'", name="kind"),
    )
    Index(f"ix_{prefix}problems_conversation", problems.c.conversation_id, problems.c.at)
    Index(f"ix_{prefix}problems_at", problems.c.at)

    # What each table holds (meydan.data): people's tables never leave; only our own words
    # (touchpoints, templates) may cross into a simulation.
    personal = (actors, identities, claims, conversations, participants, inbox, outbox, turns,
                grants, audit, access_outbox, access_state, expectations, operator_reads,
                operator_holds, notify_subscriptions, notifications, media, media_blobs,
                media_uploads, bridge_events, bridge_outgoing, events, problems)  # fmt: skip
    data.classify(personal, data.personal())
    data.classify((sign_ins, sessions, connection_credentials, connection_invitations),
                  data.secret())  # fmt: skip
    data.classify((usage, endpoints, notify_deliveries, connections, bridge_rejections,
                   event_subscriptions, event_deliveries), data.operational())  # fmt: skip
    data.classify((templates, touchpoints), data.catalog(sim=True))

    return RuntimeTables(
        actors=actors,
        identities=identities,
        claims=claims,
        conversations=conversations,
        participants=participants,
        inbox=inbox,
        outbox=outbox,
        turns=turns,
        usage=usage,
        sign_ins=sign_ins,
        sessions=sessions,
        grants=grants,
        audit=audit,
        access_outbox=access_outbox,
        access_state=access_state,
        templates=templates,
        touchpoints=touchpoints,
        endpoints=endpoints,
        expectations=expectations,
        operator_reads=operator_reads,
        operator_holds=operator_holds,
        notify_subscriptions=notify_subscriptions,
        notifications=notifications,
        notify_deliveries=notify_deliveries,
        media=media,
        media_blobs=media_blobs,
        media_uploads=media_uploads,
        bridge_events=bridge_events,
        connections=connections,
        connection_credentials=connection_credentials,
        bridge_rejections=bridge_rejections,
        bridge_outgoing=bridge_outgoing,
        connection_invitations=connection_invitations,
        events=events,
        event_subscriptions=event_subscriptions,
        event_deliveries=event_deliveries,
        problems=problems,
    )

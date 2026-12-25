"""Who is who: identities, claims and settlement; and which conversation a message belongs to.

Model (docs/identity.md): an identity is an immutable address on a channel; an actor (person,
agent, org) owns identities through claims. Claims are append-only evidence: a link is changed by
closing one claim and opening another, never by editing rows, so every decision can be audited
and undone. Messages point to identities, so history never moves when ownership does.

Default settlement policy (what links automatically):
- `first_contact`: an unknown address writes: a new person actor owns it.
- `channel_cooccurrence`: the channel itself asserts, in one signed message, that two addresses
  are the same sender (WhatsApp: phone number and BSUID). Unowned addresses join the owner.
- Nothing else links on its own. If co-occurring addresses already belong to two different
  actors, a `proposed` claim is recorded for the app (or a person) to decide; nothing is merged.

Contacts we start (`plan_contact`: an invite, a reminder to a new number) settle nothing: an
address nobody owns stays unowned until the channel shows whose it is, either in the person's
reply or in a receipt that carries their other address (`corroborate`). So no actor is ever made
on a guess, and there is nothing to merge later.

All functions take the caller's connection and run inside its transaction.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from meydan.channels.base import Address
from meydan.runtime.tables import RuntimeTables
from meydan.wake import wake

log = logging.getLogger("meydan.identity")


@dataclass(frozen=True)
class Routed:
    """Where an inbound message lands."""

    conversation_id: uuid.UUID
    sender_identity_id: uuid.UUID
    actor_id: uuid.UUID  # the sender's owner at the time of the message
    endpoint_identity_id: uuid.UUID
    new_actor: bool = False  # this message is how we met them: no actor owned any address before


@dataclass(frozen=True)
class Planned:
    """Where a contact we start goes, and who it is if that is known already."""

    conversation_id: uuid.UUID
    identity_id: uuid.UUID  # the address we write to
    actor_id: uuid.UUID | None  # its owner now; None until the channel shows whose it is
    endpoint_identity_id: uuid.UUID


def lock(conn: Connection, *addresses: Address) -> None:
    """Serialize settlement per address (two webhooks for a new person must not make two actors).

    Locks are taken in a fixed order to avoid deadlocks; released at commit."""
    for key in sorted({str(a) for a in addresses}):
        conn.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"identity:{key}", 0)))
        )


def resolve(conn: Connection, t: RuntimeTables, address: Address, **attrs: Any) -> uuid.UUID:
    """The identity for an address, created if new. `attrs` (names, usernames) are merged in."""
    i = t.identities
    stmt = pg_insert(i).values(
        scheme=address.scheme, scope=address.scope, value=address.value, attrs=attrs
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[i.c.scheme, i.c.scope, i.c.value],
        set_={"attrs": i.c.attrs.op("||")(stmt.excluded.attrs), "last_seen_at": func.now()},
    ).returning(i.c.id)
    return conn.execute(stmt).scalar_one()


def find(conn: Connection, t: RuntimeTables, address: Address) -> uuid.UUID | None:
    """The identity for an address, if we have seen it (creates nothing)."""
    i = t.identities
    return conn.scalar(
        select(i.c.id).where(
            i.c.scheme == address.scheme, i.c.scope == address.scope, i.c.value == address.value
        )
    )


def owner(conn: Connection, t: RuntimeTables, identity_id: uuid.UUID) -> uuid.UUID | None:
    """The actor that currently owns an identity (its active, open claim), if any."""
    c = t.claims
    return conn.scalar(
        select(c.c.actor_id).where(
            c.c.identity_id == identity_id, c.c.state == "active", c.c.valid_to.is_(None)
        )
    )


def new_actor(
    conn: Connection,
    t: RuntimeTables,
    kind: str,
    name: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> uuid.UUID:
    values: dict[str, Any] = {"kind": kind, "name": name}
    if actor_id:
        values["id"] = actor_id  # apps may reuse an existing id (e.g. a user row's)
    return conn.execute(insert(t.actors).values(values).returning(t.actors.c.id)).scalar_one()


def claim(
    conn: Connection,
    t: RuntimeTables,
    identity_id: uuid.UUID,
    actor_id: uuid.UUID,
    basis: str,
    *,
    state: str = "active",
    evidence: dict[str, Any] | None = None,
    by_actor_id: uuid.UUID | None = None,
    batch_id: uuid.UUID | None = None,
) -> None:
    """Record that an identity belongs (or, `proposed`, may belong) to an actor. An active claim
    also brings the conversations the address had of its own into the actor's (`adopt`)."""
    conn.execute(
        insert(t.claims).values(
            identity_id=identity_id,
            actor_id=actor_id,
            state=state,
            basis=basis,
            evidence=evidence or {},
            by_actor_id=by_actor_id,
            batch_id=batch_id,
        )
    )
    if state == "active":
        adopt(conn, t, identity_id, actor_id)


def adopt(conn: Connection, t: RuntimeTables, identity_id: uuid.UUID, actor_id: uuid.UUID) -> int:
    """An address now known to be the actor's (claimed) may have had a direct conversation of its
    own (a contact we started before we knew whose it was: `plan_contact`). Where the actor
    already has one with the same endpoint and channel, that one takes it in: its messages,
    turns, participants, reads and the team's hold move over and the address's goes away. One
    endpoint and one person: one conversation, as the person sees it in their app. Returns how
    many were merged; each is a domain event `conversation.merged` (subject: the one kept)."""
    cv, p = t.conversations, t.participants
    own = (
        select(cv.c.id, cv.c.channel, cv.c.endpoint_identity_id)
        .join(p, p.c.conversation_id == cv.c.id)
        .where(cv.c.kind == "direct", p.c.identity_id == identity_id, p.c.role == "peer")
    )
    merged = 0
    for source in conn.execute(own).all():
        others = [i for i in identities_of(conn, t, actor_id) if i != identity_id]
        if not others:
            continue
        target = conn.scalar(
            select(cv.c.id)
            .join(p, p.c.conversation_id == cv.c.id)
            .where(
                cv.c.kind == "direct", cv.c.channel == source.channel,
                cv.c.endpoint_identity_id == source.endpoint_identity_id,
                cv.c.id != source.id, p.c.role == "peer", p.c.identity_id.in_(others),
            )
            .order_by(cv.c.id)
            .limit(1)
        )  # fmt: skip
        if target is None:
            continue  # the address's conversation is the actor's now, as it is
        _merge(conn, t, source.id, target)
        merged += 1
    return merged


def identities_of(conn: Connection, t: RuntimeTables, actor_id: uuid.UUID) -> list[uuid.UUID]:
    """The identities an actor owns now (active claims)."""
    c = t.claims
    return list(
        conn.scalars(
            select(c.c.identity_id).where(
                c.c.actor_id == actor_id, c.c.state == "active", c.c.valid_to.is_(None)
            )
        )
    )


def _merge(conn: Connection, t: RuntimeTables, source: uuid.UUID, target: uuid.UUID) -> None:
    p, r, h, cv = t.participants, t.operator_reads, t.operator_holds, t.conversations
    for table in (t.inbox, t.outbox, t.turns):
        conn.execute(update(table).where(table.c.conversation_id == source)
                     .values(conversation_id=target))  # fmt: skip
    for row in conn.execute(select(p.c.identity_id, p.c.role).where(p.c.conversation_id == source)):
        conn.execute(
            pg_insert(p)
            .values(conversation_id=target, identity_id=row.identity_id, role=row.role)
            .on_conflict_do_nothing()
        )
    conn.execute(delete(p).where(p.c.conversation_id == source))
    # what someone on the team had read stays with the one kept; a hold moves if it had none
    conn.execute(delete(r).where(r.c.conversation_id == source))
    in_force = (h.c.until.is_(None)) | (h.c.until > func.now())
    held = conn.scalar(select(h.c.conversation_id).where(h.c.conversation_id == target, in_force))
    if held is None:  # none, or one that ended
        conn.execute(delete(h).where(h.c.conversation_id == target))
        conn.execute(update(h).where(h.c.conversation_id == source).values(conversation_id=target))
    conn.execute(delete(h).where(h.c.conversation_id == source))
    newest = select(cv.c.last_message_at).where(cv.c.id == source).scalar_subquery()
    conn.execute(update(cv).where(cv.c.id == target)
                 .values(last_message_at=func.greatest(cv.c.last_message_at, newest)))  # fmt: skip
    conn.execute(delete(cv).where(cv.c.id == source))
    from meydan.bus import emit  # here: meydan.bus imports the runtime's tables

    wake(conn, "runtime")  # what waited in both waits in one now
    emit(conn, t, "conversation.merged", subject_id=target, data={"from": str(source)})
    log.info("conversation %s merged into %s", source, target)


def settle(
    conn: Connection,
    t: RuntimeTables,
    sender: uuid.UUID,
    also: list[uuid.UUID],
    *,
    evidence: dict[str, Any],
    name: str | None = None,
    kind: str = "person",
) -> uuid.UUID:
    """Apply the default policy to a sender and the addresses the channel says are the same.

    Returns the actor that owns the sender afterwards."""
    owners = {i: owner(conn, t, i) for i in [sender, *also]}
    actor = owners[sender] or next((a for a in owners.values() if a), None)
    created = actor is None
    if actor is None:
        actor = new_actor(conn, t, kind, name)
    for identity, current in owners.items():
        if current == actor:
            continue
        basis = "first_contact" if identity == sender and created else "channel_cooccurrence"
        if current is None:
            claim(conn, t, identity, actor, basis, evidence=evidence)
        else:  # two actors already: record it, don't merge (the app or the person decides)
            _propose_once(conn, t, identity, actor, evidence)
            log.warning("identity conflict: co-occurring addresses belong to two actors")
    return actor


def propose(
    conn: Connection,
    t: RuntimeTables,
    identity: uuid.UUID,
    actor: uuid.UUID,
    basis: str,
    evidence: dict[str, Any],
) -> bool:
    """A `proposed` claim (this identity may be this actor's), once per pair; nothing links until
    the channel proves it (co-occurrence) or someone decides. True when one was recorded."""
    c = t.claims
    exists = conn.scalar(
        select(c.c.id).where(
            c.c.identity_id == identity,
            c.c.actor_id == actor,
            c.c.state == "proposed",
            c.c.valid_to.is_(None),
        )
    )
    if exists:
        return False
    claim(conn, t, identity, actor, basis, state="proposed", evidence=evidence)
    return True


def proposed(conn: Connection, t: RuntimeTables, actor_id: uuid.UUID | None = None) -> list[Any]:
    """Open proposed claims (an address that may be someone's), newest first; one actor's if
    given. Rows: id, identity_id, actor_id, basis, evidence, valid_from."""
    c = t.claims
    q = select(c.c.id, c.c.identity_id, c.c.actor_id, c.c.basis, c.c.evidence, c.c.valid_from)
    q = q.where(c.c.state == "proposed", c.c.valid_to.is_(None))
    if actor_id is not None:
        q = q.where(c.c.actor_id == actor_id)
    return list(conn.execute(q.order_by(c.c.valid_from.desc())))


def decide(
    conn: Connection, t: RuntimeTables, claim_id: uuid.UUID, *, accept: bool, by: uuid.UUID
) -> bool:
    """A person decides a proposed claim: accepted, the address becomes the actor's (an active
    claim, basis `person_confirmed`, by them; its conversations join the actor's: `adopt`);
    dismissed, it is closed. Never when the address belongs to someone else by then (False), and
    once (False the second time)."""
    c = t.claims
    row = conn.execute(
        select(c).where(c.c.id == claim_id, c.c.state == "proposed", c.c.valid_to.is_(None))
        .with_for_update()
    ).first()  # fmt: skip
    if row is None:
        return False
    if accept and owner(conn, t, row.identity_id) not in (None, row.actor_id):
        return False
    conn.execute(
        update(c).where(c.c.id == claim_id)
        .values(valid_to=func.clock_timestamp(),
                end_reason="superseded" if accept else "dismissed")
    )  # fmt: skip
    if accept and owner(conn, t, row.identity_id) is None:
        claim(conn, t, row.identity_id, row.actor_id, "person_confirmed",
              evidence={"proposed": str(claim_id)}, by_actor_id=by)  # fmt: skip
    return True


def _propose_once(
    conn: Connection,
    t: RuntimeTables,
    identity: uuid.UUID,
    actor: uuid.UUID,
    evidence: dict[str, Any],
) -> None:
    propose(conn, t, identity, actor, "channel_cooccurrence", evidence)


def corroborate(
    conn: Connection,
    t: RuntimeTables,
    addresses: list[Address],
    *,
    evidence: dict[str, Any],
) -> uuid.UUID | None:
    """The channel says, in a signed message that is not from the person (a delivery receipt that
    names the recipient's phone number and BSUID), that these addresses are one person.

    Same policy as an inbound message (`channel_cooccurrence`), with one difference: a receipt is
    not a contact, so it creates nobody. If no actor owns any of the addresses, nothing happens;
    the person's first message settles them. Two owners: `proposed`, never merged.
    Returns the owner afterwards, if there is one."""
    if len(addresses) < 2:
        return None
    lock(conn, *addresses)
    found = [find(conn, t, a) for a in addresses]
    if not any(i is not None and owner(conn, t, i) is not None for i in found):
        return None
    ids = [i or resolve(conn, t, a) for i, a in zip(found, addresses, strict=True)]
    return settle(conn, t, ids[0], ids[1:], evidence=evidence)


def endpoint(conn: Connection, t: RuntimeTables, address: Address) -> uuid.UUID:
    """Our side of a conversation (a number, mailbox, agent). Owned by an agent actor, created on
    first sight; apps can name it or claim the endpoint for their own agent actor."""
    identity = resolve(conn, t, address)
    if owner(conn, t, identity) is None:
        claim(conn, t, identity, new_actor(conn, t, "agent"), "endpoint")
    return identity


def direct_conversation(
    conn: Connection,
    t: RuntimeTables,
    channel: str,
    endpoint_id: uuid.UUID,
    actor_id: uuid.UUID,
    identities: list[uuid.UUID],
) -> uuid.UUID:
    """The direct conversation between our endpoint and an actor, created if there is none.

    Found through *any* identity the actor owns, so a person whose address changes (phone hidden,
    BSUID rotated) stays in the same conversation; new identities are added as participants."""
    cv, p, c = t.conversations, t.participants, t.claims
    found = conn.scalar(
        select(cv.c.id)
        .join(p, p.c.conversation_id == cv.c.id)
        .join(
            c,
            (c.c.identity_id == p.c.identity_id) & (c.c.state == "active") & c.c.valid_to.is_(None),
        )
        .where(
            cv.c.kind == "direct",
            cv.c.channel == channel,
            cv.c.endpoint_identity_id == endpoint_id,
            c.c.actor_id == actor_id,
            p.c.role == "peer",
        )
        .order_by(cv.c.id)
        .limit(1)
    )
    if found is None:
        found = conn.execute(
            insert(cv)
            .values(kind="direct", channel=channel, endpoint_identity_id=endpoint_id)
            .returning(cv.c.id)
        ).scalar_one()
        conn.execute(insert(p).values(conversation_id=found, identity_id=endpoint_id, role="self"))
    for identity in identities:
        conn.execute(
            pg_insert(p)
            .values(conversation_id=found, identity_id=identity, role="peer")
            .on_conflict_do_nothing()
        )
    return found


def _address_conversation(
    conn: Connection, t: RuntimeTables, channel: str, endpoint_id: uuid.UUID, identity: uuid.UUID
) -> uuid.UUID:
    """The direct conversation with an address nobody owns yet, created if there is none. Once
    the address is claimed, `direct_conversation` finds it through the claim."""
    cv, p = t.conversations, t.participants
    found = conn.scalar(
        select(cv.c.id)
        .join(p, p.c.conversation_id == cv.c.id)
        .where(
            cv.c.kind == "direct",
            cv.c.channel == channel,
            cv.c.endpoint_identity_id == endpoint_id,
            p.c.identity_id == identity,
            p.c.role == "peer",
        )
        .order_by(cv.c.id)
        .limit(1)
    )
    if found is None:
        found = conn.execute(
            insert(cv)
            .values(kind="direct", channel=channel, endpoint_identity_id=endpoint_id)
            .returning(cv.c.id)
        ).scalar_one()
        conn.execute(insert(p).values(conversation_id=found, identity_id=endpoint_id, role="self"))
        conn.execute(insert(p).values(conversation_id=found, identity_id=identity, role="peer"))
    return found


def plan_contact(
    conn: Connection,
    t: RuntimeTables,
    *,
    channel: str,
    to: Address,
    address: Address,
    name: str | None = None,
    attrs: dict[str, Any] | None = None,
) -> Planned:
    """A conversation we start with an address (an invite, a reminder to a new number).

    Settles nothing. A known address gets its owner's conversation; an unknown one stays unowned
    and gets a conversation of its own, adopted by whoever the channel later shows it belongs to.
    `to` is our endpoint; `name` (how we call them) is kept on the identity, not on an actor."""
    lock(conn, address)
    endpoint_id = endpoint(conn, t, to)
    identity_attrs = {k: v for k, v in {"name": name, **(attrs or {})}.items() if v}
    identity_id = resolve(conn, t, address, **identity_attrs)
    actor = owner(conn, t, identity_id)
    if actor is None:
        conversation = _address_conversation(conn, t, channel, endpoint_id, identity_id)
    else:
        conversation = direct_conversation(conn, t, channel, endpoint_id, actor, [identity_id])
    return Planned(conversation, identity_id, actor, endpoint_id)


def route(
    conn: Connection,
    t: RuntimeTables,
    *,
    channel: str,
    to: Address,
    sender: Address,
    also: tuple[Address, ...] = (),
    name: str | None = None,
    attrs: dict[str, Any] | None = None,
    evidence: dict[str, Any] | None = None,
) -> Routed:
    """Resolve, settle and find the conversation for one inbound message. Contacts we start go
    through `plan_contact` instead (it settles nothing)."""
    lock(conn, sender, *also)
    endpoint_id = endpoint(conn, t, to)
    sender_attrs = {k: v for k, v in {"name": name, **(attrs or {})}.items() if v}
    sender_id = resolve(conn, t, sender, **sender_attrs)
    also_ids = [resolve(conn, t, a, **sender_attrs) for a in also if a != sender]
    known = any(owner(conn, t, i) for i in [sender_id, *also_ids])
    actor = settle(conn, t, sender_id, also_ids, evidence=evidence or {}, name=name)
    if name:
        conn.execute(
            update(t.actors)
            .where(t.actors.c.id == actor, t.actors.c.name.is_(None))
            .values(name=name, updated_at=func.now())
        )
    conversation = direct_conversation(conn, t, channel, endpoint_id, actor, [sender_id, *also_ids])
    return Routed(conversation, sender_id, actor, endpoint_id, new_actor=not known)

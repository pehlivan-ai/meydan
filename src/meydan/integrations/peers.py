"""Layer 1, who: the external systems a Meydan App is integrated with. Inviting, pairing, what each
may say and hear, proof of who is calling, going live, cancelling. It knows nothing of messages.

An integration is a connection (meydan.bridge.connections) with an `allow` list: the same row, the
same sealed credentials, the same on and off.
"""

import hashlib
import secrets
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, Row, exists, func, insert, or_, select, update

from meydan.bridge import RejectedError, connections, public_key, verify
from meydan.integrations.errors import NotConnectedError, RefusedError
from meydan.runtime.tables import INBOUND_CREDENTIAL_KINDS, RuntimeTables

if TYPE_CHECKING:
    from meydan.vault import Keyring

GONE = "no such integration, or it was cancelled"
SEEN_EVERY = timedelta(seconds=30)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Peers:
    def __init__(self, engine: Engine, t: RuntimeTables, keyring: "Keyring"):
        self.engine, self.t, self.keyring = engine, t, keyring

    def invite(
        self, conn: Connection, name: str, *, allow: Iterable[str], trial: bool | None,
        replaces: bool, ttl: timedelta, by: str | None,
    ) -> str:  # fmt: skip
        if not 1 <= len(name) <= 64 or not name.isprintable() or "/" in name:
            raise ValueError("an integration's name is 1 to 64 printable characters, no '/'")
        code = secrets.token_urlsafe(24)
        conn.execute(
            insert(self.t.connection_invitations).values(
                code_hash=_hash(code), connection=name, allow=sorted(allow), trial=trial,
                replaces=replaces, created_by=by, expires_at=func.now() + ttl,
            )
        )  # fmt: skip
        return code

    def _open(self, code: str) -> tuple[Any, ...]:
        i = self.t.connection_invitations
        return i.c.code_hash == _hash(code), i.c.used_at.is_(None), i.c.expires_at > func.now()

    def invitation(self, conn: Connection, code: str) -> Row | None:
        """An open invitation, looked at without using it."""
        return conn.execute(select(self.t.connection_invitations).where(*self._open(code))).first()

    def pair(self, conn: Connection, code: str, key: str | None) -> Row:
        i, c, cc = self.t.connection_invitations, self.t.connections, self.t.connection_credentials
        inv = conn.execute(
            update(i).where(*self._open(code)).values(used_at=func.now()).returning(i)
        ).first()
        if inv is None:
            raise RefusedError("this invitation is unknown, used or too old: ask for a new one")
        if not key:
            raise RefusedError("key: send your ed25519 public key (whpk_ + base64 of 32 bytes)")
        try:
            public_key(key)
        except ValueError as e:
            raise RefusedError(f"key: {e}") from None
        connections.ensure(conn, self.t, inv.connection)  # and holds the row from here on
        old = conn.execute(select(c).where(c.c.name == inv.connection).with_for_update()).one()
        live = (
            cc.c.connection == inv.connection,
            cc.c.kind.in_(INBOUND_CREDENTIAL_KINDS),
            or_(cc.c.valid_until.is_(None), cc.c.valid_until > func.now()),
        )
        if not inv.replaces and conn.scalar(select(exists().where(*live))):
            raise RefusedError("already connected: cancel first, or ask for a replacing invitation")
        conn.execute(update(cc).where(*live).values(valid_until=func.now()))
        # Unless the invitation says, a system that was known comes back as it was: a live business
        # that pairs again must not have real messages taken as a trial.
        trial = (old.trial if old.allow is not None else True) if inv.trial is None else inv.trial
        row = conn.execute(
            update(c)
            .where(c.c.name == inv.connection)
            .values(
                status="on", endpoint_id=str(uuid.uuid4()), allow=inv.allow, trial=trial,
                ended_at=None, ended_by=None, seen_at=func.now(), updated_at=func.now(),
            )
            .returning(c)
        ).one()  # fmt: skip
        connections.add_public_key(
            conn, self.t, self.keyring, inv.connection, key, by=f"invitation:{inv.code_hash[:12]}"
        )
        return row

    def change(self, conn: Connection, name: str, **values: Any) -> None:
        """Change one that hasn't ended: `allow`, `trial`, or its end."""
        c = self.t.connections
        if not conn.execute(
            update(c)
            .where(c.c.name == name, c.c.allow.is_not(None), c.c.ended_at.is_(None))
            .values(updated_at=func.now(), **values)
        ).rowcount:
            raise NotConnectedError(GONE)

    def end(self, conn: Connection, name: str, by: str) -> None:
        self.change(conn, name, status="off", ended_at=func.now(), ended_by=by)
        cc = self.t.connection_credentials
        conn.execute(
            update(cc)
            .where(
                cc.c.connection == name,
                or_(cc.c.valid_until.is_(None), cc.c.valid_until > func.now()),
            )
            .values(valid_until=func.now())
        )

    def hold(self, conn: Connection, name: str) -> Row:
        """One that is on, held until the transaction ends: a cancel waits, or is waited for."""
        c = self.t.connections
        row = conn.execute(
            select(c).where(c.c.name == name, c.c.allow.is_not(None)).with_for_update()
        ).first()
        if row is None or row.ended_at is not None:
            raise NotConnectedError(GONE)
        if row.status != "on":
            raise NotConnectedError("this integration is switched off")
        return row

    def who(self, head: Mapping[str, str], body: bytes, path: str) -> str:
        """Whose request this is. The headers' names are lower case. A signature covers
        `<integration>/<path>` as its endpoint id: signed for one place, worth nothing at
        another."""
        c = self.t.connections
        given = head.get("x-integration", "")
        if not given:
            raise NotConnectedError("say who you are: x-integration, and a signature")
        with self.engine.begin() as conn:
            name = conn.scalar(
                select(c.c.name).where(c.c.endpoint_id == given[:64], c.c.allow.is_not(None))
            )
            creds = name and connections.credentials(conn, self.t, self.keyring, name)
        if not creds:
            raise NotConnectedError(GONE)
        try:
            verify(replace(creds, secrets=(), endpoint_id=f"{given}/{path}"), head, body)
        except RejectedError as e:
            self.note(name, path, e.reason, 401)
            raise NotConnectedError(e.reason) from None
        with self.engine.begin() as conn:  # never waits for whoever holds the row
            stale = or_(c.c.seen_at.is_(None), c.c.seen_at < func.now() - SEEN_EVERY)
            free = (
                select(c.c.name)
                .where(c.c.name == name, stale)
                .with_for_update(skip_locked=True)
                .scalar_subquery()
            )
            conn.execute(update(c).where(c.c.name == free).values(seen_at=func.now()))
        return name

    def note(self, name: str, what: str, why: str, status: int = 400) -> None:
        """Keep a refusal: what its developer most needs to see while connecting."""
        with self.engine.begin() as conn:
            conn.execute(
                insert(self.t.bridge_rejections).values(
                    connection=name, status=status, reason=f"{what[:120]}: {why}"[:200]
                )
            )

    def refused(self, conn: Connection, name: str) -> int:
        """How many of its requests were refused in the last day."""
        r = self.t.bridge_rejections
        day = func.now() - timedelta(days=1)
        return conn.scalar(select(func.count()).where(r.c.connection == name, r.c.at > day))

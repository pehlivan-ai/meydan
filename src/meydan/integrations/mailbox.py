"""Layer 2, carrying: messages both ways. Each is kept once, in order, until it is dealt with. It
reads neither what a message means nor whether it is allowed.

What the external system says is a bridge event (the bridge's worker handles it, tries again,
gives up). What the Meydan App says waits in `bridge_outgoing` until the system comes and reads.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import Connection, Row, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from meydan import live
from meydan.runtime.tables import RuntimeTables

WAKE = "integrations.mailbox"  # heard by a read that waits


class Mailbox:
    def __init__(self, t: RuntimeTables):
        self.i, self.o = t.bridge_events, t.bridge_outgoing

    # --- external system to Meydan App ---

    def take(self, conn: Connection, name: str, id: str, **values) -> uuid.UUID | None:
        """Keep what the system said; None when this id is already here."""
        i = self.i
        return conn.scalar(
            pg_insert(i)
            .values(connection=name, event_id=id, **values)
            .on_conflict_do_nothing(index_elements=[i.c.connection, i.c.event_id])
            .returning(i.c.id)
        )

    def taken(self, conn: Connection, name: str, id: str) -> Row:
        i = self.i
        return conn.execute(select(i).where(i.c.connection == name, i.c.event_id == id)).one()

    def kept(self, conn: Connection, id: uuid.UUID) -> Row | None:
        return conn.execute(select(self.i).where(self.i.c.id == id)).first()

    def answered(self, conn: Connection, id: uuid.UUID, answer: dict) -> None:
        conn.execute(update(self.i).where(self.i.c.id == id).values(answer=answer))

    # --- Meydan App to external system ---

    def put(self, conn: Connection, name: str, id: str, **values) -> None:
        """Keep what the Meydan App says, once. Hold the integration first: otherwise a later
        number could commit before an earlier one, a reader would move past it, and the earlier one
        would never be seen."""
        o = self.o
        new = conn.scalar(
            pg_insert(o)
            .values(connection=name, message_id=id, **values)
            .on_conflict_do_nothing(index_elements=[o.c.connection, o.c.message_id])
            .returning(o.c.seq)
        )
        if new is not None:
            live.publish(conn, WAKE, key=name)

    def said(self, conn: Connection, name: str, id: str) -> Row | None:
        o = self.o
        return conn.execute(select(o).where(o.c.connection == name, o.c.message_id == id)).first()

    def close(self, conn: Connection, seq: int, answer: dict) -> None:
        conn.execute(
            update(self.o)
            .where(self.o.c.seq == seq)
            .values(status="answered", answer=answer, done_at=func.now())
        )

    def last(self, conn: Connection, name: str) -> int:
        o = self.o
        return conn.scalar(
            select(func.coalesce(func.max(o.c.seq), 0)).where(o.c.connection == name)
        )

    def start(self, conn: Connection, name: str) -> int:
        """Where someone who just paired begins: at the first message nobody read."""
        o = self.o
        first = conn.scalar(
            select(func.min(o.c.seq)).where(o.c.connection == name, o.c.status == "waiting")
        )
        return self.last(conn, name) if first is None else first - 1

    def after(self, conn: Connection, name: str, seq: int, limit: int) -> tuple[list[Row], bool]:
        """What the Meydan App said after `seq`, and whether there is more. Coming back from `seq`
        says the system has everything up to it."""
        o = self.o
        conn.execute(
            update(o)
            .where(o.c.connection == name, o.c.seq <= seq, o.c.status == "waiting")
            .values(status="read", done_at=func.now())
        )
        rows = conn.execute(
            select(o)
            .where(o.c.connection == name, o.c.seq > seq)
            .order_by(o.c.seq)
            .limit(limit + 1)
        ).all()
        return list(rows[:limit]), len(rows) > limit

    # --- both ---

    def drop(self, conn: Connection, name: str) -> None:
        """Whatever still waits, either way, goes no further. One that a worker has in
        hand is left to it: it waits for the integration, and then sees that it ended."""
        i, o = self.i, self.o
        idle = (
            select(i.c.id)
            .where(i.c.connection == name, i.c.status == "pending")
            .with_for_update(skip_locked=True)
        )
        conn.execute(
            update(i)
            .where(i.c.id.in_(idle))
            .values(status="dead", last_error="cancelled", handled_at=func.now())
        )
        conn.execute(
            update(o)
            .where(o.c.connection == name, o.c.status == "waiting")
            .values(status="dropped", done_at=func.now())
        )
        live.publish(conn, WAKE, key=name)

    def forget(self, conn: Connection, names: list[str], keep: timedelta) -> int:
        """Empty what these integrations' finished messages said. Ids stay: a repeat is known."""
        i, o = self.i, self.o
        before = func.now() - keep
        n = conn.execute(
            update(i)
            .where(
                i.c.connection.in_(names),
                i.c.received_at < before,
                i.c.status != "pending",
                i.c.payload.has_key("data"),
                ~i.c.payload.has_key("timestamp"),  # a plain bridge event of the same name: kept
            )
            .values(payload=i.c.payload.op("-")("data"), answer=None)
        ).rowcount
        return (
            n
            + conn.execute(
                update(o)
                .where(o.c.connection.in_(names), o.c.at < before, o.c.data.is_not(None))
                .values(data=None, answer=None)
            ).rowcount
        )

    def waiting(self, conn: Connection, name: str) -> dict[str, tuple[int, datetime | None]]:
        """How many wait at each side, and since when; and how many were given up lately."""
        i, o = self.i, self.o
        day = func.now() - timedelta(days=1)

        def count(col, *where):
            return tuple(conn.execute(select(func.count(), func.min(col)).where(*where)).one())

        return {
            "to_handle": count(i.c.received_at, i.c.connection == name, i.c.status == "pending"),
            "unread": count(o.c.at, o.c.connection == name, o.c.status == "waiting"),
            "dead": count(i.c.handled_at, i.c.connection == name, i.c.status == "dead",
                          i.c.handled_at > day),
        }  # fmt: skip

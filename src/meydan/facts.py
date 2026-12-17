"""Facts: what an app's agent knows and says, kept as data the team edits (docs/facts.md).
Experimental and optional: nothing in meydan's core uses it; an app adds its tables
(`define_tables`) and builds `Facts` if it wants.

A **fact** is something people ask that is not a column the app's code works with: who a class
is for, what happens at a trial, what to say when the price is asked. The app's code acts on data
(dates, prices, capacity); the model says facts, in its own short words. One fact is about a
**subject** (the app's reference: "club:main", "class:pilates", "event:42"), has a **topic** (a
short name the model reads as what it is about), what it **says**, and optionally **when** the
agent brings it up unasked ("when they say they never did it"); without one, only when asked.

Facts are edited by people, not deployed: `put` and `remove` keep one live row per (subject,
topic) and append every change to the versions (who, when, what it said), so a wrong word can be
found and its day known. The routes (`routes`) let a team's screen do the same behind a scope.

    facts = Facts(tables, define_tables(metadata))
    facts.put(conn, "class:pilates", "level", "Beginners welcome.", by=manager)
    facts.of(conn, ["club:main", "class:pilates"])   # what the agent reads, in order
"""

import re
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Connection,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    case,
    delete,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert

from meydan import data
from meydan.ids import uuid7
from meydan.runtime.tables import RuntimeTables

SUBJECT = re.compile(r"^[a-z][a-z0-9_]*:\S{1,200}$")  # the app's reference: "kind:key"
MAX_TOPIC, MAX_SAYS, MAX_WHEN = 80, 2000, 500


class Fact(BaseModel):
    """One thing the agent knows, as the agent reads it."""

    subject: str = Field(description="What it is about, the app's reference (e.g. class:pilates).")
    topic: str = Field(description="A short name for what it answers.")
    says: str = Field(description="Say this, in your own short words, when it is asked about.")
    say_when: str | None = Field(
        default=None,
        description="Bring it up without being asked only when this happens; empty: only when "
        "they ask about its topic.",
    )


class Version(BaseModel):
    """One change of a fact: what it said from `at`, and who changed it (None: no person, e.g.
    a seed). `removed`: it was taken away then."""

    subject: str
    topic: str
    says: str | None
    say_when: str | None
    position: int
    removed: bool
    by: uuid.UUID | None
    at: datetime


class FactError(ValueError):
    """Why a fact can't be kept: subject, topic, says, say_when (empty or too long)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason, self.detail = reason, detail


def define_tables(metadata: MetaData, *, prefix: str = "meydan_") -> tuple[Table, Table]:
    """The facts and their versions, on the app's metadata."""
    actors = f"{prefix}actors.id"
    facts = Table(
        f"{prefix}facts",
        metadata,
        Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7),
        Column("subject", Text, nullable=False),
        Column("topic", Text, nullable=False),
        Column("says", Text, nullable=False),
        Column("say_when", Text),
        Column("position", Integer, nullable=False, server_default="0"),
        Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        Column("updated_by", UUID(as_uuid=True), ForeignKey(actors)),
        UniqueConstraint("subject", "topic"),
        CheckConstraint(f"length(topic) BETWEEN 1 AND {MAX_TOPIC}", name="topic"),
        CheckConstraint(f"length(says) BETWEEN 1 AND {MAX_SAYS}", name="says"),
    )
    versions = Table(
        f"{prefix}fact_versions",
        metadata,
        Column("id", UUID(as_uuid=True), primary_key=True, default=uuid7),
        Column("subject", Text, nullable=False),
        Column("topic", Text, nullable=False),
        Column("says", Text),  # None when removed
        Column("say_when", Text),
        Column("position", Integer, nullable=False, server_default="0"),
        Column("removed", Boolean, nullable=False, server_default="false"),
        Column("by", UUID(as_uuid=True), ForeignKey(actors)),
        Column("at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    )
    Index(f"ix_{prefix}fact_versions_topic", versions.c.subject, versions.c.topic, versions.c.at)
    # What a business says to everyone: no person in it, safe to copy into a simulation.
    data.mark(facts, data.catalog(sim=True))
    data.mark(versions, data.catalog(sim=True))
    return facts, versions


def _clean(subject: str, topic: str, says: str | None, say_when: str | None):
    subject, topic = subject.strip(), " ".join(topic.split())
    if not SUBJECT.match(subject):
        raise FactError("subject", "the app's reference, kind:key (e.g. class:pilates)")
    if not 1 <= len(topic) <= MAX_TOPIC:
        raise FactError("topic", f"1 to {MAX_TOPIC} characters")
    if says is not None:
        says = says.strip()
        if not 1 <= len(says) <= MAX_SAYS:
            raise FactError("says", f"1 to {MAX_SAYS} characters")
    when = (say_when or "").strip() or None
    if when is not None and len(when) > MAX_WHEN:
        raise FactError("say_when", f"at most {MAX_WHEN} characters")
    return subject, topic, says, when


class Facts:
    """An app's facts. Built once (composition root)."""

    def __init__(self, tables: RuntimeTables, facts: tuple[Table, Table]):
        self.t = tables
        self.facts, self.versions = facts

    def put(
        self,
        conn: Connection,
        subject: str,
        topic: str,
        says: str,
        *,
        say_when: str | None = None,
        position: int = 0,
        by: uuid.UUID | None = None,
    ) -> bool:
        """Keep what it says now; True when anything changed (then a version and, with `by`, an
        audit row are written). Saying the same again writes nothing."""
        subject, topic, says, when = _clean(subject, topic, says, say_when)
        f = self.facts
        now = conn.execute(
            select(f.c.says, f.c.say_when, f.c.position)
            .where(f.c.subject == subject, f.c.topic == topic)
        ).first()  # fmt: skip
        if now is not None and tuple(now) == (says, when, position):
            return False
        values = dict(says=says, say_when=when, position=position, updated_by=by,
                      updated_at=func.now())  # fmt: skip
        conn.execute(
            pg_insert(f).values(id=uuid7(), subject=subject, topic=topic, **values)
            .on_conflict_do_update(index_elements=[f.c.subject, f.c.topic], set_=values)
        )  # fmt: skip
        self._version(conn, subject, topic, says, when, position, False, by)
        return True

    def remove(self, conn: Connection, subject: str, topic: str, *,
               by: uuid.UUID | None = None) -> bool:  # fmt: skip
        """Take it away; True when it was there. Its versions stay."""
        subject, topic, _, _ = _clean(subject, topic, None, None)
        f = self.facts
        gone = conn.execute(
            delete(f).where(f.c.subject == subject, f.c.topic == topic).returning(f.c.position)
        ).first()  # fmt: skip
        if gone is None:
            return False
        self._version(conn, subject, topic, None, None, gone.position, True, by)
        return True

    def of(self, conn: Connection, subjects: Sequence[str]) -> list[Fact]:
        """The facts of these subjects, in the order the subjects are given, then by position
        and topic: what an agent reads (the app picks the subjects a turn is about)."""
        if not subjects:
            return []
        f, order = self.facts, {s: i for i, s in enumerate(subjects)}
        rows = conn.execute(
            select(f.c.subject, f.c.topic, f.c.says, f.c.say_when)
            .where(f.c.subject.in_(list(order)))
            .order_by(case(order, value=f.c.subject), f.c.position, f.c.topic)
        ).all()  # fmt: skip
        return [Fact(subject=r.subject, topic=r.topic, says=r.says, say_when=r.say_when)
                for r in rows]  # fmt: skip

    def subjects(self, conn: Connection) -> list[str]:
        """Every subject that has a fact now."""
        f = self.facts
        return list(conn.scalars(select(f.c.subject).distinct().order_by(f.c.subject)))

    def history(self, conn: Connection, subject: str, topic: str | None = None) -> list[Version]:
        """Every change of a subject's facts (or one topic's), newest first."""
        v = self.versions
        q = select(v).where(v.c.subject == subject)
        if topic is not None:
            q = q.where(v.c.topic == topic)
        rows = conn.execute(q.order_by(v.c.at.desc(), v.c.id.desc())).all()
        return [Version(subject=r.subject, topic=r.topic, says=r.says, say_when=r.say_when,
                        position=r.position, removed=r.removed, by=r.by, at=r.at)
                for r in rows]  # fmt: skip

    def _version(self, conn, subject, topic, says, when, position, removed, by) -> None:
        conn.execute(insert(self.versions).values(
            id=uuid7(), subject=subject, topic=topic, says=says, say_when=when,
            position=position, removed=removed, by=by,
        ))  # fmt: skip
        if by is not None:  # a person changed what the agent says: in the audit trail too
            action = ("fact:remove:" if removed else "fact:put:") + f"{subject}/{topic}"
            conn.execute(insert(self.t.audit).values(actor_id=by, action=action[:60]))


def routes(facts: Facts, engine: Any, auth: Any, *, read: str = "facts:read",
           write: str = "facts:write") -> Any:  # fmt: skip
    """A team's screen for the facts (FastAPI, meydan[api]): list, history, put and remove, the
    reader holding `read`, a writer `write`. Changes carry the signed-in person (audited)."""
    from typing import Annotated

    from fastapi import APIRouter, Depends, HTTPException, status

    from meydan.auth.core import Principal

    reader, writer = auth.require(read), auth.require(read, write)
    router = APIRouter()

    class FactIn(BaseModel):
        says: str = Field(min_length=1, max_length=MAX_SAYS)
        say_when: str | None = Field(default=None, max_length=MAX_WHEN)
        position: int = 0

    def refused(e: FactError) -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e))

    @router.get("")
    def listing(person: Annotated[Principal, Depends(reader)], subject: str | None = None
                ) -> list[Fact]:  # fmt: skip
        with engine.connect() as conn:
            return facts.of(conn, [subject] if subject else facts.subjects(conn))

    @router.get("/{subject}/history")
    def history(person: Annotated[Principal, Depends(reader)], subject: str,
                topic: str | None = None) -> list[Version]:  # fmt: skip
        with engine.connect() as conn:
            return facts.history(conn, subject, topic)

    @router.put("/{subject}/{topic}", status_code=status.HTTP_204_NO_CONTENT)
    def put(person: Annotated[Principal, Depends(writer)], subject: str, topic: str,
            fact: FactIn) -> None:  # fmt: skip
        try:
            with engine.begin() as conn:
                facts.put(conn, subject, topic, fact.says, say_when=fact.say_when,
                          position=fact.position, by=person.actor_id)  # fmt: skip
        except FactError as e:
            raise refused(e) from None

    @router.delete("/{subject}/{topic}", status_code=status.HTTP_204_NO_CONTENT)
    def remove(person: Annotated[Principal, Depends(writer)], subject: str, topic: str) -> None:
        try:
            with engine.begin() as conn:
                if not facts.remove(conn, subject, topic, by=person.actor_id):
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "No such fact.")
        except FactError as e:
            raise refused(e) from None

    return router


__all__ = ["Fact", "FactError", "Facts", "Version", "define_tables", "routes"]

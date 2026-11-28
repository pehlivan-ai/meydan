"""meydan.events: organized events, their crew (the people who run them) and their roles.

A real Postgres; no OpenFGA needed (assignments are data first, OpenFGA follows through the
access outbox). The app's kind here is a concert. Test data is fake: a public repository.
"""

import uuid

import pytest
from sqlalchemy import insert, select

from meydan.events import EventError, Events, Kind, Role

CONCERT = Kind("demo.concert", "concert", (Role("organizer", "Organizer"),
                                           Role("stage_manager", "Stage manager")))  # fmt: skip


def actor(c, t):
    return c.execute(insert(t.actors).values(kind="person").returning(t.actors.c.id)).scalar()


def test_the_crew_holds_roles_listed_by_seniority_and_taken_back(db):
    engine, t = db
    events = Events(t, [CONCERT])
    show = uuid.uuid4()
    with engine.begin() as c:
        owner, ana, ben = actor(c, t), actor(c, t), actor(c, t)
        assert events.assign_role(c, "demo.concert", show, ben, "stage_manager", by=owner)
        assert events.assign_role(c, "demo.concert", show, ana, "stage_manager", by=owner)
        assert events.assign_role(c, "demo.concert", show, ana, "organizer", by=owner)
        assert not events.assign_role(c, "demo.concert", show, ana, "organizer", by=owner)
        crew = events.crew(c, "demo.concert", show)
        assert [(m.actor_id, [a.role.name for a in m.roles]) for m in crew] == [
            (ana, ["organizer", "stage_manager"]), (ben, ["stage_manager"]),
        ]  # fmt: skip
        assert crew[0].has("organizer") and crew[0].roles[0].granted_by == owner
        assert crew[0].roles[0].role.label == "Organizer"
        assert sorted(r.name for _, r in events.events_of(c, "demo.concert", ana)) == [
            "organizer", "stage_manager",
        ]  # fmt: skip
        assert events.ref("demo.concert", show) == f"concert:{show}"
        outbox = c.execute(select(t.access_outbox.c.op, t.access_outbox.c.object)).all()
        assert ("write", f"concert:{show}") in [tuple(r) for r in outbox]  # OpenFGA follows

        assert events.remove_role(c, "demo.concert", show, ben, "stage_manager", by=owner)
        assert not events.remove_role(c, "demo.concert", show, ben, "stage_manager", by=owner)
        assert [m.actor_id for m in events.crew(c, "demo.concert", show)] == [ana]  # ben left
        actions = c.scalars(select(t.audit.c.action).where(t.audit.c.actor_id == owner)).all()
        assert "event:role:assigned:organizer" in actions
        assert "event:role:removed:stage_manager" in actions
        facts = c.scalars(select(t.events.c.kind)).all()
        assert facts.count("event.role.assigned") == 3 and "event.role.removed" in facts

        with pytest.raises(EventError) as role:
            events.assign_role(c, "demo.concert", show, ben, "drummer", by=owner)
        with pytest.raises(EventError) as kind:
            events.crew(c, "demo.festival", show)
    assert (role.value.reason, kind.value.reason) == ("unknown_role", "unknown_kind")

"""Reading a conversation, or the list of them, never reads every message there is.

Checked on the plans of the queries meydan really sends, not on how long they take."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import T0, FakeChannel, msg, receive, runtime
from sqlalchemy import event, func, select, text, update

from meydan import operator
from meydan.auth import Principal
from meydan.channels.base import Outbound
from meydan.observe import query
from meydan.runtime import identity
from meydan.runtime.conversation import transcript
from meydan.runtime.reach import reach_many

CONVERSATIONS, MESSAGES = 400, 20_000  # each way
MESSAGE_TABLES = {"meydan_inbox", "meydan_outbox", "meydan_turns"}

FILL = f"""
CREATE TEMP TABLE w AS SELECT n, gen_random_uuid() cv, gen_random_uuid() i, gen_random_uuid() a
  FROM generate_series(1, {CONVERSATIONS}) n;
CREATE TEMP TABLE s AS SELECT k, 1 + mod(k, {CONVERSATIONS}) n,
  now() - ({MESSAGES} - k) * interval '1 minute' AS t FROM generate_series(1, {MESSAGES}) k;
INSERT INTO meydan_identities (id, scheme, value) VALUES (gen_random_uuid(), 'wa-pnid', '222');
INSERT INTO meydan_identities (id, scheme, value) SELECT i, 'tel', '+1555' || n FROM w;
INSERT INTO meydan_actors (id, kind, name) SELECT a, 'person', 'Person ' || n FROM w;
INSERT INTO meydan_claims (id, identity_id, actor_id, state, basis)
  SELECT gen_random_uuid(), i, a, 'active', 'first_contact' FROM w;
INSERT INTO meydan_conversations (id, channel, endpoint_identity_id, last_message_at)
  SELECT cv, 'whatsapp', (SELECT id FROM meydan_identities WHERE value = '222'),
    (SELECT max(t) FROM s WHERE s.n = w.n) FROM w;
INSERT INTO meydan_participants (conversation_id, identity_id) SELECT cv, i FROM w;
INSERT INTO meydan_inbox (id, channel, message_id, conversation_id, sender_identity_id, "to",
    sender, kind, text, sent_at, received_at, processed_at)
  SELECT gen_random_uuid(), 'whatsapp', 'm' || k, cv, i, '222', '+1555' || n, 'text', 'hello',
    t, t, t FROM s JOIN w USING (n);
INSERT INTO meydan_outbox (id, channel, conversation_id, recipient_identity_id, from_number, "to",
    message, author, status, created_at)
  SELECT gen_random_uuid(), 'whatsapp', cv, i, '222', '+1555' || n,
    '{{"kind": "text", "text": "hi"}}', 'agent', 'read', t FROM s JOIN w USING (n);
INSERT INTO meydan_turns (id, conversation_id, channel, started_at, finished_at, status)
  SELECT gen_random_uuid(), cv, 'whatsapp', t, t, 'replied' FROM s JOIN w USING (n);
"""


def everyone(conn, t) -> Principal:
    """Someone who reads everybody's conversations."""
    scopes = frozenset({"conversations:read:all", "messages:read", "ops"})
    actor = conn.scalar(select(t.actors.c.id).limit(1))
    return Principal(actor, uuid.uuid4(), "ops", scopes)


@pytest.fixture
def many(db):
    engine, t = db
    with engine.begin() as c:
        for statement in FILL.split(";\n"):
            if statement.strip():
                c.exec_driver_sql(statement)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        for table in t.__dataclass_fields__:
            c.exec_driver_sql(f"ANALYZE {getattr(t, table).name}")
    return engine, t


def whole_tables(engine, read) -> set[str]:
    """The message tables that the queries `read(conn)` sends go through from end to end."""
    sent = []

    def seen(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            sent.append((statement, parameters))

    with engine.connect() as c:
        event.listen(c, "before_cursor_execute", seen)
        read(c)
        event.remove(c, "before_cursor_execute", seen)
        found = set()
        for statement, parameters in sent:
            plan = c.exec_driver_sql("EXPLAIN (FORMAT JSON) " + statement, parameters).scalar()
            nodes = [plan[0]["Plan"]]
            while nodes:
                node = nodes.pop()
                nodes += node.get("Plans", [])
                if node["Node Type"] == "Seq Scan":
                    found.add(node["Relation Name"])
    assert sent
    return found & MESSAGE_TABLES


READS = {
    "the list": lambda c, t, cv, a: query.conversations(c, t, everyone(c, t), 20),
    "one person's own list": lambda c, t, cv, a: query.conversations(
        c, t, Principal(a, uuid.uuid4(), "ops", frozenset()), 20
    ),
    "what was said": lambda c, t, cv, a: transcript(c, t, cv, 30),
    "the unread counts": lambda c, t, cv, a: operator.unread(c, t, "ada", [cv]),
}


@pytest.mark.parametrize("name", READS)
def test_no_read_goes_through_all_messages(many, name):
    engine, t = many
    with engine.connect() as c:
        cv, actor = c.execute(
            select(t.participants.c.conversation_id, t.claims.c.actor_id)
            .join(t.claims, t.claims.c.identity_id == t.participants.c.identity_id).limit(1)
        ).one()  # fmt: skip
    assert whole_tables(engine, lambda c: READS[name](c, t, cv, actor)) == set()


def test_where_a_person_last_wrote_from_is_found_by_the_person(many):
    engine, t = many
    rt = runtime(many, None)
    with engine.connect() as c:
        actor = c.scalar(select(t.claims.c.actor_id).limit(1))
    assert whole_tables(engine, lambda c: reach_many(c, t, rt.rules, [actor])) == set()


def test_the_check_sees_a_missing_index(many):
    engine, t = many
    with engine.begin() as c:
        c.execute(text("DROP INDEX ix_meydan_outbox_conversation"))
    found = whole_tables(engine, lambda c: query.conversations(c, t, everyone(c, t), 20))
    assert found == {"meydan_outbox"}


def test_the_list_is_the_newest_conversations_in_order(many):
    engine, t = many
    with engine.connect() as c:
        rows = query.conversations(c, t, everyone(c, t), 20)
        newest = list(c.scalars(
            select(t.outbox.c.conversation_id).order_by(t.outbox.c.created_at.desc()).limit(20)
        ))  # fmt: skip
    assert [r.id for r in rows] == newest
    assert {r.messages_in for r in rows} == {MESSAGES // CONVERSATIONS}


async def reply(turn):
    return [Outbound.text_message("re: " + turn.text)]


def last_of(rt, conversation_id):
    cv = rt.t.conversations
    with rt.engine.connect() as c:
        return c.scalar(select(cv.c.last_message_at).where(cv.c.id == conversation_id))


async def test_a_message_either_way_moves_it_and_a_receipt_does_not(db):
    rt = runtime(db, reply, FakeChannel())
    t = rt.t
    receive(rt, [msg("a1", "hello", T0)])
    with rt.engine.connect() as c:
        cv, came = c.execute(select(t.inbox.c.conversation_id, t.inbox.c.received_at)).one()
    assert last_of(rt, cv) == came
    await rt.work_once()
    with rt.engine.connect() as c:
        went = c.scalar(select(t.outbox.c.created_at))
    assert last_of(rt, cv) == went > came
    await rt.send_once()  # its tick changes the conversation, not when it was last written in
    with rt.engine.begin() as c:
        operator.mark_read(c, t, cv, "ada")
    assert last_of(rt, cv) == went


def test_an_older_message_stored_late_does_not_move_it_back(db):
    from meydan import conversations

    rt = runtime(db, reply)
    receive(rt, [msg("a1", "hello", T0)])
    with rt.engine.begin() as c:
        cv = c.scalar(select(rt.t.conversations.c.id))
        before = c.scalar(select(rt.t.conversations.c.last_message_at))
        conversations.changed(c, rt.t, cv, conversations.MESSAGE,
                              message_at=before - timedelta(minutes=1))  # fmt: skip
    assert last_of(rt, cv) == before


def test_merged_conversations_keep_the_newest(db):
    rt = runtime(db, reply)
    receive(
        rt, [msg("a1", "one", T0, sender="+15550001"), msg("b1", "two", T0, sender="+15550002")]
    )
    cv = rt.t.conversations
    late = datetime(2100, 1, 1, tzinfo=UTC)
    with rt.engine.begin() as c:
        source, target = c.scalars(select(cv.c.id).order_by(cv.c.id)).all()
        c.execute(update(cv).where(cv.c.id == source).values(last_message_at=late))
        identity._merge(c, rt.t, source, target)
        assert c.scalar(select(func.count()).select_from(cv)) == 1
    assert last_of(rt, target) == late

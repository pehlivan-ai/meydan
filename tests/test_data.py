"""meydan.data: every table has a class; only marked catalog rows cross, never a person.

No database: plans are made from the schema alone.
"""

import pytest
from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table

from meydan import data


def schema(**overrides):
    md = MetaData()
    Table("people", md, Column("id", Integer, primary_key=True), Column("name", String),
          info=overrides.get("people", data.personal()))  # fmt: skip
    Table("places", md, Column("id", Integer, primary_key=True), Column("name", String),
          info=overrides.get("places", data.catalog(sim=True)))  # fmt: skip
    Table(
        "events", md,
        Column("id", Integer, primary_key=True),
        Column("place_id", Integer, ForeignKey("places.id")),
        Column("updated_by", Integer, ForeignKey("people.id"), nullable=True,
               info=overrides.get("updated_by", data.personal())),
        Column("visibility", String),
        info=overrides.get("events", data.catalog(sim=True, where="visibility = 'public'")),
    )  # fmt: skip
    Table(
        "entries", md,
        Column("id", Integer, primary_key=True),
        Column("event_id", Integer, ForeignKey("events.id")),
        Column("person_id", Integer, ForeignKey("people.id")),
        Column("status", String),
        info=overrides.get("entries", data.personal(sim=data.counts("event_id", "status"))),
    )  # fmt: skip
    Table("keys", md, Column("id", Integer, primary_key=True), info=data.secret())
    return md


def test_nothing_crosses_unless_marked():
    md = schema(places=data.catalog(), events=data.catalog())
    p = data.plan(md, "sim")
    assert p.copies == ()
    assert "people" in p.stays and "keys" in p.stays


def test_marked_catalog_crosses_with_its_filter_and_people_stay_behind():
    p = data.plan(schema(), "sim")
    by = {c.table: c for c in p.copies}
    assert set(by) == {"places", "events"}
    assert by["events"].where == "visibility = 'public'"
    assert by["events"].held_back == ("updated_by",)
    assert "updated_by" not in by["events"].columns
    assert p.counts == (("entries", data.counts("event_id", "status")),)
    assert set(p.stays) == {"people", "keys"}


def test_a_shared_row_pointing_at_a_person_is_refused_until_held_back():
    with pytest.raises(data.DataError, match=r"events\.updated_by -> people"):
        data.plan(schema(updated_by={}), "sim")


def test_a_shared_row_pointing_at_an_unshared_catalog_is_refused():
    with pytest.raises(data.DataError, match=r"events\.place_id -> places"):
        data.plan(schema(places=data.catalog()), "sim")


def test_only_catalog_may_cross_and_counts_never_for_secrets_or_catalog():
    with pytest.raises(data.DataError, match="only catalog"):
        data.Mark("personal", frozenset({"sim"}))
    with pytest.raises(data.DataError, match="only catalog"):
        data.Mark("secret", frozenset({"sim"}))
    with pytest.raises(data.DataError, match="counts are for personal"):
        data.Mark("catalog", counts=data.counts("x"))
    with pytest.raises(data.DataError, match="counts are for personal"):
        data.Mark("secret", counts=data.counts("x"))
    paid = data.operational(sim=data.counts("event_id", "provider"))[data.KEY]
    assert paid.counts == data.counts("event_id", "provider") and not paid.share
    with pytest.raises(data.DataError, match="unknown"):
        data.Mark("public")


def test_a_table_without_a_class_fails_loudly():
    md = schema()
    Table("new_thing", md, Column("id", Integer, primary_key=True))
    assert data.unclassified(md) == ["new_thing"]
    with pytest.raises(data.DataError, match="new_thing"):
        data.assert_classified(md)
    with pytest.raises(data.DataError, match="new_thing"):
        data.plan(md, "sim")


def test_the_plan_reads_as_a_list():
    text = data.plan(schema(), "sim").describe()
    assert "rows   events where visibility = 'public' (held back: updated_by)" in text
    assert "counts entries by event_id, status" in text


def test_every_table_meydan_defines_has_a_class():
    """A new meydan table without a class fails here, before an app can copy it anywhere."""
    from meydan import network, party
    from meydan.booking.tables import define_tables as booking_tables
    from meydan.pay import checkout, dues
    from meydan.runtime import define_tables

    md = MetaData()
    define_tables(md)
    network.define_tables(md)
    party.define_tables(md)
    checkout.define_table(md)
    dues.define_table(md)
    booking_tables(md)
    data.assert_classified(md)
    p = data.plan(md, "sim")
    assert {c.table for c in p.copies} == {"meydan_templates", "meydan_touchpoints"}

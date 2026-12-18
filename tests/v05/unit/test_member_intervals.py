"""Only changed directory relations get new intervals within one generation."""
import json
import pytest

from ccwa.store.db import opened
from test_member_publication import inputs
from test_store_derived import setup_store
from test_membership_cleanup import counts


def advance(store, days, roots):
    for day, item in zip(days, roots):
        prior = item["generation_ref"]
        item["generation_ref"] = store.publish_revision(day, prior["generation_id"], entities=[],
            raw_watermarks=prior["raw_watermarks"], expected_revision=prior["cache_revision"], activate=False)


def test_repeated_relations_still_return_each_frozen_revision(setup_store):
    store = setup_store[2]
    days, roots, rows = inputs(setup_store)
    views = []
    for revision in (1, 2, 3):
        if views:
            advance(store, days, roots)
        store.publish_membership(roots, reversed(rows))
        views.append(store.freeze({}, "steps.list", "ingest_seq_desc", days, session_id="local"))
        members = store.list_members("local", views[-1]["snapshot_id"])
        assert len(members) == 2 and {m["cache_revision"] for m in members} == {revision}
    with opened(store.catalog.path, readonly=True) as db:
        assert db.execute("SELECT count(*) FROM timeline_publications").fetchone()[0] == 3
    for revision, view in enumerate(views, 1):
        rows_at_revision = store.list_members("local", view["snapshot_id"])
        assert [m["cache_revision"] for m in rows_at_revision] == [revision]*2
        assert {m["generation_id"] for m in rows_at_revision} == {r["generation_ref"]["generation_id"] for r in roots}
    assert counts(store) == (2, 2, 2)


@pytest.mark.parametrize("change,session_rows,thread_rows", [
    ({"client_session_id": "edited"}, 3, 2), ({"client_session_id": None}, 3, 2),
    ({"session_id": "other"}, 3, 2), ({"started_utc_us": 999}, 3, 2),
    ({"thread_id": "thread_" + "d"*32}, 2, 3), ({"ancestor_thread_ids": []}, 2, 3),
    ({"ancestor_thread_ids": tuple("thread_" + k*32 for k in "ab")}, 2, 2)])
def test_same_generation_closes_only_changed_relations(setup_store, change, session_rows, thread_rows):
    store = setup_store[2]
    days, roots, rows = inputs(setup_store)
    old_rev = store.publish_membership(roots, rows)
    before = store.freeze({}, "steps.list", "ingest_seq_desc", days)
    prior = store.list_members("local", before["snapshot_id"])
    advance(store, days, roots)
    edited = rows[0] | change
    revision = store.publish_membership(roots, [edited, rows[1]])
    now = store.freeze({}, "steps.list", "ingest_seq_desc", days)
    assert store.list_members("local", before["snapshot_id"]) == prior
    assert old_rev < revision
    assert counts(store) == (session_rows, session_rows, thread_rows)
    current = store.list_members(edited["session_id"], now["snapshot_id"])
    changed = next(r for r in current if r["exchange_id"] == edited["exchange_id"])
    assert changed["cache_revision"] == 2 and changed["started_utc_us"] == edited["started_utc_us"]
    with opened(store.catalog.path, readonly=True) as db:
        client, = db.execute("""SELECT client_session_id FROM client_session_members c JOIN session_members m
            ON c.source_id=m.source_id AND c.exchange_id=m.exchange_id AND c.revision=m.valid_from_catalog_revision
            WHERE m.exchange_id=? AND m.valid_to_catalog_revision IS NULL""", (edited["exchange_id"],)).fetchone()
        thread, ancestors = db.execute("""SELECT thread_id,ancestors_json FROM thread_members
            WHERE exchange_id=? AND valid_to_catalog_revision IS NULL""", (edited["exchange_id"],)).fetchone()
        assert client == edited["client_session_id"]
        assert thread == edited["thread_id"] and json.loads(ancestors) == sorted(set(edited["ancestor_thread_ids"]))


def test_removed_and_restored_member_stays_absent_on_intermediate_snapshot(setup_store):
    store = setup_store[2]
    days, roots, rows = inputs(setup_store)
    pages = []
    for batch in (rows, rows[1:], rows):
        if pages:
            advance(store, days, roots)
        store.publish_membership(roots, batch)
        pages.append(store.freeze({}, "steps.list", "ingest_seq_desc", days)["snapshot_id"])
    assert [len(store.list_members("local", key)) for key in pages] == [2, 1, 2]
    assert counts(store) == (3, 3, 3)
    for key in pages:
        store.release_snapshot(key)
    store.cache.prune_members()
    assert counts(store) == (2, 2, 2)

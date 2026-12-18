"""Atomic member publication from a one-pass iterable and independent fact writer."""
import hashlib
import json
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store import ExchangeStart
from ccwa.store.db import canonical, opened, transaction
from test_store_derived import setup_store, VERSIONS


def inputs(setup):
    raw, _, store, handles = setup
    days = [DayRef(raw.source_id, h.day) for h in handles]
    marks = raw.get_watermarks(days)
    roots, rows = [], []
    for i, (day, h) in enumerate(zip(days, handles)):
        generation = store.create_generation(day, VERSIONS | {"timeline": "rule"}, ("protocol", "timeline"))
        ref = store.publish_revision(day, generation, entities=[], raw_watermarks=marks, activate=False)
        roots.append(day.to_dict() | {"generation_ref": ref})
        rows.append(day.to_dict() | {"exchange_id": str(h.key.exchange_id), "session_id": "local",
                    "client_session_id": "native", "membership_state": "computed", "started_utc_us": 100+i,
                    "thread_id": "thread_" + str(i)*32, "ancestor_thread_ids": ["thread_" + k*32 for k in "bab"]})
    return days, roots, rows


def test_staging_does_not_block_recording_and_keeps_canonical_digest(setup_store):
    raw, _, store, _ = setup_store
    days, roots, rows = inputs(setup_store)
    rows[1]["ancestor_thread_ids"] = tuple(rows[1]["ancestor_thread_ids"])
    submitted = []
    def stream():
        yield rows[1]
        h = raw.begin(ExchangeStart("line", "POST", "/messages", "https://synthetic.invalid",
                                   started_utc_us=1780185599999999))
        raw.offer(h, "request", b"concurrent recording")
        raw.finish(h)
        assert raw.flush()
        assert not raw.health()["failed_count"]
        submitted.append(h.step_id)
        assert all(store.get_generation(day) is None for day in days)
        yield rows[0]
    revision = store.publish_membership(roots, stream())
    assert len(submitted) == 1 and raw.read_raw(submitted[0], "request").bytes == b"concurrent recording"
    with opened(store.catalog.path, readonly=True) as db:
        expected = hashlib.sha256(canonical(sorted(rows, key=lambda r: (r["source_id"], r["exchange_id"]))).encode()).hexdigest()
        assert db.execute("SELECT member_digest FROM timeline_publications WHERE catalog_revision=?", (revision,)).fetchone()[0] == expected
        assert {row[0] for row in db.execute("SELECT revision FROM thread_publications")} == {revision}
        assert {row[0] for row in db.execute("SELECT revision FROM client_session_publications")} == {revision}
        ancestors = [json.loads(row[0]) for row in db.execute("SELECT ancestors_json FROM thread_members")]
        assert ancestors == [sorted(set(rows[0]["ancestor_thread_ids"]))]*2
    view = store.freeze({}, "steps.list", "ingest_seq_desc", days, session_id="local")
    assert len(store.list_members("local", view["snapshot_id"])) == 2


def test_staged_member_fact_must_still_exist_when_switching(setup_store):
    _, _, store, _ = setup_store
    days, roots, rows = inputs(setup_store)
    def stream():
        yield from rows
        with opened(store.catalog.path) as db, transaction(db):
            db.execute("DELETE FROM exchange_locations WHERE exchange_id=?", (rows[0]["exchange_id"],))
    with pytest.raises(AppError) as conflict:
        store.publish_membership(roots, stream())
    assert conflict.value.code == "source_unavailable"
    assert conflict.value.details["reason"] == "member_fact_missing"
    assert all(store.get_generation(day) is None for day in days)


@pytest.mark.parametrize("case,reason", [
    ("duplicate", "duplicate_or_unpublished_member"), ("unrecorded", "member_fact_missing"),
    ("thread", "invalid_thread_membership"), ("ancestor", "invalid_thread_membership"),
    ("no_owner", "invalid_membership"), ("wrong_day", "member_fact_missing")])
def test_invalid_member_keeps_old_publication_and_catalog_revision(setup_store, case, reason):
    _, _, store, _ = setup_store
    days, roots, rows = inputs(setup_store)
    revision = store.publish_membership(roots, rows)
    bad = {"duplicate": rows[0], "unrecorded": {"exchange_id": str(uuid4())}, "thread": {"thread_id": "unknown"},
           "ancestor": {"ancestor_thread_ids": [None]}, "no_owner": {"session_id": None, "thread_id": None},
           "wrong_day": {"day": rows[0]["day"]}}[case]
    with pytest.raises(AppError) as failure:
        store.publish_membership(roots, iter([rows[0], rows[1] | bad]))
    assert failure.value.details["reason"] == reason
    assert store.catalog.revision == revision
    view = store.freeze({}, "steps.list", "ingest_seq_desc", days, session_id="local")
    assert len(store.list_members("local", view["snapshot_id"])) == 2


def test_mixed_legacy_and_thread_only_data_keeps_lookup_gates(setup_store):
    _, _, store, _ = setup_store
    days, roots, rows = inputs(setup_store)
    legacy = {k: v for k, v in rows[0].items() if k not in {"thread_id", "client_session_id"}}
    store.publish_membership(roots, [legacy, rows[1] | {"session_id": None}])
    view = store.freeze({"client_session_id": "native"}, "steps.list", "ingest_seq_desc", days)
    assert "client_session_id" not in view["member_predicate"]
    assert not view["thread_lookup_ready"]
    assert len(store.list_members("local", view["snapshot_id"])) == 1
    with opened(store.catalog.path, readonly=True) as db:
        assert db.execute("SELECT thread_id FROM thread_members").fetchone()[0] == rows[1]["thread_id"]
        assert db.execute("SELECT client_session_id FROM client_session_members").fetchone()[0] is None

"""Repetitive protocol metadata should not dwarf compressed wire facts."""
import json
import sqlite3
import pytest

from ccwa.core.ids import DayRef
from ccwa.core.errors import AppError
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline.codec import encode, decode
from test_store_derived import setup_store, VERSIONS


def test_large_repeated_metadata_is_compressed_and_roundtrips(setup_store):
    raw, _, derived, handles = setup_store
    day = DayRef(raw.source_id, handles[0].day)
    generation = derived.create_generation(day, VERSIONS)
    value = {"messages":[{"role":"user", "description":"repeatable metadata "*200, "index":n} for n in range(300)]}
    root = derived.publish_revision(day, generation, entities=[{"kind":"test", "id":"large", "data":value}],
        raw_watermarks=raw.get_watermarks([day]))
    assert derived.read_entity(day, "test", "large", root) == value
    assert derived.list_entities(day, "test", root)[0]["data"] == value
    path = raw.catalog.path_for(day).with_name("derived.sqlite")
    with sqlite3.connect(path) as db:
        stored = db.execute("select length(payload_json) from entities where entity_id='large'").fetchone()[0]
    assert stored < len(json.dumps(value).encode())//4


def test_version_one_cache_rows_survive_explicit_upgrade(setup_store):
    raw, _, derived, handles = setup_store
    day = DayRef(raw.source_id, handles[0].day)
    generation = derived.create_generation(day, VERSIONS)
    root = derived.publish_revision(day, generation, entities=[{"kind":"test", "id":"old", "data":{"value":1}}],
        raw_watermarks=raw.get_watermarks([day]))
    path = raw.catalog.path_for(day).with_name("derived.sqlite")
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE entities DROP COLUMN compact_json")
        db.execute("ALTER TABLE entities DROP COLUMN payload_codec")
        db.execute("PRAGMA user_version=1")
    assert derived.read_entity(day, "test", "old", root) == {"value":1}
    derived.create_generation(day, VERSIONS)
    assert derived.read_entity(day, "test", "old", root) == {"value":1}
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        db.execute("UPDATE entities SET payload_codec='future-encoding'")
    with pytest.raises(AppError) as error:
        derived.read_entity(day, "test", "old", root)
    assert error.value.code == "source_unavailable"


def test_resumable_work_spool_compresses_repeated_history_and_preserves_values(tmp_path):
    value = {"history":[{"role":"user", "text":"same history"*100}]*400}
    identity = {"roots":[], "purpose":"compression-test"}
    with TimelineSpool(tmp_path, encode, decode, identity=identity) as work:
        work.phase("write", lambda:work.put("data", "one", value))
        stored = work.connection.execute("SELECT length(value) FROM objects WHERE bucket='data'").fetchone()[0]
        assert stored < len(json.dumps(value).encode())//4
    with TimelineSpool(tmp_path, encode, decode, identity=identity) as work:
        assert work.get("data", "one") == {"history":tuple(value["history"])}


def test_content_and_search_keys_do_not_need_duplicate_btrees(setup_store):
    from ccwa.store.search import SearchIndex
    from ccwa.store.db import opened
    raw, _, derived, handles = setup_store
    day = DayRef(raw.source_id, handles[0].day)
    derived.create_generation(day, VERSIONS)
    SearchIndex(derived).initialize(day)
    with opened(raw.catalog.path_for(day).with_name("derived.sqlite"), readonly=True) as db:
        layouts = {r["name"]: r["wr"] for r in db.execute("PRAGMA table_list")}
        assert all(layouts[name] == 1 for name in ("contents", "content_chunks", "search_occurrences"))
        assert layouts["search_documents"] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None

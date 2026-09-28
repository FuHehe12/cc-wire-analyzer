"""Synthetic wire bytes, corruption, commit watermarks and recorder failure contracts."""
from dataclasses import replace
import os
import sqlite3
import threading
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.store import CaptureStore, ExchangeStart, RecorderLimits
from ccwa.store.raw import RawDay


@pytest.fixture
def store(tmp_path):
    instance = CaptureStore(tmp_path).start()
    yield instance
    instance.close()


def begin(store, **kwargs):
    return store.begin(ExchangeStart("line", "POST", "/v1/messages?key=masked", "https://example.invalid", **kwargs))


def test_wire_roundtrip_and_snapshot(store):
    data = os.urandom(180000)
    handle = begin(store, headers=(("Authorization", "secret"), ("X-Same", "1"), ("X-Same", "2")))
    assert handle is not None
    assert store.offer(handle, "request", data, 25)
    store.event(handle, "request_body_end")
    store.event(handle, "response_headers", {"status_code": 500}, headers=(("Set-Cookie", "credential"),))
    assert store.flush()
    record = store.get_exchange(handle.step_id)
    watermark = record["as_of_commit_seq"]
    assert record["capture_state"] == "recording"
    assert store.read_raw(handle.step_id, "request", 65530, 65546).bytes == data[65530:65546]
    assert record["headers"]["request"][0]["value_safe"] == "[REDACTED]"
    assert len(record["headers"]["request"]) == 3
    store.offer(handle, "response", b"error", 40)
    store.finish(handle, status_code=500)
    assert store.flush()
    assert store.read_raw(handle.step_id, "request").bytes == data
    assert store.get_exchange(handle.step_id)["capture_state"] == "complete"
    assert store.get_exchange(handle.step_id, as_of_commit_seq=watermark)["capture_state"] == "recording"
    path = store.root/"local"/handle.day/"raw.sqlite"
    raw = RawDay(path, source_id=store.source_id, day=handle.day, readonly=True)
    try:
        assert raw.verify()["blocks"] == 4
        assert raw.connection.execute("SELECT COUNT(*) FROM arrivals WHERE direction='request'").fetchone()[0] == 1
    finally:
        raw.close()


def test_exact_dedup_and_dictionary(store):
    prefix = os.urandom(65536)
    for data in (prefix, prefix, prefix[:-200]+os.urandom(200)):
        handle = begin(store)
        store.append(handle, "request", data)
        store.finish(handle)
        assert store.flush()
        assert store.read_raw(handle.step_id, "request").bytes == data
    path = store.root/"local"/handle.day/"raw.sqlite"
    raw = RawDay(path, source_id=store.source_id, day=handle.day, readonly=True)
    try:
        assert raw.verify()["blocks"] == 2
        assert raw.connection.execute("SELECT MAX(dependency_depth) FROM body_chunks").fetchone()[0] == 1
    finally:
        raw.close()


def test_overflow_retains_prefix_and_observed_length(tmp_path):
    gate, entered = threading.Event(), threading.Event()
    def hook(stage, value):
        if stage == "before_raw_commit":
            entered.set()
            assert gate.wait(5)
    instance = CaptureStore(tmp_path, limits=replace(RecorderLimits(), total_bytes=12, exchange_bytes=12), fault_hook=hook).start()
    try:
        handle = begin(instance)
        assert entered.wait(5)
        assert instance.offer(handle, "request", b"prefix")
        assert not instance.offer(handle, "request", b"too much data")
        assert not instance.offer(handle, "response", b"x")
        instance.finish(handle)
        gate.set()
        assert instance.flush()
        assert instance.read_raw(handle.step_id, "request").bytes == b"prefix"
        assert instance.get_exchange(handle.step_id)["capture_state"] == "partial"
        with pytest.raises(AppError, match="未录到") as exc:
            instance.read_raw(handle.step_id, "request", 0, 19)
        assert exc.value.code == "raw_range_missing"
        assert instance.health()["queue_bytes"] == 0
    finally:
        gate.set()
        instance.close()


def test_midnight_and_ready_order(store):
    late = begin(store, started_utc_us=1780185599999999)
    earlier = begin(store, started_utc_us=1780099199999999)
    for handle in (late, earlier):
        store.offer(handle, "request", b"after midnight")
        store.finish(handle)
    assert store.flush()
    rows = store.list_exchanges()
    assert [r["step_id"] for r in rows] == [earlier.step_id, late.step_id]
    assert earlier.day != late.day
    assert all(store.read_raw(h.step_id, "request").bytes == b"after midnight" for h in (late, earlier))


def test_storage_failure_does_not_escape_producer(tmp_path):
    def hook(stage, value):
        if stage == "before_raw_commit":
            raise OSError("synthetic disk full")
    instance = CaptureStore(tmp_path, fault_hook=hook).start()
    handle = begin(instance)
    instance.offer(handle, "request", b"data")
    instance.finish(handle)
    assert instance.flush()
    assert instance.health()["failed_count"] >= 1
    assert instance.health()["last_error"] == "storage_unavailable"
    instance.close()
    recovered = CaptureStore(tmp_path).start()
    try:
        assert recovered.list_exchanges() == []
        other = begin(recovered)
        recovered.finish(other)
        recovered.flush()
        assert recovered.get_exchange(other.step_id)["ingest_seq"] == 2
    finally:
        recovered.close()


def test_corrupt_range_and_chunk_fail_closed(store):
    handle = begin(store)
    store.offer(handle, "response", b"abcdef")
    store.finish(handle)
    store.flush()
    with sqlite3.connect(store.root/"local"/handle.day/"raw.sqlite") as db:
        db.execute("UPDATE body_chunks SET stored_bytes=x'00'")
    with pytest.raises(AppError) as error:
        store.read_raw(handle.step_id, "response")
    assert error.value.code == "integrity_failed"


def test_empty_body_complete_not_unavailable(store):
    handle = begin(store)
    store.finish(handle)
    store.flush()
    assert store.read_raw(handle.step_id, "response").bytes == b""
    assert store.read_raw(handle.step_id, "response").capture_state == "complete"
    with pytest.raises(AppError) as exc:
        store.read_raw(handle.step_id, "response", 0, 1)
    assert exc.value.code == "range_invalid"


def test_tiny_arrivals_share_blocks_and_keep_timing(store):
    handle = begin(store)
    for index in range(300):
        assert store.offer(handle, "response", bytes([index % 256]), index)
    store.finish(handle)
    assert store.flush()
    values = list(store.iter_wire(handle.step_id, "response"))
    assert len(values) == 300
    assert [value["observed_mono_ns"] for value in values] == list(range(300))
    assert b"".join(value["bytes"] for value in values) == bytes(index % 256 for index in range(300))
    raw = RawDay(store.root/"local"/handle.day/"raw.sqlite", source_id=store.source_id, day=handle.day, readonly=True)
    try:
        assert raw.verify()["blocks"] == 1
    finally:
        raw.close()


def test_unknown_schema_and_metadata_corruption_refused(tmp_path):
    store = CaptureStore(tmp_path).start()
    handle = begin(store)
    store.finish(handle)
    store.flush()
    store.close()
    path = tmp_path/"local"/handle.day/"raw.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=999")
    with pytest.raises(AppError) as error:
        CaptureStore(tmp_path).start()
    assert error.value.code == "source_unavailable"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=1")
        db.execute("UPDATE exchanges SET method='ALTERED'")
    with pytest.raises(AppError) as error:
        CaptureStore(tmp_path).start()
    assert error.value.code == "integrity_failed"


def test_selective_range_decodes_only_necessary_blocks(store):
    handle = begin(store)
    data = os.urandom(1024*1024)
    store.offer(handle, "request", data)
    store.finish(handle)
    store.flush()
    raw = RawDay(store.root/"local"/handle.day/"raw.sqlite", source_id=store.source_id, day=handle.day, readonly=True)
    try:
        assert raw.read(handle.key.exchange_id, "request", 786432, 786442).bytes == data[786432:786442]
        assert raw.codec.decoded_blocks == 1
    finally:
        raw.close()

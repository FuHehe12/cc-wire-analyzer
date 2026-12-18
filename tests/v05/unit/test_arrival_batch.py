"""Batches reduce SQL crossings without coalescing facts, even after failures."""
from collections import Counter
import sqlite3
from uuid import UUID, uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import ExchangeKey
from ccwa.store.raw import RawDay
from ccwa.store.types import CaptureHandle, ExchangeStart


@pytest.fixture
def day(tmp_path):
    raw = RawDay(tmp_path/"raw.sqlite", source_id=str(UUID(int=1)), day="2026-12-17", run_id="test")
    try:
        yield raw
    finally:
        raw.close()


def start(n):
    handle = CaptureHandle(ExchangeKey(UUID(int=1), uuid4()), "2026-12-17")
    meta = ExchangeStart("line", "POST", "/", "https://synthetic.invalid", started_utc_us=100+n, started_mono_ns=10+n)
    return ("begin", handle, {"meta": meta, "ingest_seq": n})


def body(handle, offset, data, stamp, direction="response"):
    return ("body", handle, {"direction": direction, "offset": offset, "bytes": data, "mono_ns": stamp})


def finish(handle, received, sent=0):
    return ("finish", handle, {"observed": {"request": sent, "response": received}, "status_code": 200})


def test_many_arrivals_preserve_interleaved_order_clocks_and_cross_block_ranges(day):
    one, two = start(1), start(2)
    a, b = one[1], two[1]
    before = day.commit([one, body(a, 0, b"pre", 5)])
    parts = [bytes([n])*1025 for n in range(131)]
    content = b"pre"+b"".join(parts)
    messages = [two, body(a, 0, b"send", 8, "request")]
    for i, part in enumerate(parts):
        messages.extend([body(a, 3+i*1025, part, 20+2*i), body(b, i, b"b", 21+2*i)])
    messages.extend([finish(a, len(content), 4), finish(b, 136)])
    sql = Counter()

    def trace(query):
        if "MAX(arrival_seq)" in query or "MAX(body_offset+length)" in query:
            sql["lookups"] += 1
        for table in ("body_ranges", "arrivals"):
            if query.startswith("INSERT INTO "+table+" "):
                sql[table] += 1

    day.connection.set_trace_callback(trace)
    try:
        after = day.commit(messages)
    finally:
        day.connection.set_trace_callback(None)
    assert day.verify()["commit_seq"] == after
    aid, bid = a.key.exchange_id, b.key.exchange_id
    assert day.read(aid, "response", as_of_commit_seq=before).bytes == b"pre"
    assert day.read(aid, "request").bytes == b"send"
    assert day.read(aid, "response").bytes == content
    assert day.read(bid, "response").bytes == b"b"*131
    assert day.read(bid, "response").capture_state == "partial"
    assert day.connection.execute("SELECT start_offset,end_offset FROM gaps").fetchall()[0][:] == (131, 136)
    arrivals = list(day.arrivals(aid, "response"))
    assert [(r["arrival_seq"], r["body_offset"], r["observed_len"], r["observed_mono_ns"]) for r in arrivals] == [
        (1, 0, 3, 5), *((i+2, 3+i*1025, 1025, 20+2*i) for i in range(131))]
    order = day.connection.execute("SELECT observed_mono_ns FROM arrivals WHERE commit_seq=? ORDER BY rowid", (after,))
    assert [r[0] for r in order] == [8, *range(20, 282)]
    assert sql["lookups"] <= 4
    assert 0 < sql["arrivals"] <= 6 and 0 < sql["body_ranges"] <= 6


def test_buffered_arrival_cannot_reference_a_later_begin(day):
    first = start(1)
    with pytest.raises(AppError) as failure:
        day.commit([body(first[1], 0, b"early", 10), first])
    assert failure.value.code == "integrity_failed"
    assert day.verify() == {"commit_seq": 0, "blocks": 0}


def test_rollback_after_first_group_and_noncontiguous_next_transaction(day):
    first = start(1)
    h = first[1]
    day.commit([first, body(h, 0, b"x", 12)])
    messages = [body(h, i+1, b"a", i+20) for i in range(130)]
    db = day.connection
    db.execute("""CREATE TEMP TRIGGER injected BEFORE INSERT ON arrivals WHEN NEW.arrival_seq=80
                  BEGIN SELECT RAISE(ABORT, 'synthetic interrupt'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic interrupt"):
        day.commit(messages)
    db.execute("DROP TRIGGER injected")
    assert day.watermark == 1 and day.read(h.key.exchange_id, "response").bytes == b"x"
    assert len(list(day.arrivals(h.key.exchange_id))) == 1
    with pytest.raises(AppError) as failure:
        day.commit([body(h, 2, b"wrong", 200)])
    assert failure.value.code == "integrity_failed"
    assert day.verify()["commit_seq"] == 1
    day.commit(messages+[finish(h, 131)])
    assert day.verify()["commit_seq"] == 2
    assert day.read(h.key.exchange_id, "response").bytes == b"x"+b"a"*130
    assert [r["arrival_seq"] for r in day.arrivals(h.key.exchange_id)] == list(range(1, 132))

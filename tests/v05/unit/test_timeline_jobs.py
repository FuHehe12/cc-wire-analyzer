"""Real common jobs resume frozen scans and publish bounded query pages."""
from urllib.parse import urlsplit, parse_qs
import pytest

from ccwa.core.errors import AppError
from ccwa.core.schema import validate_json, json_value
from ccwa.query.cursors import canonical
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.query.registry import Registry
from ccwa.query.timeline_contracts import register_timeline
from test_timeline_store import system, record, publish


def token(page):
    return parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]


def assemble(system):
    manager = JobManager(system[1])
    reads = ReadService(system[0], system[2], system[1], jobs=manager)
    reads.timeline.jobs.should_defer = lambda context: True
    manager.start()
    return manager, reads


def test_background_pages_keep_full_counts_and_old_snapshot(system):
    for number in range(3):
        record(system, session="session"+str(number), stamp=1780185599999999+number)
    publish(system)
    manager, reads = assemble(system)
    try:
        args = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z", "limit": 1}
        first = reads.read("sessions.list", args)
        assert first["coverage"]["selected"] is None and first["data"]["job"]["job_id"]
        registry = Registry()
        register_timeline(registry, reads.execute)
        validate_json(json_value(registry.get("sessions.list").output_schema), first)
        assert manager.wait_idle(20)
        assert manager.get(first["data"]["job"]["job_id"])["state"] == "succeeded"
        ids, page = [], first
        while page["next"]["page"]:
            page = reads.read("sessions.list", {"cursor": token(page)})
            ids.extend(row["client_session_id"] for row in page["data"]["items"])
            assert page["coverage"]["selected"] == 3
        assert set(ids) == {"session0", "session1", "session2"} and len(ids) == 3
        with pytest.raises(AppError) as exc:
            reads.read("sessions.list", {"cursor": token(first), "limit": 2})
        assert exc.value.code == "cursor_mismatch"
    finally:
        manager.close()


def test_failed_query_resumes_saved_scan_position_without_duplicates(system, monkeypatch):
    for number in range(3):
        record(system, stamp=1780185599999999+number)
    publish(system)
    from ccwa.store.read_session import read_records
    original_list = lambda *args, **kwargs: read_records(system[0], *args, **kwargs)
    monkeypatch.setattr("ccwa.query.timeline_service.read_records", lambda raw, context, limit=100, before_ingest_seq=None:
        original_list(context, limit=1, before_ingest_seq=before_ingest_seq))
    manager, reads = assemble(system)
    original_scan, broke = reads.timeline.scan, [False]
    def fail_once(*args, **kwargs):
        for batch in original_scan(*args, **kwargs):
            yield batch
            if not broke[0]:
                broke[0] = True
                raise AppError("busy")
    monkeypatch.setattr(reads.timeline, "scan", fail_once)
    try:
        pending = reads.read("sessions.list", {"client_session_id": "s"})
        jid = pending["data"]["job"]["job_id"]
        assert manager.wait_idle(20)
        failed = manager.get(jid)
        assert failed["state"] == "failed" and failed["completed_units"] == 1
        parts = system[1].list_job_parts(jid)
        assert len(parts) == 1
        manager.retry(jid, expected_revision=failed["revision"])
        assert manager.wait_idle(20)
        assert manager.get(jid)["state"] == "succeeded"
        page = reads.read("sessions.list", {"cursor": token(pending)})
        assert page["data"]["items"][0]["step_count"] == 3
        assert page["coverage"]["scanned"] == 3
    finally:
        manager.close()


def test_cancel_from_another_thread_is_visible_between_scan_batches(system, monkeypatch):
    from threading import Event

    record(system)
    publish(system)
    manager, reads = assemble(system)
    original, saved, resume = reads.timeline.scan, Event(), Event()
    def held(*args, **kwargs):
        for part in original(*args, **kwargs):
            yield part
            saved.set()
            assert resume.wait(20)
    monkeypatch.setattr(reads.timeline, "scan", held)
    try:
        page = reads.read("sessions.list", {"client_session_id": "s"})
        jid = page["data"]["job"]["job_id"]
        assert saved.wait(20)
        current = manager.get(jid)
        assert current["completed_units"] == 1 and len(system[1].list_job_parts(jid)) == 1
        assert manager.cancel(jid, expected_revision=current["revision"])["state"] == "cancelling"
        resume.set()
        assert manager.wait_idle(20)
        assert manager.get(jid)["state"] == "cancelled"
        assert not system[1].get_job_part(jid, 1)
    finally:
        resume.set()
        manager.close()


def test_keyword_search_uses_full_visible_input_not_only_preview(system):
    request = {"model": "synthetic", "max_tokens": 20,
               "messages": [{"role": "user", "content": "a"*600+"needle😀"}]}
    record(system, request=request)
    publish(system)
    reads = ReadService(system[0], system[2], system[1])
    hit = reads.read("sessions.list", {"client_session_id": "s", "q": "needle😀", "order": "recent_input"})
    assert hit["data"]["items"][0]["input_preview"] == "a"*256
    assert hit["data"]["items"][0]["preview_basis"] == "new_input"
    assert reads.read("sessions.list", {"client_session_id": "s", "q": "missing"})["data"]["items"] == []


def test_summary_and_timing_dispatch_share_signer_and_membership(system):
    record(system)
    record(system, stamp=1780185600000001)
    publish(system)
    reads = ReadService(system[0], system[2], system[1])
    summary = reads.read("steps.list", {"client_session_id": "s"})
    assert all(row["membership"] == "computed" and row["session_id"] for row in summary["data"]["items"])
    first = reads.read("steps.list", {"client_session_id": "s", "fields": "timing", "limit": 1})
    second = reads.read("steps.list", {"cursor": token(first)})
    assert first["data"]["rows"][0][0] != second["data"]["rows"][0][0]
    assert second["data"]["fields"] == "timing"


def test_change_table_counts_the_actual_job_link_and_keeps_every_step(system):
    ids = [record(system, stamp=1780185600000000+n).step_id for n in range(37)]
    publish(system)
    args = {"client_session_id": "s", "fields": "changes", "limit": 16, "max_bytes": 4096}
    ordinary = system[3].read("steps.list", args)
    assert len(ordinary["data"]["rows"]) == 16 and ordinary["next"]["page"]
    # Enough for the direct cursor, not for a cursor containing the job id.
    budget = len(canonical(ordinary)) + 12
    manager, reads = assemble(system)
    try:
        page = reads.read("steps.list", args | {"max_bytes": budget})
        assert page["data"]["job"] and len(canonical(page)) <= budget
        assert manager.wait_idle(20)
        seen, sizes = [], []
        while page["next"]["page"]:
            assert len(sizes) < len(ids)
            page = reads.read("steps.list", {"cursor": token(page)})
            assert len(canonical(page)) <= budget
            table = page["data"]
            sizes.append(len(table["rows"]))
            seen.extend(table["dictionaries"]["step_ids"][row[0]] for row in table["rows"])
            assert page["coverage"]["selected"] == len(ids)
        assert sizes[0] < 16 and seen == ids[::-1]
    finally:
        manager.close()


def test_single_item_that_only_fits_with_direct_cursor_fails_explicitly(system):
    for n in range(2):
        record(system, session="budget-"+str(n), stamp=1780185600000000+n,
               request={"model": "m", "messages": [{"role": "user", "content": "x"*256}]})
    publish(system)
    args = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z", "limit": 1}
    ordinary = system[3].read("sessions.list", args)
    assert ordinary["next"]["page"]
    budget = len(canonical(ordinary)) + 12
    manager, reads = assemble(system)
    try:
        pending = reads.read("sessions.list", args | {"max_bytes": budget})
        jid = pending["data"]["job"]["job_id"]
        assert len(canonical(pending)) <= budget and manager.wait_idle(20)
        assert manager.get(jid)["state"] == "failed"
        with pytest.raises(AppError) as exc:
            reads.read("sessions.list", {"cursor": token(pending)})
        assert exc.value.code == "input_too_large"
    finally:
        manager.close()

"""Client-session lookup must skip unrelated facts and keep frozen membership."""
from ccwa.query.reads import ReadService
from ccwa.store.read_session import read_records
from test_timeline_store import system, record, publish


def test_client_session_key_limits_fact_reads_and_pins_publication(system):
    a = record(system, session="wanted")
    record(system, session="unrelated")
    b = record(system, session="wanted")
    publish(system)
    reads = ReadService(system[0], system[2], system[1])
    context, *_ = reads.timeline.context("sessions.list", {"client_session_id": "wanted"})
    rows = read_records(system[0], context)
    assert {row["step_id"] for row in rows} == {a.step_id, b.step_id}
    record(system, session="wanted")
    publish(system)
    assert {row["step_id"] for row in read_records(system[0], context)} == {a.step_id, b.step_id}
    fresh, *_ = reads.timeline.context("sessions.list", {"client_session_id": "wanted"})
    assert len(read_records(system[0], fresh)) == 3
    absent, *_ = reads.timeline.context("sessions.list", {"client_session_id": "absent"})
    assert read_records(system[0], absent) == []


def test_prepared_directory_returns_persisted_first_page_while_later_pages_build(system, monkeypatch):
    import asyncio
    import threading
    from ccwa.query.jobs import JobManager
    from ccwa.query.prepared_reads import execute_prepared
    for number in range(3):
        record(system, session=f"session-{number}")
    publish(system)
    jobs = JobManager(system[1])
    reads = ReadService(system[0], system[2], system[1], jobs=jobs)
    gate = threading.Event()
    completed = []
    original = reads.timeline.page_slice

    def page_slice(*args, job_link=None):
        if args[6] > 0:
            assert gate.wait(10)
        value, end = original(*args, job_link=job_link)
        completed.append((args[6], end, bool(job_link)))
        return value, end

    monkeypatch.setattr(reads.timeline, "page_slice", page_slice)
    monkeypatch.setattr(reads.timeline.jobs, "should_defer", lambda context: True)
    jobs.start()
    try:
        result = asyncio.run(execute_prepared(reads.read, "sessions.list", {
            "since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z", "limit": 1}, jobs, timeout=2))
        assert len(result["data"].get("items", [])) == 1
        assert result["next"]["page"]
        assert not jobs.wait_idle(.01)
        assert completed == [(0, 1, True)]
    finally:
        gate.set()
        jobs.close()

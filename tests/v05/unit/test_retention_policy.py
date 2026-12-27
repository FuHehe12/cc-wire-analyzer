"""Saved policy confirmation and automatic cleanup use real stores and jobs."""
from datetime import date, datetime, timezone
import json
import time

import pytest

from test_management import management
from test_query_reads import system
from ccwa.app.retention import RetentionPolicy
from ccwa.app.settings import Settings
from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef


def old_record(raw, day="2026-06-01"):
    stamp = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()*1_000_000)
    handle = raw.begin({"line_id": "synthetic", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "started_utc_us": stamp})
    raw.offer(handle, "request", b'{"messages":[]}')
    raw.finish(handle)
    raw.flush()
    return handle


def policy(manager, tmp_path):
    settings = Settings(tmp_path, None, lambda: None,
        writer=lambda path, value, sid: path.write_text(json.dumps(value), encoding="utf-8")).start()
    result = RetentionPolicy(settings, manager, today=lambda: date(2026, 7, 1))
    settings.retention_preview = result.validate_save
    manager.delete_guard = result.deletion_guard
    return result, settings


def settled(manager, job_id):
    deadline = time.monotonic()+5
    while time.monotonic() < deadline:
        job = manager.jobs.get(job_id)
        if job["state"] not in {"queued", "running"}:
            return job
        time.sleep(.01)
    raise AssertionError("retention job did not settle")


def test_retention_preview_rechecks_annotations_and_days_before_saving(management, tmp_path):
    first = old_record(management.raw)
    old_record(management.raw, "2026-06-25")
    service, settings = policy(management, tmp_path)
    changes = {"retention": {"retention_days": 7, "cache_days": 7}}
    before = service.preview(7, 0)
    assert before["annotation_impact"] == {"stars": 0, "step_notes": 0, "thread_notes": 0}
    management.artifacts.save_annotation(first.step_id, expected_revision=0, star=True, note="keep")
    with pytest.raises(AppError) as error:
        settings.save(0, changes, before["preview_token"])
    assert error.value.code == "revision_conflict"
    after = service.preview(7, 0)
    assert after["annotation_impact"] == {"stars": 1, "step_notes": 1, "thread_notes": 0}
    service.today = lambda: date(2026, 7, 2)
    with pytest.raises(AppError) as error:
        settings.save(0, changes, after["preview_token"])
    assert error.value.code == "revision_conflict"
    assert settings.view()["revision"] == 0


def test_shortening_requires_fixed_preview_and_preserves_settings_on_failure(management, tmp_path):
    old_record(management.raw)
    service, settings = policy(management, tmp_path)
    changes = {"retention": {"retention_days": 7, "cache_days": 7}}
    with pytest.raises(AppError) as caught:
        settings.save(0, changes)
    assert caught.value.code == "revision_conflict"
    assert settings.view()["revision"] == 0
    preview = service.preview(7, 0)
    assert preview["count"] == 1 and preview["bytes"] > 0
    old_record(management.raw, "2026-06-02")
    with pytest.raises(AppError) as caught:
        settings.save(0, changes, preview["preview_token"])
    assert caught.value.code == "revision_conflict"
    preview = service.preview(7, 0)
    assert settings.save(0, changes, preview["preview_token"])["revision"] == 1
    assert len(management.raw.get_days()) == 2  # Saving only changes policy.
    settings.save(1, {"retention": {"retention_days": 0, "cache_days": 7}})
    service.tick()
    assert service.last_job is None


def test_automatic_deletion_is_durable_and_keeps_imports(management, tmp_path):
    local = old_record(management.raw)
    service, _ = policy(management, tmp_path)
    service.tick()
    result = settled(management, service.last_job)
    assert result["state"] == "succeeded", result
    assert management.raw.get_days() == []
    # The same exported source day is imported read-only and excluded thereafter.
    from ccwa.store import CaptureStore
    from ccwa.store.bundle import BundleManager
    source = CaptureStore(tmp_path/"foreign").start()
    try:
        handle = old_record(source)
        bundle = tmp_path/"foreign.ccwa"
        BundleManager(source).export([DayRef(source.source_id, handle.day)], bundle)
    finally:
        source.close()
    preview = management.bundles.preview(bundle)
    management.bundles.confirm(preview["preview_token"])
    service.next_check = 0
    service.tick()
    assert len(management.raw.get_days()) == 1
    assert management.raw.get_days()[0]["storage_class"] == "imported"


def test_snapshot_lease_defers_automatic_delete(management, tmp_path):
    handle = old_record(management.raw)
    day = DayRef(management.raw.source_id, handle.day)
    snapshot = management.derived.freeze({}, "steps.list", "ingest_desc", [day])
    service, _ = policy(management, tmp_path)
    service.tick()
    result = settled(management, service.last_job)
    assert result["state"] == "failed" and result["error"]["code"] == "day_busy", result
    assert len(management.raw.get_days()) == 1
    management.derived.release_snapshot(snapshot["snapshot_id"])
    service.next_check = 0
    service.tick()
    assert settled(management, service.last_job)["state"] == "succeeded"


def test_policy_edit_invalidates_queued_cleanup(management, tmp_path):
    old_record(management.raw)
    service, settings = policy(management, tmp_path)
    with settings.lock:
        service.tick()
        settings.save(0, {"retention": {"retention_days": 0, "cache_days": 7}})
    result = settled(management, service.last_job)
    assert result["state"] == "failed" and result["error"]["code"] == "revision_conflict", result
    assert len(management.raw.get_days()) == 1


@pytest.mark.parametrize("automatic", [False, True], ids=["preview", "retention"])
def test_new_content_snapshot_survives_removal_of_obsolete_timeline_dependency(
        system, management, tmp_path, automatic):
    from test_query_reads import read, replay
    from test_timeline_store import record

    old = record(system, session="old")
    kept = record(system, session="kept", stamp=int(datetime(2026, 6, 30, tzinfo=timezone.utc).timestamp()*1e6))
    replay(system)
    raw, _, store = system[:3]
    ref = DayRef(raw.source_id, old.day)
    if automatic:
        service, _ = policy(management, tmp_path)
        service.tick()
        assert settled(management, service.last_job)["state"] == "succeeded"
    else:
        preview = management.bundles.preview_delete([ref])
        management.bundles.confirm_delete(preview["preview_token"])
    assert [d["day"] for d in raw.get_days()] == [kept.day]
    outline = read(system, "steps.get", path={"id": kept.step_id})
    snapshot = outline["snapshot_id"]
    part = next(p for p in outline["data"]["parts"] if p["direction"] == "response" and p["kind"] == "text")
    result = read(system, "steps.part", {"snapshot_id": snapshot, "field": part["field"]},
                  {"id": kept.step_id, "part": part["part_id"]})
    assert result["data"]["text"] == part["preview"] == "answer"
    assert result["snapshot_id"] == snapshot
    frozen = store.get_snapshot(snapshot)
    assert "protocol" in frozen["capabilities"] and "timeline" not in frozen["capabilities"]
    assert outline["data"]["step"]["session_id"] is None
    with pytest.raises(AppError) as denied:
        read(system, "sessions.list", {"snapshot_id": snapshot})
    assert denied.value.code == "capability_unavailable"


def test_removed_dependency_does_not_revalidate_old_snapshot_when_day_reappears(system, management):
    from test_query_reads import replay
    from test_timeline_store import record

    old = record(system, session="earlier")
    kept = record(system, session="later", stamp=1780271999999999)
    replay(system)
    raw, _, store = system[:3]
    frozen = store.freeze({}, "steps.get", "ingest_seq_desc", [DayRef(raw.source_id, kept.day)])
    assert "timeline" in frozen["capabilities"]
    assert all(d["day"] != old.day for d in frozen["resolved_days"])
    assert any(d["day"] == old.day for d in frozen["cache_generation"][0]["generation_ref"]["raw_watermarks"])
    preview = management.bundles.preview_delete([DayRef(raw.source_id, old.day)])
    management.bundles.confirm_delete(preview["preview_token"])
    replacement = record(system, session="different")
    assert replacement.day == old.day and replacement.step_id != old.step_id
    with pytest.raises(AppError) as expired:
        store.get_snapshot(frozen["snapshot_id"])
    assert expired.value.code == "cursor_expired"


def test_day_boundary_uses_capture_timezone(management, tmp_path, monkeypatch):
    import ccwa.app.retention as module
    fixed = datetime(2026, 9, 27, 20, 0, tzinfo=timezone.utc)
    class Clock:
        @staticmethod
        def now(zone):
            return fixed.astimezone(zone)
    monkeypatch.setattr(module, "datetime", Clock)
    _, settings = policy(management, tmp_path)
    management.raw.capture_timezone = "Asia/Shanghai"
    assert RetentionPolicy(settings, management).today() == date(2026, 9, 28)
    management.raw.capture_timezone = "America/Los_Angeles"
    assert RetentionPolicy(settings, management).today() == date(2026, 9, 27)


def test_snapshot_other_day_protects_its_raw_watermark_dependency(management, tmp_path):
    from ccwa.query.workers import ReplayWorkers
    from ccwa.query.timeline_workers import TimelinePublisher
    old = old_record(management.raw, "2026-06-01")
    new = old_record(management.raw, "2026-06-30")
    worker = ReplayWorkers(management.raw, management.derived, lambda: None)
    staged = [worker.replay_day(item) for item in management.raw.get_watermarks()]
    TimelinePublisher(management.raw, management.derived).refresh(staged)
    snapshot = management.derived.freeze({}, "steps.list", "ingest_desc", [DayRef(management.raw.source_id, new.day)])
    assert any(item["day"] == old.day for root in snapshot["cache_generation"] for item in root["generation_ref"]["raw_watermarks"])
    service, _ = policy(management, tmp_path)
    service.tick()
    result = settled(management, service.last_job)
    assert result["state"] == "failed" and result["error"]["code"] == "day_busy", result
    assert len(management.raw.get_days()) == 2

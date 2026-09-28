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

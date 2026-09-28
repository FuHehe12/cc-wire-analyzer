"""Management jobs use real files and transactions with frozen source content."""
import hashlib
import time
from uuid import uuid4

import pytest

from test_query_reads import system, record, replay
from ccwa.query.jobs import JobManager
from ccwa.query.management import ManagementService
from ccwa.query.management_contracts import register_management
from ccwa.query.registry import Registry
from ccwa.core.schema import validate_json


@pytest.fixture
def management(system):
    raw, artifacts, derived, reads, _ = system
    jobs = JobManager(artifacts)
    manager = ManagementService(raw, derived, artifacts, jobs, reads).start()
    jobs.start()
    yield manager
    jobs.close()


def apply(manager, operation, body, *, path=None, key=None):
    registry = Registry()
    register_management(registry, manager.execute)
    spec = registry.get(operation)
    validate_json(dict(spec.input_schema), body)
    reservation = manager.artifacts.idem_begin("ui", operation, key or str(uuid4()), {"body": body, "path": path or {}})
    value = manager.apply(operation, {"_body": body, "_context": {"reservation": reservation,
        "owner": "test-ui", "path": path or {}}})
    validate_json(dict(spec.output_schema), value)
    return value, reservation


def done(manager, job):
    deadline = time.monotonic()+8
    while time.monotonic() < deadline:
        value = manager.jobs.get(job["job_id"])
        if value["state"] in ("succeeded", "failed", "cancelled", "interrupted"):
            assert value["state"] == "succeeded", value
            return value["result_ref"]
        time.sleep(.01)
    pytest.fail("Management job did not complete")


def snapshot(manager, system):
    step = record(system[0], "🙂原文"*15000)
    replay(system)
    outline = manager.reads.read("steps.get", {"_context": {"path": {"id": step}}})["data"]
    part = next(item for item in outline["parts"] if item["kind"] == "text")
    value, reservation = apply(manager, "ui.snapshots.create", {"step_id": step,
        "parts": [{"part_id": part["part_id"], "field": part["field"]}], "name": "synthetic", "note": "", "tags": ["test"]})
    assert manager.artifacts.idem_begin("ui", reservation.operation, reservation.key,
        {"body": {"step_id": step, "parts": [{"part_id": part["part_id"], "field": part["field"]}],
            "name": "synthetic", "note": "", "tags": ["test"]}, "path": {}}).state == "replay"
    return value


def test_snapshot_copy_export_import_preview_and_delete(management, system):
    value = snapshot(management, system)
    sid = value["prompt_snapshot_id"]
    original = b"".join(management.snapshots.iter_content(sid, "0"))
    assert hashlib.sha256(original).hexdigest() == value["sections"][0]["content_hash"]
    exported, reservation = apply(management, "ui.snapshots.export", {"ids": [sid]})
    result = done(management, exported)
    bundle = management.transfers.download(result["download_id"])["path"].read_bytes()
    upload = management.transfers.upload_chunk(None, f"bytes 0-{len(bundle)-1}/{len(bundle)}", hashlib.sha256(bundle).hexdigest(), bundle)
    preview_job, _ = apply(management, "ui.snapshots.import.preview", {"upload_id": upload["upload_id"]})
    preview = done(management, preview_job)["preview"]
    assert preview["can_commit"]
    imported, _ = apply(management, "ui.snapshots.import", {"preview_token": preview["preview_token"]})
    assert done(management, imported)["already_imported"] == 1
    report, _ = apply(management, "ui.snapshots.delete.preview", {"ids": [sid]})
    deleted, _ = apply(management, "ui.snapshots.delete", {"preview_token": report["preview_token"]})
    assert done(management, deleted)["deleted"] == 1
    assert management.snapshots.list() == []


def test_annotation_commits_with_its_idempotency_response(management, system):
    step = record(system[0])
    current = management.apply("ui.annotation.get", {"_context": {"path": {"id": step}}})
    assert current["revision"] == 0 and current["note"] == ""
    body = {"expected_revision": 0, "star": True, "note": "synthetic"}
    value, reservation = apply(management, "ui.annotation.save", body, path={"id": step})
    stored = management.artifacts.idem_begin("ui", reservation.operation, reservation.key, {"body": body, "path": {"id": step}})
    assert stored.state == "replay"
    assert stored.response == {"status": 200, "data": value}
    assert management.artifacts.get_annotation(step)["revision"] == 1
    updated, _ = apply(management, "ui.annotation.save", {"expected_revision": 1, "star": False}, path={"id": step})
    assert updated["note"] == "synthetic" and updated["star"] is False
    current = management.apply("ui.annotation.get", {"_context": {"path": {"id": step}}})
    assert current == updated


def test_storage_export_has_verified_controlled_download(management, system):
    record(system[0])
    day = system[0].get_days()[0]
    job, _ = apply(management, "ui.storage.export", {"source_id": day["source_id"], "dates": [day["day"]]})
    exported = done(management, job)
    download = management.transfers.download(exported["download_id"])
    assert hashlib.sha256(download["path"].read_bytes()).hexdigest() == exported["sha256"]
    assert exported["download_url"].startswith("/api/ui/downloads/")


def test_storage_delete_reuses_the_public_job_reservation(management, system):
    from ccwa.store.db import opened
    record(system[0])
    day = system[0].get_days()[0]
    preview, _ = apply(management, "ui.storage.delete.preview", {"source_id": day["source_id"], "dates": [day["day"]]})
    job, reservation = apply(management, "ui.storage.delete", {"preview_token": preview["preview_token"]})
    done(management, job)
    with opened(system[0].catalog.path, readonly=True) as connection:
        row = connection.execute("SELECT principal_scope,operation,idempotency_key FROM maintenance_intents WHERE job_id=?", (job["job_id"],)).fetchone()
    assert tuple(row) == ("ui", "ui.storage.delete", reservation.key)
    with opened(management.artifacts.path, readonly=True) as connection:
        assert connection.execute("SELECT count(*) FROM idempotency_records WHERE principal_scope='service' AND operation_id='ui.storage.delete'").fetchone()[0] == 0

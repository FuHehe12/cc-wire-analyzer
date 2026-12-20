"""Resumption, cross-source identity and bounded scans beyond 10,000 synthetic rows."""
from urllib.parse import parse_qs, urlsplit
import time

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.discovery_service import DiscoveryService
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.store.bundle import BundleManager
from ccwa.store.recorder import CaptureStore
from test_discovery import discovery, checked, complete, pages
from test_analysis_queries import RANGE, cursor, request
from test_timeline_store import system, record, publish


def test_ui_facet_retry_resumes_atomic_counts_and_job_result_reopens(system, discovery, monkeypatch):
    for value in ("a", "b", "c"):
        record(system, request=request(model=value))
    publish(system)
    monkeypatch.setattr(discovery, "should_defer", lambda context: True)
    original, calls = discovery.reads.project, [0]
    def project(*args):
        calls[0] += 1
        if calls[0] == 2:
            raise AppError("busy")
        return original(*args)
    monkeypatch.setattr(discovery.reads, "project", project)
    pending = checked(discovery, "ui.filters.get", RANGE | {"fields": ["model"]})
    assert discovery.jobs.wait_idle(20)
    job = discovery.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "failed"
    with pytest.raises(AppError) as error:
        discovery.jobs._execute("jobs.get", {"_context": {"principal": "shared", "path": {"id": job["job_id"]}}})
    assert error.value.code == "capability_required"
    discovery.jobs.retry(job["job_id"], expected_revision=job["revision"])
    assert discovery.jobs.wait_idle(20)
    job = discovery.jobs.get(job["job_id"])
    assert job["state"] == "succeeded"
    values = parse_qs(urlsplit(job["result_ref"]["read_link"]).query)
    params = {key: value if key == "fields" else value[0] for key, value in values.items()}
    fresh = DiscoveryService(ReadService(system[0], system[2], system[1]), JobManager(system[1])).start()
    result = checked(fresh, "ui.filters.get", params)
    assert "job" not in result["data"] and result["coverage"]["scanned"] == 3
    assert sum(item["count"] for item in result["data"]["facets"][0]["items"]) == 3


def test_actual_import_preserves_source_identity_and_source_filter(system, discovery, tmp_path):
    local = record(system, request=request(model="local-model"))
    foreign = CaptureStore(tmp_path/"foreign-capture").start()
    try:
        imported = record((foreign,), request=request(model="foreign-model"))
        bundle = tmp_path/"synthetic.ccwa"
        BundleManager(foreign).export([DayRef(foreign.source_id, imported.day)], bundle)
        manager = BundleManager(system[0], system[1])
        preview = manager.preview(bundle)
        manager.confirm(preview["preview_token"])
    finally:
        foreign.close()
    publish(system)
    first = complete(discovery, "sources.list", {"source": "all", "limit": 1})
    sources = [item for page in pages(discovery, "sources.list", first) for item in page["data"]["items"]]
    assert {item["source_id"] for item in sources} == {str(local.key.source_id), str(imported.key.source_id)}
    assert sorted(item["local"] for item in sources) == [False, True]
    selected = complete(discovery, "sources.list", {"source": str(imported.key.source_id)})
    assert len(selected["data"]["items"]) == 1 and selected["data"]["items"][0]["step_count"] == 1
    dates = complete(discovery, "sources.dates", {}, {"id": str(imported.key.source_id)})
    assert dates["data"]["items"][0]["storage_class"] == "imported"


def test_count_continuation_is_cumulative_and_not_capped_at_10000(system, discovery, monkeypatch):
    handle = record(system)
    publish(system)
    baseline = discovery.reads.read("steps.list", RANGE)
    original = system[0].get_exchange(handle.step_id)
    context = system[2].get_snapshot(baseline["snapshot_id"])
    row = discovery.reads.project(original, context)
    sizes = []
    def records(raw, older, current, *, before, limit):
        top = 10005 if before is None else before["ingest_seq"]-1
        data = [{"ingest_seq": value, "ready_catalog_revision": value} for value in range(top, max(0, top-limit), -1)]
        sizes.append(len(data))
        return data
    monkeypatch.setattr("ccwa.query.discovery_changes.new_records", records)
    monkeypatch.setattr(discovery.reads, "project", lambda *args: row)
    first = checked(discovery, "ui.steps.changes", {"snapshot_id": baseline["snapshot_id"]})
    results = list(pages(discovery, "ui.steps.changes", first))
    assert len(results) >= 2 and not results[0]["data"]["complete"]
    assert results[-1]["data"]["new_count"] == 10005 and results[-1]["data"]["complete"]
    assert results[-1]["data"]["pending_count"] == 0 and max(sizes) == 16
    assert [result["data"]["new_count"] for result in results] == sorted(result["data"]["new_count"] for result in results)
    with pytest.raises(AppError) as error:
        discovery.read("ui.steps.changes", {"cursor": cursor(first["next"]["page"]), "snapshot_id": first["snapshot_id"]})
    assert error.value.code == "cursor_mismatch"


def test_facets_10005_streamed_inputs_and_5001_candidates_use_disk_pages(system, discovery, monkeypatch):
    handle = record(system)
    publish(system)
    template = system[0].get_exchange(handle.step_id)
    context, *_ = discovery.context("ui.filters.get", RANGE)
    row, predicate, parsed, root = discovery.reads.project(template, context)
    sizes = []
    def records(raw, frozen, *, limit, before_ingest_seq):
        top = 10005 if before_ingest_seq is None else before_ingest_seq-1
        values = [{"ingest_seq": number} for number in range(top, max(0, top-limit), -1)]
        sizes.append(len(values))
        return values
    def project(record, frozen, compact):
        assert compact
        value = {"ingest_seq": record["ingest_seq"], "model": f"synthetic-{record['ingest_seq'] % 5001:04}"}
        return row | value, predicate | value, parsed, root
    monkeypatch.setattr("ccwa.query.discovery_scan.read_records", records)
    monkeypatch.setattr(discovery.reads, "project", project)
    monkeypatch.setattr(discovery, "should_defer", lambda context: True)
    started = time.monotonic()
    pending = checked(discovery, "ui.filters.get", RANGE | {"fields": ["model"], "limit": 500, "max_bytes": 1048576})
    assert discovery.jobs.wait_idle(60)
    job = discovery.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "succeeded", job
    first = checked(discovery, "ui.filters.get", {"cursor": cursor(pending["next"]["page"])})
    values = [item for page in pages(discovery, "ui.filters.get", first) for facet in page["data"]["facets"] for item in facet["items"]]
    assert len(values) == 5001 and sum(item["count"] for item in values) == 10005
    assert values == sorted(values, key=lambda item: (-item["count"], item["value"]))
    assert max(sizes) == 16
    print({"synthetic_inputs": 10005, "facet_candidates": len(values), "seconds": round(time.monotonic()-started, 2)})

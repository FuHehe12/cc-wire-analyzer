"""Large synthetic scan streams into real result SQLite without a 10k cutoff."""
import time
from urllib.parse import parse_qs, urlsplit

from ccwa.core.schema import json_value, validate_json
from ccwa.query.analysis_contracts import register_analysis
from ccwa.query.registry import Registry
from test_analysis_queries import analysis, RANGE, checked, cursor, pages
from test_timeline_store import system, record, publish


def test_10005_streamed_steps_and_5001_groups_paginate_from_disk(system, analysis, monkeypatch):
    handle = record(system)
    publish(system)
    template = system[0].get_exchange(handle.step_id)
    context, *_ = analysis.context("stats.get", RANGE)
    base, predicate, parsed, root = analysis.reads.project(template, context)
    batch_sizes = []
    def records(raw, frozen, *, limit, before_ingest_seq, facts=None):
        top = min(10005, before_ingest_seq-1) if before_ingest_seq is not None else 10005
        result = [{"ingest_seq": number, "step_id": handle.step_id} for number in range(top, max(0, top-limit), -1)]
        batch_sizes.append(len(result))
        return result
    def project(item, frozen, compact=False, **kwargs):
        number = item["ingest_seq"]
        row = base | {"ingest_seq": number, "model": f"synthetic-{number % 5001}"}
        return row, predicate | row, parsed, root
    monkeypatch.setattr("ccwa.query.analysis_scan.read_records", records)
    monkeypatch.setattr(analysis.reads, "project", project)
    monkeypatch.setattr(analysis, "should_defer", lambda *args: True)
    started = time.monotonic()
    pending = checked(analysis, "stats.get", RANGE | {"limit": 500, "max_bytes": 1048576})
    assert analysis.jobs.wait_idle(180)
    job = analysis.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "succeeded", job
    first = checked(analysis, "stats.get", {"cursor": cursor(pending["next"]["page"])})
    count, group_count = 0, 0
    for result in pages(analysis, "stats.get", first):
        assert result["data"]["totals"]["step_count"] == 10005
        count += sum(group["step_count"] for group in result["data"]["groups"])
        group_count += len(result["data"]["groups"])
    assert count == 10005 and group_count == 5001
    assert max(batch_sizes) == 16
    print({"synthetic_scan_steps": count, "disk_groups": group_count, "max_input_batch": max(batch_sizes),
           "elapsed_seconds": round(time.monotonic()-started, 2)})

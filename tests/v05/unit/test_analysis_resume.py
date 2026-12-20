"""Atomic resumable aggregation, independent writers and evidence failure boundaries."""
import hashlib
import json
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import pytest

from ccwa.analysis.radar import observe_headers, association
from ccwa.core.errors import AppError
from ccwa.query.jobs import JobInterrupted
from ccwa.store.analysis_cache import AnalysisCache
from ccwa.query.analysis_service import AnalysisService
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.query.cursors import canonical
from test_analysis_queries import analysis, completed, checked, cursor, pages, request, RANGE
from test_timeline_store import system, record, publish


def test_failed_scan_resumes_committed_steps_without_duplicate_counts(system, analysis, monkeypatch):
    for number in range(3):
        record(system, stamp=1780185599000000+number, request=request(model=str(number)))
    publish(system)
    monkeypatch.setattr(analysis, "should_defer", lambda *args: True)
    original = analysis.reads.project
    calls = [0]
    def failing(*args, **kwargs):
        calls[0] += 1
        if calls[0] == 2:
            raise AppError("busy")
        return original(*args, **kwargs)
    monkeypatch.setattr(analysis.reads, "project", failing)
    pending = checked(analysis, "stats.get", RANGE)
    assert analysis.jobs.wait_idle(20)
    job = analysis.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "failed"
    analysis.jobs.retry(job["job_id"], expected_revision=job["revision"])
    assert analysis.jobs.wait_idle(20)
    assert analysis.jobs.get(job["job_id"])["state"] == "succeeded"
    result = checked(analysis, "stats.get", {"cursor": cursor(pending["next"]["page"])})
    assert result["coverage"]["scanned"] == 3
    assert result["data"]["totals"]["step_count"] == 3
    assert sum(group["step_count"] for group in result["data"]["groups"]) == 3


def test_independent_analysis_writer_does_not_block_new_query_admission(tmp_path):
    cache = AnalysisCache(SimpleNamespace(path=tmp_path/"artifacts.sqlite", clock_us=lambda: 100)).start()
    a = cache.create({}, {}, 200)
    with cache.batch(a) as first:
        first.put("items", "a", {})
        b = cache.create({}, {}, 200)
        with cache.batch(b) as second:
            second.put("items", "b", {})
    assert cache.count(a, "items") == cache.count(b, "items") == 1


def test_actual_raw_corruption_is_separate_from_protocol_extension(system, analysis):
    handle = record(system)
    publish(system)
    with sqlite3.connect(system[0].root/"local"/handle.day/"raw.sqlite") as connection:
        connection.execute("UPDATE body_chunks SET stored_bytes=x'00' WHERE chunk_id IN (SELECT chunk_id FROM body_ranges WHERE direction='response')")
    result = completed(analysis, "unknowns.list", {"category": "corrupt_raw"})
    assert not result["coverage"]["complete"]
    assert result["data"]["items"][0]["reason_code"] == "integrity_failed:response"
    assert result["data"]["items"][0]["responsibility"] == "undetermined"


def test_header_association_has_denominators_and_small_sample_is_unknown(tmp_path):
    cache = AnalysisCache(SimpleNamespace(path=tmp_path/"artifacts.sqlite", clock_us=lambda: 100)).start()
    run = cache.create({}, {}, 200)
    state = {"summary": {}}
    header = {"headers": {"request": [{"name": "anthropic-beta", "value_safe": "synthetic-feature"}]}}
    no_header = {"headers": {"request": []}}
    extension_only = {"unknowns": [{"kind": "header_extension"}]}
    with cache.batch(run) as batch:
        observe_headers(batch, state, header, extension_only)
    row = cache.rows(run, "correlations")[0]["data"]
    small = association(row, state["summary"])
    assert small["state"] == "insufficient_sample" and small["lift"] is None
    assert small["baseline_numerator"] == 0  # header marker cannot correlate with itself
    with cache.batch(run) as batch:
        for _ in range(9):
            observe_headers(batch, state, header, {"unknowns": [{"kind": "content"}]})
        for _ in range(10):
            observe_headers(batch, state, no_header, {"unknowns": []})
    row = cache.rows(run, "correlations")[0]["data"]
    measured = association(row, state["summary"])
    assert measured["lift"] == 2 and measured["numerator"] == 9 and measured["denominator"] == 10
    assert measured["baseline_numerator"] == 9 and measured["baseline_denominator"] == 20


def test_comparison_snapshot_survives_source_absence_and_registered_dates(system, analysis):
    def saved(text):
        encoded = text.encode()
        section = {"section_id": "0", "part_id": "system", "field": "text", "kind": "text", "source_refs": [],
            "content_hash": hashlib.sha256(encoded).hexdigest(), "utf8_bytes": len(encoded), "unicode_chars": len(text)}
        return analysis.snapshots.create(name="synthetic", sections=[section], content=lambda section: [encoded])["prompt_snapshot_id"]
    first, second = saved("日期 2026-09-27"), saved("日期 2027-10-28")
    result = completed(analysis, "compare.get", {"a": "snapshot:"+first, "b": second, "part": "system"})
    assert not result["data"]["raw_equal"] and result["data"]["normalized_equal"]
    with pytest.raises(AppError):
        analysis.read("compare.get", {"a": "../private", "b": second})


def test_empty_analysis_results_are_complete_not_pending(system, analysis):
    for operation, params in (("stats.get", {}), ("errors.list", {}), ("unknowns.list", {}), ("search.list", {"q": "anything"})):
        result = checked(analysis, operation, RANGE | params)
        assert "job" not in result["data"]
        assert result["coverage"]["selected"] == 0 and result["coverage"]["complete"]


def test_completed_job_link_reopens_without_previous_cursor_signing_key(system, analysis, monkeypatch):
    record(system, request=request(model="synthetic-a"))
    record(system, request=request(model="synthetic-b"))
    publish(system)
    monkeypatch.setattr(analysis, "should_defer", lambda *args: True)
    pending = checked(analysis, "stats.get", RANGE | {"limit": 1})
    assert analysis.jobs.wait_idle(20)
    job = analysis.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "succeeded"
    link = job["result_ref"]["read_link"]
    values = parse_qs(urlsplit(link).query)
    assert "cursor" not in values
    arguments = {key: value if key == "group_by" else value[0] for key, value in values.items()}
    fresh = AnalysisService(ReadService(system[0], system[2], system[1]), JobManager(system[1]),
                            snapshots=analysis.snapshots).start()
    result = checked(fresh, "stats.get", arguments | {"limit": 1})
    assert "job" not in result["data"]
    assert result["snapshot_id"] == job["result_ref"]["snapshot_id"]
    assert sum(len(page["data"]["groups"]) for page in pages(fresh, "stats.get", result)) == 2
    assert fresh.cache.completed({"operation": "stats.get", "options": {"group_by": ["model"]},
        "path": {}, "snapshot_id": result["snapshot_id"]}) == job["result_ref"]["run_id"]


def test_expired_comparison_trial_resumes_from_the_same_frozen_inputs(system, analysis, monkeypatch):
    from ccwa.query.analysis_service import Trial

    first = record(system, request=request(system="before"))
    second = record(system, request=request(system="after"))
    publish(system)
    original = Trial.checkpoint

    def expire(trial, *args, **kwargs):
        trial.deadline = 0
        return original(trial, *args, **kwargs)

    monkeypatch.setattr(Trial, "checkpoint", expire)
    args = {"a": first.step_id, "b": second.step_id, "part": "system"}
    pending = checked(analysis, "compare.get", RANGE | args)
    assert pending["coverage"]["reasons"] == ["scan_pending"]
    assert analysis.jobs.wait_idle(20)
    job = analysis.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "succeeded"
    assert job["result_ref"]["snapshot_id"] == pending["snapshot_id"]
    result = checked(analysis, "compare.get", {"cursor": cursor(pending["next"]["page"])})
    assert result["snapshot_id"] == pending["snapshot_id"]
    assert result["data"]["a_ref"] == first.step_id and result["data"]["b_ref"] == second.step_id
    assert result["data"]["changes"] and not result["data"]["raw_equal"]


def test_small_q11_q12_q13_q14_responses_fit_one_call_budget(system, analysis):
    step = record(system, request=request("search target", system="unchanged", extension={"new": True}),
        response={"type": "error", "error": {"type": "overloaded_error", "message": "synthetic failure"}})
    publish(system)
    cases = (("search.list", {"q": "target"}, 16384), ("errors.list", {}, 16384),
        ("unknowns.list", {"category": "unknown_field"}, 16384),
        ("compare.get", {"a": step.step_id, "b": step.step_id, "part": "system"}, 32768))
    for operation, params, budget in cases:
        result = checked(analysis, operation, RANGE | params)
        assert "job" not in result["data"], operation
        assert result["next"]["page"] is None
        assert len(canonical(result)) <= budget


def test_equal_concatenated_snapshot_text_does_not_hide_section_boundary_change(system, analysis):
    def saved(texts):
        sections = [{"section_id": str(index), "part_id": "system", "field": "text", "kind": "text", "source_refs": [],
            "content_hash": hashlib.sha256(text.encode()).hexdigest(), "utf8_bytes": len(text), "unicode_chars": len(text)}
            for index, text in enumerate(texts)]
        return analysis.snapshots.create(name="synthetic", sections=sections,
            content=lambda section: [texts[int(section["section_id"])].encode()])["prompt_snapshot_id"]
    first, second = saved(["ab", "c"]), saved(["a", "bc"])
    result = completed(analysis, "compare.get", {"a": first, "b": second, "part": "system"})
    assert not result["data"]["raw_equal"] and not result["data"]["normalized_equal"]
    assert result["data"]["changes"] == [{"kind": "structure", "reason": "section_boundaries_differ"}]


def test_empty_known_system_and_tools_is_not_a_missing_part(system, analysis):
    first = record(system, request=request("first"))
    second = record(system, request=request("second"))
    third = record(system, request=request("third", system="added"))
    publish(system)
    args = {"a": first.step_id, "b": second.step_id, "part": "system_and_tools"}
    both = completed(analysis, "compare.get", args)["data"]
    assert both["sections"] == {"a": 0, "b": 0} and both["raw_equal"]
    changed = completed(analysis, "compare.get", args | {"b": third.step_id})["data"]
    assert not changed["raw_equal"] and changed["sections"] == {"a": 0, "b": 1}
    with pytest.raises(AppError) as error:
        analysis.read("compare.get", RANGE | args | {"part": "missing-part"})
    assert error.value.code == "not_found"


def test_missing_tool_evidence_cannot_compare_as_an_empty_list(system, analysis):
    left = record(system, request=request(tools={"bad": True}))
    right = record(system, request=request(tools=[]))
    publish(system)
    with pytest.raises(AppError) as error:
        analysis.read("compare.get", RANGE | {"a": left.step_id, "b": right.step_id, "part": "system_and_tools"})
    assert error.value.code == "source_unavailable"


def interrupted_response(raw, *, end="cancelled", skip=None, extra_bytes=0):
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185599999999})
    data = json.dumps(request(system="changed", tools=[{"name": "Read", "input_schema": {}}])).encode()
    raw.offer(handle, "request", data)
    for kind in ("request_body_end", "upstream_send_end", "response_headers"):
        if skip != kind:
            raw.event(handle, kind, headers=(("content-type", "text/event-stream"),) if kind == "response_headers" else ())
    raw.offer(handle, "response", b'event: message_start\ndata: {"type":"message_start","message":{"id":"r"}}\n\n')
    raw.finish(handle, {"request_seen": len(data)+extra_bytes}, transport_end=end, status_code=200)
    assert raw.flush()
    return handle


@pytest.mark.parametrize("end", ["cancelled", "protocol_io_error", "read_timeout"])
def test_cancelled_response_does_not_hide_proven_request_or_claim_complete_capture(system, analysis, end):
    raw = system[0]
    left = record(system, request=request(system="original"))
    right = interrupted_response(raw, end=end)
    publish(system)
    saved = raw.get_exchange(right.step_id)
    assert saved["transport_end"] == end and saved["capture_state"] == "partial"
    assert saved["body"]["response"]["capture_state"] == "partial"
    assert saved["body"]["request"]["capture_state"] == "complete"
    args = {"a": left.step_id, "b": right.step_id}
    page = completed(analysis, "compare.get", args | {"part": "system_and_tools"})
    assert not page["data"]["raw_equal"] and page["data"]["changes"]
    assert not page["coverage"]["complete"] and page["coverage"]["partial"] == 1
    definitions = completed(analysis, "compare.get", args | {"part": "system_and_definitions"})
    assert not definitions["data"]["raw_equal"] and definitions["data"]["changes"]
    assert definitions["coverage"] == page["coverage"]
    for part in ("response", "all"):
        with pytest.raises(AppError) as error:
            analysis.read("compare.get", RANGE | args | {"part": part})
        assert error.value.code == "source_unavailable"


@pytest.mark.parametrize("missing", ["request_body_end", "upstream_send_end", "response_headers", "bytes"])
@pytest.mark.parametrize("end", ["cancelled", "protocol_io_error", "read_timeout"])
def test_cancelled_incomplete_or_unconfirmed_upload_is_unavailable(system, analysis, missing, end):
    handle = interrupted_response(system[0], end=end, skip=missing, extra_bytes=int(missing == "bytes"))
    publish(system)
    with pytest.raises(AppError) as denied:
        analysis.read("compare.get", RANGE | {"a": handle.step_id, "b": handle.step_id, "part": "system_and_definitions"})
    assert denied.value.code == "source_unavailable"
    assert system[0].get_exchange(handle.step_id)["body"]["request"]["capture_state"] == "partial"
    with pytest.raises(AppError) as error:
        analysis.read("compare.get", RANGE | {"a": handle.step_id, "b": handle.step_id, "part": "system_and_tools"})
    assert error.value.code == "source_unavailable"


@pytest.mark.parametrize("end", ["connect_error", "write_timeout"])
def test_failed_upload_never_proves_a_complete_request(system, analysis, end):
    handle = interrupted_response(system[0], end=end)
    publish(system)
    assert system[0].get_exchange(handle.step_id)["body"]["request"]["capture_state"] == "partial"
    with pytest.raises(AppError) as error:
        analysis.read("compare.get", RANGE | {"a": handle.step_id, "b": handle.step_id, "part": "system_and_tools"})
    assert error.value.code == "source_unavailable"


def test_comparison_still_rejects_real_unfinished_capture(system, analysis):
    raw = system[0]
    handle = raw.begin({"line_id": "synthetic", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185599999999})
    raw.offer(handle, "request", json.dumps(request(system="known request text")).encode())
    raw.event(handle, "request_body_end")
    assert raw.flush()
    publish(system)
    with pytest.raises(AppError) as error:
        analysis.read("compare.get", RANGE | {"a": handle.step_id, "b": handle.step_id})
    assert error.value.code == "source_unavailable"
    assert error.value.details["reason"] == "comparison_requires_complete_input"
    raw.finish(handle, transport_end="cancelled")
    assert raw.flush()

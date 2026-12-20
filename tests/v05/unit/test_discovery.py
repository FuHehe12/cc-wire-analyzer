"""Real synthetic catalogs verify Scope, independent facets and ready-revision counts."""
import json
from datetime import datetime
from uuid import uuid4

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import ExchangeKey
from ccwa.core.schema import validate_json, json_value
from ccwa.query.cursors import canonical
from ccwa.query.discovery_service import DiscoveryService
from ccwa.query.discovery_contracts import register_discovery
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.query.registry import Registry
from test_analysis_queries import RANGE, cursor, request
from test_timeline_store import system, record, publish


@pytest.fixture
def discovery(system):
    reads = ReadService(system[0], system[2], system[1])
    jobs = JobManager(system[1])
    service = DiscoveryService(reads, jobs).start()
    jobs.start()
    yield service
    jobs.close()


def checked(service, operation, arguments):
    registry = Registry()
    register_discovery(registry, service.execute)
    arguments = dict(arguments)
    context = arguments.pop("_context", {"path": {}})
    arguments = registry.validate_params(operation, arguments) | {"_context": context}
    result = service.read(operation, arguments)
    validate_json(json_value(registry.get(operation).output_schema), result)
    return result


def complete(service, operation, arguments=None, path=None):
    result = checked(service, operation, (arguments or {}) | {"_context": {"path": path or {}}})
    if "job" in result["data"]:
        assert service.jobs.wait_idle(30)
        job = service.jobs.get(result["data"]["job"]["job_id"])
        assert job["state"] == "succeeded", job
        result = checked(service, operation, {"cursor": cursor(result["next"]["page"]), "_context": {"path": path or {}}})
    return result


def pages(service, operation, first, path=None):
    while True:
        yield first
        if not first["next"]["page"]:
            return
        first = checked(service, operation, {"cursor": cursor(first["next"]["page"]), "_context": {"path": path or {}}})


def test_facets_remove_only_their_own_filter_and_paginate_all_fields(system, discovery):
    failure = {"type": "error", "error": {"type": "overloaded_error", "message": "synthetic"}}
    for model, response in (("a", failure), ("b", failure), ("a", None), ("c", None), (None, failure)):
        record(system, request=request(model=model), response=response)
    publish(system)
    first = complete(discovery, "ui.filters.get", RANGE | {"model": ["a", "z"], "status": ["upstream_error"],
        "fields": ["status", "model"], "limit": 1, "max_bytes": 6000})
    record(system, request=request(model="new"), response=failure)
    publish(system)
    outputs = list(pages(discovery, "ui.filters.get", first))
    assert all(len(canonical(page)) <= 6000 for page in outputs)
    facets = [facet for page in outputs for facet in page["data"]["facets"]]
    models = [item for facet in facets if facet["field"] == "model" for item in facet["items"]]
    assert [(item["value"], item["count"], item["selected"]) for item in models] == [("a", 1, True), ("b", 1, False), ("z", 0, True)]
    assert all(facet["missing_count"] == 1 for facet in facets if facet["field"] == "model")
    statuses = [item for facet in facets if facet["field"] == "status" for item in facet["items"]]
    assert {item["value"]: item["count"] for item in statuses} == {"ok": 1, "upstream_error": 1}
    assert facets[0]["field"] == "model" and not facets[0]["complete"]
    assert facets[-1]["complete"] and len({page["snapshot_id"] for page in outputs}) == 1
    with pytest.raises(AppError) as error:
        discovery.read("ui.filters.get", {"cursor": cursor(first["next"]["page"]), "fields": ["client"]})
    assert error.value.code == "cursor_mismatch"


def test_facet_tool_counts_distinct_steps_and_selected_missing_value(system, discovery):
    answer = {"type": "message", "role": "assistant", "model": "synthetic", "content": [
        {"type": "tool_use", "id": "a", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "b", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "c", "name": "Write", "input": {}}], "stop_reason": "tool_use"}
    record(system, response=answer)
    record(system)
    publish(system)
    result = complete(discovery, "ui.filters.get", RANGE | {"fields": ["tool"], "tool": "missing"})
    facet = result["data"]["facets"][0]
    assert {item["value"]: item["count"] for item in facet["items"]} == {"Read": 1, "Write": 1, "missing": 0}
    assert facet["missing_count"] == 1 and facet["complete"]
    assert result["coverage"]["selected"] == 0


def test_disabled_facets_are_explicit_and_selected_disabled_filters_fail(system, discovery):
    record(system)
    result = complete(discovery, "ui.filters.get", RANGE | {"fields": ["client", "model"]})
    client, model = result["data"]["facets"]
    assert client["complete"] and client["missing_count"] == 1
    assert not model["complete"] and model["items"] == []
    assert "not_enabled:model" in result["coverage"]["reasons"]
    with pytest.raises(AppError) as error:
        discovery.read("ui.filters.get", RANGE | {"model": ["a"]})
    assert error.value.code == "capability_unavailable"


def test_pending_facet_selected_zero_is_unknown_not_false_zero(system, discovery):
    record(system, request=request(model="known"))
    publish(system)
    record(system, request=request(model="not-yet-parsed"))
    result = complete(discovery, "ui.filters.get", RANGE | {"fields": ["model"], "model": ["missing"]})
    facet = result["data"]["facets"][0]
    assert facet["not_computed_count"] == 1 and not facet["complete"]
    assert {item["value"]: item["count"] for item in facet["items"]} == {"known": 1, "missing": None}
    assert result["coverage"]["selected"] is None


def test_incomplete_parser_keeps_reported_scalar_but_cannot_claim_no_tools(system, discovery):
    raw = system[0]
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185599999999})
    raw.offer(handle, "request", json.dumps(request(model="known")).encode())
    raw.event(handle, "request_body_end")
    assert raw.flush()
    publish(system)
    result = complete(discovery, "ui.filters.get", RANGE | {"fields": ["model", "tool"]})
    model, tool = result["data"]["facets"]
    assert [(item["value"], item["count"]) for item in model["items"]] == [("known", 1)]
    assert model["complete"]
    assert not tool["complete"] and tool["not_computed_count"] == 1 and tool["missing_count"] == 0
    raw.finish(handle, transport_end="cancelled")


def test_discovery_counts_filters_and_dates_without_decoding_full_histories(system, discovery, monkeypatch):
    first = record(system, request=request("first", model="a"))
    record(system, request=request("second", model="b"))
    publish(system)
    raw, artifacts, store = system[:3]
    artifacts.save_annotation(first.step_id, expected_revision=0, star=True)
    full, read = [], store.read_entity

    def track(day, kind, identity, root):
        full.append(kind)
        return read(day, kind, identity, root)

    monkeypatch.setattr(store, "read_entity", track)
    listed = complete(discovery, "sources.list", {"star": True})
    dated = complete(discovery, "sources.dates", {"model": ["b"]}, {"id": str(raw.source_id)})
    facets = complete(discovery, "ui.filters.get", RANGE | {"fields": ["model"]})
    assert listed["data"]["items"][0]["step_count"] == dated["data"]["items"][0]["step_count"] == 1
    assert listed["coverage"]["scanned"] == dated["coverage"]["scanned"] == 2
    assert sorted((item["value"], item["count"]) for item in facets["data"]["facets"][0]["items"]) == [
        ("a", 1), ("b", 1)]
    assert not full


def test_sources_and_dates_keep_scope_counts_file_basis_and_path_identity(system, discovery):
    a = record(system, request=request(model="a"))
    b = record(system, stamp=1780271999999999, request=request(model="b"))
    publish(system)
    source = str(system[0].source_id)
    result = complete(discovery, "sources.list", {"source": "all", "model": ["a"]})
    assert result["data"]["items"][0]["step_count"] == 1 and result["data"]["items"][0]["day_count"] == 1
    first = complete(discovery, "sources.dates", {"limit": 1}, {"id": source})
    dates = [item for page in pages(discovery, "sources.dates", first, {"id": source}) for item in page["data"]["items"]]
    assert [item["day"] for item in dates] == [b.day, a.day]
    assert all(item["step_count"] == 1 and item["bytes"] > 0 and item["available"] and item["cache_state"] == "ready" for item in dates)
    assert all(item["size_basis"] == "observed_whole_day_database_and_sidecars" for item in dates)
    with pytest.raises(AppError):
        discovery.read("sources.dates", {"_context": {"path": {"id": "../"}}})
    with pytest.raises(AppError) as error:
        discovery.read("sources.dates", {"cursor": cursor(first["next"]["page"]), "_context": {"path": {"id": str(uuid4())}}})
    assert error.value.code == "cursor_mismatch"
    record(system, request=request(model="pending"))
    current = complete(discovery, "sources.dates", {}, {"id": source})
    assert next(item for item in current["data"]["items"] if item["day"] == a.day)["cache_state"] == "building"


def late_record(system, exchange_id, stamp=1780185599000000, model="a"):
    raw = system[0]
    handle = raw.begin({"exchange_id": str(exchange_id), "line_id": "synthetic", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json")], "started_utc_us": stamp})
    raw.offer(handle, "request", json.dumps(request(model=model)).encode())
    raw.event(handle, "request_body_end")
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.offer(handle, "response", json.dumps({"type": "message", "role": "assistant", "model": model,
        "content": [{"type": "text", "text": "synthetic"}], "stop_reason": "end_turn"}).encode())
    raw.finish(handle, status_code=200)
    assert raw.flush()
    return handle


def test_new_steps_count_late_low_sequence_new_day_and_ignores_pending_or_annotations(system, discovery):
    low = ExchangeKey(system[0].source_id, uuid4())
    day = datetime.fromtimestamp(1780185599, system[0]._timezone).date().isoformat()
    assert system[0].catalog.reserve(low, day) == 1
    high = record(system)
    publish(system)
    baseline = discovery.reads.read("steps.list", RANGE | {"limit": 1})
    system[1].save_annotation(high.step_id, expected_revision=0, star=True)
    late_record(system, low.exchange_id)
    record(system, stamp=1780271999999999)
    system[0].catalog.reserve(ExchangeKey(system[0].source_id, uuid4()), day)
    publish(system)
    first = checked(discovery, "ui.steps.changes", {"snapshot_id": baseline["snapshot_id"]})
    outputs = list(pages(discovery, "ui.steps.changes", first))
    last = outputs[-1]["data"]
    assert last["new_count"] == 2 and last["pending_count"] == 0 and last["complete"]
    assert last["baseline_ingest_seq"] == 2 and last["latest_ingest_seq"] == 3
    assert discovery.reads.read("steps.list", {"snapshot_id": baseline["snapshot_id"]})["data"]["items"][0]["annotation"]["star"] is False
    assert len({page["snapshot_id"] for page in outputs}) == 1 and first["snapshot_id"] != baseline["snapshot_id"]


def test_new_count_uses_same_scope_and_reports_unparsed_candidates_as_pending(system, discovery):
    record(system, request=request(model="a"))
    publish(system)
    baseline = discovery.reads.read("steps.list", RANGE | {"model": ["a"]})
    record(system, request=request(model="b"))
    first = checked(discovery, "ui.steps.changes", {"snapshot_id": baseline["snapshot_id"]})
    result = list(pages(discovery, "ui.steps.changes", first))[-1]
    assert result["data"]["new_count"] == 0 and result["data"]["pending_count"] == 1 and not result["data"]["complete"]
    publish(system)
    second = checked(discovery, "ui.steps.changes", {"snapshot_id": baseline["snapshot_id"]})
    result = list(pages(discovery, "ui.steps.changes", second))[-1]
    assert result["data"]["new_count"] == 0 and result["data"]["pending_count"] == 0 and result["data"]["complete"]
    wrong = complete(discovery, "sources.list")
    with pytest.raises(AppError) as error:
        discovery.read("ui.steps.changes", {"snapshot_id": wrong["snapshot_id"]})
    assert error.value.code == "bad_parameter"


def test_vocabulary_is_complete_trilingual_versioned_and_contains_no_recorded_text(system, discovery):
    record(system, request=request("private synthetic string", model="private synthetic model"))
    first = checked(discovery, "vocabulary.get", {})
    terms = {term["key"]: term for term in first["data"]["terms"]}
    assert {"status.cancelled", "status.interrupted"} <= set(terms)
    assert "request_kind.main" in terms and "content_kind.media" in terms and "metric.cache_read" in terms
    assert all(set(term["labels"]) == {"zh", "en", "ja"} and all(term["labels"].values()) for term in terms.values())
    assert "private synthetic" not in str(first)
    assert len(canonical(first)) <= 65536
    same = checked(discovery, "vocabulary.get", {"version": first["data"]["version"]})
    assert same["data"] == {"version": first["data"]["version"], "unchanged": True, "terms": []}


def test_expired_baseline_is_rejected_and_empty_source_is_discoverable(system, discovery, monkeypatch):
    empty = complete(discovery, "sources.list")
    assert len(empty["data"]["items"]) == 1 and empty["data"]["items"][0]["step_count"] == 0
    record(system)
    publish(system)
    baseline = discovery.reads.read("steps.list", RANGE)
    context = system[2].get_snapshot(baseline["snapshot_id"])
    monkeypatch.setattr(system[2], "clock_us", lambda: context["expires_at"])
    with pytest.raises(AppError) as error:
        discovery.read("ui.steps.changes", {"snapshot_id": baseline["snapshot_id"]})
    assert error.value.code == "cursor_expired"

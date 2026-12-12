"""Every read uses the same thread facts, frozen generations and launch scope."""
import json
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from ccwa.app.raw_http import read as raw_read, scoped_context
from ccwa.core.errors import AppError
from ccwa.core.schema import json_value, validate_json
from ccwa.query.analysis_contracts import register_analysis
from ccwa.query.read_contracts import register_reads
from ccwa.query.registry import Registry
from ccwa.query.thread_contracts import register_threads
from ccwa.query.timeline_contracts import register_timeline
from test_analysis_queries import analysis
from test_timeline_store import system, publish


def emit(system, actor, parent, launch, line, request, response, *, error=False):
    headers = [("content-type", "application/json"), ("user-agent", "claude-cli/2.1.280"),
        ("x-claude-code-session-id", "scope-shared"), ("x-claude-code-agent-id", actor)]
    if parent:
        headers.append(("x-claude-code-parent-agent-id", parent))
    raw = system[0]
    handle = raw.begin({"line_id": line, "launch_id": launch, "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://scope.synthetic.invalid", "headers": headers,
        "started_utc_us": 1780185599999999})
    body = {"model": "synthetic", "max_tokens": 20,
        "system": "x-anthropic-billing-header: cc_version=2.1.280; cc_is_subagent="+("true;" if parent else "false;"),
        "scope_fixture_extra": True, "messages": request}
    raw.offer(handle, "request", json.dumps(body).encode())
    status = 500 if error else 200
    raw.event(handle, "response_headers", {"status_code": status}, headers=(("content-type", "application/json"),))
    raw.offer(handle, "response", json.dumps(response).encode())
    raw.finish(handle, status_code=status)
    assert raw.flush()
    return handle


@pytest.fixture
def population(system):
    launch, background = str(uuid4()), str(uuid4())
    line, other_line = str(uuid4()), str(uuid4())
    result = {"launch": launch, "line": line, "records": {}, "threads": {}}
    for actor, parent in (("main", None), ("worker", "main"), ("grandchild", "worker"), ("unrelated", None)):
        lid, wire_line = (background, other_line) if actor == "unrelated" else (launch, line)
        question = {"role": "user", "content": actor+" common-needle"}
        tool = {"type": "tool_use", "id": "same-call-id", "name": "Read", "input": {"file_path": actor+".txt"}}
        first_response = {"id": "r", "type": "message", "role": "assistant", "model": "synthetic",
            "content": [tool], "stop_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 2}}
        first = emit(system, actor, parent, lid, wire_line, [question], first_response)
        history = [question, {"role": "assistant", "content": [tool]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "same-call-id",
                "content": actor+" common-needle tool result"}]}]
        answer = {"id": "r2", "type": "message", "role": "assistant", "model": "synthetic",
            "content": [{"type": "text", "text": actor+" common-needle complete"}], "stop_reason": "end_turn"}
        second = emit(system, actor, parent, lid, wire_line, history, answer)
        failed = emit(system, actor, parent, lid, wire_line,
            [{"role": "user", "content": actor+" common-needle failure"}],
            {"type": "error", "error": {"type": "overloaded_error", "message": "common synthetic failure"}}, error=True)
        result["records"][actor] = [first, second, failed]
    publish(system)
    reads = system[3].reads
    for actor in result["records"]:
        page = checked(reads, "threads.resolve", {"client": "claude_code", "client_session_id": "scope-shared",
            "native_actor_id": actor})
        result["threads"][actor] = page["data"]["candidates"][0]["thread_id"]
    return result


def checked(service, operation, params=None, path=None):
    registry = Registry()
    for register in (register_reads, register_timeline, register_analysis, register_threads):
        register(registry, lambda *args: None)
    arguments = registry.validate_params(operation, params or {}) | {"_context": {"path": path or {}}}
    result = service.read(operation, arguments)
    validate_json(json_value(registry.get(operation).output_schema), result)
    return result


def all_pages(service, operation, params=None, path=None):
    page = checked(service, operation, params, path)
    while True:
        if "job" in page["data"]:
            assert service.jobs.wait_idle(20)
            job = service.jobs.get(page["data"]["job"]["job_id"])
            assert job["state"] == "succeeded", job
        else:
            yield page
        if not page["next"]["page"]:
            break
        cursor = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
        page = checked(service, operation, {"cursor": cursor}, path)


def ids(population, actors):
    return {h.step_id for actor in actors for h in population["records"][actor]}


@pytest.mark.parametrize("operation,extra", [("steps.list", {}), ("search.list", {"q": "pending"}),
    ("stats.get", {}), ("errors.list", {}), ("threads.resolve", {"client": "claude_code", "client_session_id": "scope-shared"})])
def test_unpublished_thread_members_are_pending_not_a_complete_empty_result(system, analysis, population, operation, extra):
    emit(system, "worker", "main", population["launch"], population["line"],
        [{"role": "user", "content": "pending record"}], {"type": "error", "error": {"message": "pending"}})
    service = analysis if operation in {"search.list", "stats.get", "errors.list"} else system[3].reads
    pages = list(all_pages(service, operation, {"thread_id": population["threads"]["worker"]} | extra))
    final = pages[-1]
    assert final["coverage"]["pending"] >= 1 and not final["coverage"]["complete"]
    assert final["coverage"]["selected"] is None
    if operation == "threads.resolve":
        assert not final["data"]["resolution_complete"]


@pytest.mark.parametrize("descendants,actors", [(False, ("worker",)), (True, ("worker", "grandchild"))])
def test_steps_tools_search_errors_stats_share_thread_scope(system, analysis, population, descendants, actors):
    reads = system[3].reads
    thread = population["threads"]["worker"]
    scope = {"thread_id": thread, "include_descendants": descendants, "limit": 1}
    expected = ids(population, actors)
    step_pages = list(all_pages(reads, "steps.list", scope))
    steps = [item for page in step_pages for item in page["data"]["items"]]
    assert {item["step_id"] for item in steps} == expected
    assert step_pages[-1]["coverage"]["selected"] == len(expected)
    assert {item["thread_id"] for item in steps} == {population["threads"][a] for a in actors}
    tools = [item for page in all_pages(reads, "tools.list", scope) for item in page["data"]["items"]]
    assert {item["step_id"] for item in tools} == {population["records"][a][0].step_id for a in actors}
    for call in tools:
        detail = checked(reads, "tools.get", scope, {"id": call["tool_call_id"]})
        assert detail["data"]["call"]["step_id"] in expected
        assert detail["data"]["results"]
    hits = [hit for page in all_pages(analysis, "search.list", scope | {"q": "common-needle"})
            for hit in page["data"]["items"]]
    assert {hit["step_id"] for hit in hits} == expected
    assert {hit["thread_id"] for hit in hits} == {population["threads"][a] for a in actors}
    errors = [item for page in all_pages(analysis, "errors.list", scope) for item in page["data"]["items"]]
    assert sum(item["count"] for item in errors) == len(actors)
    assert {sid for item in errors for sid in item["sample_step_ids"]} <= expected
    statistics = list(all_pages(analysis, "stats.get", scope | {"group_by": ["thread_id"]}))
    assert all(page["data"]["totals"]["step_count"] == len(expected) for page in statistics)
    assert {group["values"]["thread_id"] for page in statistics for group in page["data"]["groups"]} == {
        population["threads"][a] for a in actors}
    unknowns = [item for page in all_pages(analysis, "unknowns.list", scope | {"category": "unknown_field"})
                for item in page["data"]["items"]]
    extra = next(item for item in unknowns if item["protocol_path"] == "/scope_fixture_extra")
    assert extra["affected_steps"] == len(expected)


def test_detail_parts_and_raw_reject_other_thread_even_with_valid_object_ids(system, population):
    reads = system[3].reads
    thread = population["threads"]["worker"]
    mine = population["records"]["worker"][0].step_id
    other = population["records"]["unrelated"][0].step_id
    outline = checked(reads, "steps.get", {"thread_id": thread}, {"id": mine})
    assert outline["data"]["step"]["thread_id"] == thread
    frozen = {"snapshot_id": outline["snapshot_id"]}
    content = next(part for part in outline["data"]["parts"] if part["kind"] == "text" and part["role"] == "user")
    part = checked(reads, "steps.part", frozen | {"field": content["field"]},
        {"id": mine, "part": content["part_id"]})
    assert "worker common-needle" in part["data"]["text"]
    for operation in ("steps.get", "steps.request", "steps.response"):
        with pytest.raises(AppError) as caught:
            checked(reads, operation, frozen, {"id": other})
        assert caught.value.code == "not_found"
    other_outline = checked(reads, "steps.get", path={"id": other})
    other_part = next(part for part in other_outline["data"]["parts"] if part["kind"] == "text" and part["role"] == "user")
    with pytest.raises(AppError) as caught:
        checked(reads, "steps.part", frozen | {"field": other_part["field"]},
            {"id": other, "part": other_part["part_id"]})
    assert caught.value.code == "not_found"
    raw_context = scoped_context(reads, mine, frozen | {"direction": "request"})
    body, _, _ = raw_read(system[0], mine, "request", None, raw_context)
    assert b"worker common-needle" in body
    with pytest.raises(AppError) as caught:
        scoped_context(reads, other, frozen | {"direction": "request"})
    assert caught.value.code == "not_found"
    other_call = checked(reads, "tools.list", {"thread_id": population["threads"]["unrelated"]})["data"]["items"][0]
    with pytest.raises(AppError) as caught:
        checked(reads, "tools.get", frozen, {"id": other_call["tool_call_id"]})
    assert caught.value.code == "not_found"


def test_directory_down_drill_preserves_frozen_data_and_refuses_widening(system, analysis, population):
    reads = system[3].reads
    directory = checked(reads, "threads.list", {"source": "all", "client_session_id": "scope-shared"})
    old = system[2].get_snapshot(directory["snapshot_id"])
    thread = population["threads"]["worker"]
    own = checked(reads, "steps.list", {"snapshot_id": directory["snapshot_id"], "thread_id": thread})
    narrowed = system[2].get_snapshot(own["snapshot_id"])
    for name in ("cache_generation", "commit_seq", "catalog_revision", "membership_catalog_revision", "annotation_revision"):
        assert narrowed[name] == old[name]
    emit(system, "worker", "main", population["launch"], population["line"],
        [{"role": "user", "content": "worker common-needle new"}],
        {"id": "r4", "type": "message", "role": "assistant", "content": [{"type": "text", "text": "new"}],
         "stop_reason": "end_turn"})
    publish(system)
    assert checked(reads, "steps.list", {"snapshot_id": own["snapshot_id"]})["coverage"]["selected"] == 3
    assert checked(reads, "steps.list", {"thread_id": thread})["coverage"]["selected"] == 4
    for service, operation, extra in ((reads, "steps.list", {}), (analysis, "stats.get", {}),
                                     (analysis, "search.list", {"q": "common-needle"})):
        for changes in ({"thread_id": thread, "include_descendants": True},
                        {"thread_id": population["threads"]["unrelated"]}):
            with pytest.raises(AppError) as caught:
                checked(service, operation, {"snapshot_id": own["snapshot_id"]} | extra | changes)
            assert caught.value.code == "cursor_mismatch"


def test_subtree_snapshot_can_narrow_to_confirmed_child_but_not_sibling(system, population):
    reads = system[3].reads
    thread, child = population["threads"]["worker"], population["threads"]["grandchild"]
    subtree = checked(reads, "steps.list", {"thread_id": thread, "include_descendants": True})
    descendants = checked(reads, "steps.list", {"snapshot_id": subtree["snapshot_id"],
        "thread_id": child, "include_descendants": False})
    assert {item["step_id"] for item in descendants["data"]["items"]} == ids(population, ("grandchild",))
    with pytest.raises(AppError) as caught:
        checked(reads, "steps.list", {"snapshot_id": subtree["snapshot_id"],
            "thread_id": population["threads"]["unrelated"]})
    assert caught.value.code == "cursor_mismatch"


def test_old_subtree_does_not_adopt_parent_evidence_published_later(system, population):
    reads = system[3].reads
    root = population["threads"]["worker"]
    old = checked(reads, "steps.list", {"thread_id": root, "include_descendants": True})
    emit(system, "later-child", "worker", population["launch"], population["line"],
        [{"role": "user", "content": "later common-needle"}],
        {"id": "r-later", "type": "message", "role": "assistant", "content": [{"type": "text", "text": "done"}],
         "stop_reason": "end_turn"})
    publish(system)
    child = checked(reads, "threads.resolve", {"client": "claude_code", "native_actor_id": "later-child"})[
        "data"]["candidates"][0]["thread_id"]
    with pytest.raises(AppError) as caught:
        checked(reads, "steps.list", {"snapshot_id": old["snapshot_id"], "thread_id": child})
    assert caught.value.code == "cursor_mismatch"
    current = list(all_pages(reads, "steps.list", {"thread_id": root, "include_descendants": True}))
    assert sum(len(page["data"]["items"]) for page in current) == 7


@pytest.mark.parametrize("field", ["launch_id", "line_id"])
def test_launch_and_line_scope_apply_to_all_analysis_operations(system, analysis, population, field):
    reads = system[3].reads
    selected = {field: population["launch" if field == "launch_id" else "line"], "limit": 2}
    expected = ids(population, ("main", "worker", "grandchild"))
    steps = [item for page in all_pages(reads, "steps.list", selected) for item in page["data"]["items"]]
    assert {item["step_id"] for item in steps} == expected
    assert all(item[field] == selected[field] for item in steps)
    calls = [item for page in all_pages(reads, "tools.list", selected) for item in page["data"]["items"]]
    assert len(calls) == 3 and all(item["step_id"] in expected for item in calls)
    hits = [item for page in all_pages(analysis, "search.list", selected | {"q": "common-needle"})
            for item in page["data"]["items"]]
    assert {item["step_id"] for item in hits} == expected
    groups = [item for page in all_pages(analysis, "errors.list", selected) for item in page["data"]["items"]]
    assert sum(item["count"] for item in groups) == 3
    assert all(page["data"]["totals"]["step_count"] == 9 for page in all_pages(analysis, "stats.get", selected))


def test_slow_summary_fetch_finishes_bounded_tail_and_yields_on_large_scans(system, population, monkeypatch):
    from types import SimpleNamespace
    from ccwa.query import reads as module

    reads = system[3].reads
    thread, child = population["threads"]["worker"], population["threads"]["grandchild"]
    subtree = checked(reads, "steps.list", {"thread_id": thread, "include_descendants": True})
    original = module.read_records
    clock = [0.0]
    def slow_read(*args, **kwargs):
        records = original(*args, **kwargs)
        clock[0] += 0.2
        return records
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(module, "read_records", slow_read)
    page = checked(reads, "steps.list", {"snapshot_id": subtree["snapshot_id"],
        "thread_id": child, "include_descendants": False})
    assert {item["step_id"] for item in page["data"]["items"]} == ids(population, ("grandchild",))
    assert page["next"]["page"] is None
    pages = list(all_pages(reads, "steps.list", {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}))
    assert len(pages) > 1
    returned = [item["step_id"] for page in pages for item in page["data"]["items"]]
    assert len(returned) == len(set(returned)) == 12
    assert set(returned) == ids(population, population["records"])
    assert pages[-1]["coverage"]["selected"] == 12


def test_steps_list_uses_frozen_summaries_and_one_annotation_batch(system, population, monkeypatch):
    reads = system[3].reads
    thread = population["threads"]["grandchild"]
    scope = {"thread_id": thread}
    old = checked(reads, "steps.list", scope)
    context = system[2].get_snapshot(old["snapshot_id"])
    from ccwa.store.read_session import read_records
    expected = [reads.project(record, context)[0] for record in
        read_records(system[0], context, limit=32) if record["step_id"] in ids(population, ("grandchild",))]
    batches = []
    original = system[1].annotations_at
    def annotations(step_ids, revision):
        batches.append((len(step_ids), revision))
        return original(step_ids, revision)
    monkeypatch.setattr(system[1], "annotations_at", annotations)
    monkeypatch.setattr(system[2], "read_entity", lambda *a, **k: pytest.fail("Full entity loaded for summary"))
    result = checked(reads, "steps.list", {"snapshot_id": old["snapshot_id"]})
    assert result["data"]["items"] == expected
    assert batches == [(3, context["annotation_revision"])]

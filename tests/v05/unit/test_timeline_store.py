"""Real derived-store publication and frozen read contracts, synthetic wire only."""
import json
from urllib.parse import parse_qs, urlsplit
import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.core.schema import validate_json, json_value
from ccwa.query.registry import Registry
from ccwa.query.timeline_contracts import register_timeline, page_schema, timing_schema, changes_table_schema
from ccwa.query.timeline_service import TimelineService
from ccwa.query.timeline_workers import TimelinePublisher
from ccwa.query.workers import ReplayWorkers
from ccwa.store import CaptureStore
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.derived import DerivedStore


@pytest.fixture
def system(tmp_path):
    raw = CaptureStore(tmp_path).start()
    artifacts = ArtifactStore(tmp_path).start()
    derived = DerivedStore(raw.catalog, artifacts).start()
    query = TimelineService(raw, derived, artifacts)
    yield raw, artifacts, derived, query, TimelinePublisher(raw, derived)
    raw.close()
    artifacts.close()


def record(system, *, session="s", stamp=1780185599999999, request=None, response=None, actor=None):
    raw = system[0]
    headers = [("content-type", "application/json"), ("user-agent", "claude-cli/2.1.280 (external, cli)"),
               ("x-claude-code-session-id", session)]
    if actor:
        headers.append(("x-claude-code-agent-id", actor))
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": headers, "started_utc_us": stamp})
    body = request or {"model": "synthetic", "max_tokens": 20, "messages": [{"role": "user", "content": "hello"}]}
    raw.offer(handle, "request", json.dumps(body).encode())
    raw.event(handle, "request_body_end")
    raw.event(handle, "upstream_send_end")
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.event(handle, "response_first_byte")
    answer = response or {"id": "response", "type": "message", "role": "assistant", "model": "synthetic",
        "content": [{"type": "text", "text": "answer"}], "stop_reason": "end_turn", "usage": {"input_tokens": 3, "output_tokens": 2}}
    raw.offer(handle, "response", json.dumps(answer).encode())
    raw.finish(handle, status_code=200)
    assert raw.flush()
    return handle


def publish(system):
    raw, _, derived, _, publisher = system
    workers = ReplayWorkers(raw, derived, lambda: None)
    staged = []
    for item in raw.get_watermarks():
        value = workers.replay_day(item)
        assert value
        if isinstance(value, dict) and "generation_ref" in value:
            staged.append(value)
    return publisher.refresh(staged)


def read(system, operation="sessions.list", params=None, path=None):
    value = system[3].read(operation, (params or {"client_session_id": "s"}) | {"_context": {"path": path or {}}})
    registry = Registry()
    register_timeline(registry, lambda *args: None)
    if operation != "steps.list":
        validate_json(json_value(registry.get(operation).output_schema), value)
    elif params["fields"] == "timing":
        validate_json(page_schema(timing_schema()), value)
    else:
        validate_json(page_schema(changes_table_schema()), value)
    return value


def test_real_cross_day_publication_and_session_routes(system):
    a = record(system)
    b = record(system, stamp=1780271999999999)
    result = publish(system)
    assert result["steps"] == 2 and len(result["roots"]) == 2
    sessions = read(system)
    assert len(sessions["data"]["items"]) == 1
    item = sessions["data"]["items"][0]
    assert item["step_count"] == 2 and len(item["coverage"]["days"]) == 2
    sid = item["session_id"]
    outline = read(system, "sessions.get", {"session": sid}, {"id": sid})
    assert outline["data"]["session"]["step_count"] == 2
    turns = read(system, "sessions.turns", {"session": sid}, {"id": sid})
    assert {s for turn in turns["data"]["items"] for s in turn["step_ids"]} == {a.step_id, b.step_id}
    timeline = read(system, "sessions.timeline", {"session": sid, "limit": 1}, {"id": sid})
    assert len(timeline["data"]["nodes"]) == 1
    assert timeline["data"]["external_refs"]
    cursor = parse_qs(urlsplit(timeline["next"]["page"]).query)["cursor"][0]
    tail = read(system, "sessions.timeline", {"cursor": cursor}, {"id": sid})
    assert {timeline["data"]["nodes"][0]["step_id"], tail["data"]["nodes"][0]["step_id"]} == {a.step_id, b.step_id}
    with pytest.raises(AppError) as exc:
        read(system, "sessions.timeline", {"cursor": cursor, "limit": 2}, {"id": sid})
    assert exc.value.code == "cursor_mismatch"


def test_frozen_snapshot_survives_new_generation_and_annotations(system):
    a = record(system)
    publish(system)
    old = read(system)
    sid = old["data"]["items"][0]["session_id"]
    system[1].save_annotation(a.step_id, expected_revision=0, star=True, note="changed later")
    record(system, stamp=1780271999999999)
    publish(system)
    frozen = read(system, params={"snapshot_id": old["snapshot_id"]})
    assert frozen["data"] == old["data"]
    assert read(system)["data"]["items"][0]["step_count"] == 2
    excluded = read(system, params={"exclude_session": sid, "since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"})
    assert excluded["data"]["items"] == []


def test_protocol_only_does_not_fake_empty_timeline(system):
    record(system)
    workers = ReplayWorkers(system[0], system[2], lambda: None)
    for watermark in system[0].get_watermarks():
        value = workers.replay_day(watermark)
        if isinstance(value, dict):
            system[2].publish_roots([value])
    with pytest.raises(AppError) as exc:
        read(system)
    assert exc.value.code == "capability_unavailable"


def test_cancelled_refresh_does_not_replace_roots(system):
    handle = record(system)
    publish(system)
    day = DayRef(system[0].source_id, handle.day)
    before = system[2].get_generation(day)
    publisher = TimelinePublisher(system[0], system[2], checkpoint=lambda: False)
    with pytest.raises(AppError):
        publisher.refresh()
    assert system[2].get_generation(day) == before


def test_content_metadata_roundtrip_and_timing(system):
    handle = record(system)
    publish(system)
    timing = read(system, "steps.list", {"client_session_id": "s", "fields": "timing"})
    data = timing["data"]
    assert data["rows"][0][0] == handle.step_id and data["rows"][0][3] is not None
    changed = read(system, "steps.list", {"client_session_id": "s", "fields": "changes"})
    table = changed["data"]
    assert table["dictionaries"]["states"][table["rows"][0][table["columns"].index("system_change")]] == "unknown"
    saved = system[0].get_exchange(handle.step_id)
    item = system[3].entity(saved, system[2].get_snapshot(timing["snapshot_id"]))
    assert item["classification"]["rule_version"]
    assert item["timing"]["response_headers"]["value_ms"] is not None


def test_query_scope_and_page_budget_are_enforced(system):
    record(system, session="s")
    record(system, session="other", stamp=1780271999999999)
    publish(system)
    result = read(system)
    assert result["data"]["items"][0]["client_session_id"] == "s"
    with pytest.raises(AppError) as exc:
        read(system, params={"client_session_id": "s", "max_bytes": 20})
    assert exc.value.code == "input_too_large"


def repeated_tool_result(system, copies=2, **result_fields):
    answer = {"id": "r", "type": "message", "role": "assistant", "model": "synthetic", "content": [
        {"type": "tool_use", "id": "call", "name": "Read", "input": {"file_path": "synthetic.txt"}}],
        "stop_reason": "tool_use", "usage": {"input_tokens": 4, "output_tokens": 8}}
    first = record(system, response=answer, actor="a")
    history = {"model": "synthetic", "max_tokens": 20, "messages": [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": answer["content"]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call", "content": "a😀", **result_fields}]}]}
    for i in range(copies):
        record(system, stamp=1780185600000000+i, request=history, actor="a")
    publish(system)
    return first


def test_session_directory_uses_summaries_and_keeps_old_generations_readable(system, monkeypatch):
    from ccwa.store import query_projection

    repeated_tool_result(system)
    scope = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}
    call = read(system, "tools.list", scope)["data"]["items"][0]
    original = system[2].read_entity
    full = []

    def track(day, kind, identity, ref):
        full.append((kind, identity))
        return original(day, kind, identity, ref)

    monkeypatch.setattr(system[2], "read_entity", track)
    rows = read(system, params=scope)["data"]["items"]
    assert len(rows) == 1 and rows[0]["step_count"] == 3 and rows[0]["tool_count"] == 1
    path = {"id": rows[0]["session_id"]}
    turns = read(system, "sessions.get", scope, path)["data"]["turns"]
    assert [cid for t in turns for cid in t["tool_call_ids"]] == [call["tool_call_id"]]
    assert read(system, "sessions.turns", scope, path)["data"]["items"] == turns
    assert not full

    # An older summary has no tool identifiers or turn position.
    summary = query_projection.timeline_summary
    monkeypatch.setattr(query_projection, "timeline_summary", lambda *args: {
        k: v for k, v in summary(*args).items() if k not in {"calls", "turn_ordinal"}})
    assert read(system, params=scope)["data"]["items"] == rows
    assert read(system, "sessions.get", scope, path)["data"]["turns"] == turns
    assert len(full) == 6


def test_grouped_tools_read_only_summaries_and_keep_older_steps(system, monkeypatch):
    from ccwa.store import query_projection

    first = repeated_tool_result(system, copies=4, is_error=True)
    full = []
    original, summary = system[2].read_entity, query_projection.timeline_summary

    def track(day, kind, identity, ref):
        full.append((kind, identity))
        return original(day, kind, identity, ref)

    monkeypatch.setattr(system[2], "read_entity", track)
    params = {"client_session_id": "s", "group_by": "tool"}
    page = read(system, "tools.list", params)
    group, = page["data"]["items"]
    assert group["name"] == "Read" and group["observed_calls"] == 1
    assert group["reported_error_results"] == group["result_occurrences"] == 4
    assert group["distinct_results"] == 1 and group["result_bytes"]["sum"] == 5
    assert not full

    def mixed(store, day, sid, ref):
        value = summary(store, day, sid, ref)
        if sid == first.step_id:
            value.pop("tool_groups", None)
            value["calls"] = [{"tool_call_id": c["tool_call_id"]} for c in value["calls"]]
        return value

    monkeypatch.setattr(query_projection, "timeline_summary", mixed)
    resumed = read(system, "tools.list", {"snapshot_id": page["snapshot_id"], "group_by": "tool"})
    assert resumed["data"] == page["data"] and resumed["coverage"] == page["coverage"]
    assert full == [("timeline", first.step_id)]


def test_tool_groups_count_repeated_results_once_per_batch_without_hiding_occurrences(system):
    repeated_tool_result(system, copies=4, is_error=True)
    service = system[3]
    params = {"client_session_id": "s", "group_by": "tool"}
    context, scope, _, extras, _, _ = service.context("tools.list", params)
    entries, _ = service.collect(context, scope, extras, operation="tools.list")
    results = [r for entry in entries for r in entry["timeline"]["results"]]
    group = read(system, "tools.list", params)["data"]["items"][0]
    assert group["result_occurrences"] == group["reported_error_results"] == 4
    assert group["distinct_results"] == 1 and group["result_bytes"]["sum"] == 5
    detail = read(system, "tools.get", {"client_session_id": "s", "occurrences": "all"},
                  {"id": group["sample_calls"][0]})["data"]
    assert len({item["occurrence_id"] for item in detail["results"]}) == 4
    assert all(item["content"]["text"] == "a😀" for item in detail["results"])
    # A reverse scan sees later duplicates before earlier ones.
    assert len(results) == 2
    duplicate = next(r for r in results if r["duplicate_of"] is not None)
    assert duplicate["occurrence_id"] == detail["results"][1]["occurrence_id"]


def test_grouped_batches_keep_the_first_visible_size_and_accept_unfolded_old_parts():
    from ccwa.query.timeline_projection import grouped_results, result_order

    calls = [{"name": "read", "namespace": None, "tool_call_id": cid, "state": "paired"} for cid in ("a", "b")]
    entries = [{"timeline": {"history_only": []}}]
    base = {"first_seen": None, "duplicate_of": "outside", "paired_tool_call_ids": ["a"],
            "candidate_tool_call_ids": [], "pairing_state": "paired", "error_marker": "reported_error",
            "content_ref": {"utf8_bytes": 17}}
    old = [base | {"occurrence_id": "old", "first_seen": {"utc_us": 10}, "duplicate_of": None,
                   "content_ref": {"utf8_bytes": 30}}]
    batch = [base | {"occurrence_id": f"r{i}", "first_seen": {"utc_us": i}} for i in range(11, 7, -1)]
    batch += [base | {"occurrence_id": "ok", "first_seen": {"utc_us": 16}, "error_marker": "unknown"},
              base | {"occurrence_id": "other", "paired_tool_call_ids": ["b"], "duplicate_of": None},
              base | {"occurrence_id": "ambiguous", "pairing_state": "ambiguous", "paired_tool_call_ids": [],
                      "candidate_tool_call_ids": ["a", "b"], "duplicate_of": None}]

    def totals(rows):
        return TimelineService.aggregates(calls, sorted(rows, key=result_order), entries, {})[0]

    expected = totals(old + batch)
    assert expected["result_occurrences"] == 7 and expected["reported_error_results"] == 6
    assert expected["distinct_results"] == 2 and expected["ambiguous_calls"] == 2
    assert expected["result_bytes"]["sum"] == 34
    for split in range(len(batch) + 1):
        saved = list(grouped_results(batch[:split], {})) + list(grouped_results(batch[split:], {}))
        assert totals(old + json.loads(json.dumps(saved))) == expected


def test_tool_detail_only_links_the_displayed_occurrences(system, monkeypatch):
    first = repeated_tool_result(system, copies=4)
    call = read(system, "tools.list")["data"]["items"][0]
    service = system[3]
    seen, link = set(), service.part_link

    def track(step_id, *args, **kwargs):
        seen.add(step_id)
        return link(step_id, *args, **kwargs)

    monkeypatch.setattr(service, "part_link", track)
    for mode in ("distinct", "all"):
        seen.clear()
        page = read(system, "tools.get", {"client_session_id": "s", "occurrences": mode, "limit": 1},
                    {"id": call["tool_call_id"]})
        result, = page["data"]["results"]
        assert page["data"]["call"]["visible_result_count"] == 4
        assert bool(page["next"]["page"]) == (mode == "all")
        assert result["content"]["text"] == "a😀"
        assert result["read_link"] == link(result["step_id"], result["content_ref"], page["snapshot_id"])
        assert seen == {first.step_id, result["step_id"]}


def test_tools_full_scope_counts_and_paginated_result_occurrences(system):
    first = repeated_tool_result(system)
    calls = read(system, "tools.list")
    call = calls["data"]["items"][0]
    assert call["step_id"] == first.step_id and call["visible_result_count"] == 2
    grouped = read(system, "tools.list", {"client_session_id": "s", "group_by": "tool", "limit": 1})
    group = grouped["data"]["items"][0]
    assert group["observed_calls"] == 1 and group["result_occurrences"] == 2
    assert group["distinct_results"] == 1 and group["result_bytes"]["sum"] == 5
    detail = read(system, "tools.get", {"client_session_id": "s", "limit": 1, "occurrences":"all"}, {"id": call["tool_call_id"]})
    assert json.loads(detail["data"]["input"]["text"]) == {"file_path": "synthetic.txt"}
    assert detail["data"]["input"]["is_last"]
    assert detail["data"]["results"][0]["content"]["text"] == "a😀"
    assert detail["data"]["results"][0]["content"]["is_last"]
    assert len(detail["data"]["results"]) == 1 and detail["next"]["page"]
    cursor = parse_qs(urlsplit(detail["next"]["page"]).query)["cursor"][0]
    tail = read(system, "tools.get", {"cursor": cursor}, {"id": call["tool_call_id"]})
    assert tail["data"]["results"][0]["occurrence_id"] != detail["data"]["results"][0]["occurrence_id"]
    assert "read_link" in tail["data"]["results"][0]


def test_scan_has_no_arbitrary_ten_thousand_step_failure(system):
    record(system)
    publish(system)
    result = read(system)
    assert result["coverage"]["selected"] == 1 and result["coverage"]["complete"]


def test_cross_day_membership_correction_preserves_old_catalog_snapshot(system):
    record(system)
    record(system, stamp=1780271999999999)
    publish(system)
    old = read(system)
    staged = []
    for item in system[0].get_days():
        day = DayRef(item["source_id"], item["day"])
        root = system[2].get_generation(day)
        entities = system[2].list_entities(day, "protocol", root)
        for entity in entities:
            for signal in entity["data"]["normalized"]["client_signals"]:
                if signal["name"] == "x-claude-code-session-id":
                    signal["value"] = "corrected"
        changed = system[2].publish_revision(day, root["generation_id"],
            entities=[entity | {"kind": "protocol"} for entity in entities],
            raw_watermarks=root["raw_watermarks"], activate=False)
        staged.append(day.to_dict() | {"generation_ref": changed})
    system[4].refresh(staged)
    assert read(system, params={"snapshot_id": old["snapshot_id"]})["data"] == old["data"]
    assert read(system)["data"]["items"] == []
    assert read(system, params={"client_session_id": "corrected"})["data"]["items"][0]["step_count"] == 2


def test_search_rebuilt_before_timeline_root_is_published(system):
    from ccwa.store.search import SearchIndex
    handle = record(system)
    publish(system)
    day = DayRef(system[0].source_id, handle.day)
    root = system[2].get_generation(day)
    assert set(system[2].generation_info(day, root)["capabilities"]) == {"protocol", "timeline", "search"}
    candidates = list(SearchIndex(system[2]).candidates(day, root, ["answer"], step_id=handle.step_id))
    assert candidates and all(c["generation_id"] == root["generation_id"] for c in candidates)


def test_300_timing_rows_full_envelope_fit_32k():
    from uuid import UUID
    from ccwa.core.ids import ExchangeKey, encode_step_id
    from ccwa.query.timeline_projection import timing_table
    from ccwa.query.reads import ReadService
    from ccwa.query.cursors import canonical
    from ccwa.query.filtering import coverage
    values = []
    for number in range(300):
        timing = {key: {"value_ms": 12.25 if number % 3 else None,
            "missing_reason": "missing_arrival" if number % 3 == 0 else None}
            for key in ("first_text", "first_reasoning", "first_tool_call", "reasoning_span", "text_span", "communication_total")}
        values.append(({"step_id": encode_step_id(ExchangeKey(UUID(int=1), UUID(int=number+1))),
            "capture_state": "complete", "parse_state": "complete"}, {"timing": timing}, [1.25, None]))
    page = ReadService.envelope(timing_table(values), {"as_of": "2026-09-27T00:00:00Z", "snapshot_id": "qs_"+"a"*32}, coverage([v[0] for v in values]))
    assert len(canonical(page)) <= 32768 and len(page["data"]["rows"]) == 300
    validate_json(page_schema(timing_schema()), page)


def test_tool_aggregate_separates_namespaces_and_keeps_history_only(system):
    for index, namespace in enumerate(("server_a", "server_b")):
        call = {"type": "tool_use", "id": f"call-{index}", "name": "read", "namespace": namespace, "input": {}}
        record(system, stamp=1780185599000000+index, response={"id": f"r-{index}", "type": "message", "role": "assistant",
            "content": [call], "stop_reason": "tool_use"})
    record(system, stamp=1780185599000002, request={"model": "synthetic", "max_tokens": 20, "messages": [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "not-observed", "name": "history",
                                             "namespace": "server_c", "input": {}}]}]})
    publish(system)
    calls = read(system, "tools.list")["data"]["items"]
    assert {(c["name"], c["namespace"]) for c in calls} == {("read", "server_a"), ("read", "server_b")}
    groups = read(system, "tools.list", {"client_session_id": "s", "group_by": "tool"})["data"]["items"]
    assert len(groups) == 3
    assert all(g["observed_calls"] == 1 for g in groups if g["name"] == "read")
    history = next(g for g in groups if g["name"] == "history")
    assert history["observed_calls"] == 0 and history["history_only_calls"] == 1 and history["namespace"] == "server_c"


def test_claude_334_compact_reminders_and_mid_loop_user_instruction_previews(system):
    raw = system[0]
    def send(stamp, request, response=None):
        headers = [("content-type", "application/json"), ("user-agent", "claude-cli/2.1.334 (external, cli)"),
                   ("x-claude-code-session-id", "compact-session")]
        handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
            "upstream_safe": "https://synthetic.invalid", "headers": headers, "started_utc_us": stamp})
        raw.offer(handle, "request", json.dumps(request).encode())
        raw.event(handle, "request_body_end")
        raw.event(handle, "upstream_send_end")
        raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
        raw.event(handle, "response_first_byte")
        answer = response or {"id": f"resp-{stamp}", "type": "message", "role": "assistant", "model": "synthetic",
            "content": [{"type": "text", "text": f"ok-{stamp}"}], "stop_reason": "end_turn", "usage": {"input_tokens": 3, "output_tokens": 2}}
        raw.offer(handle, "response", json.dumps(answer).encode())
        raw.finish(handle, status_code=200)
        assert raw.flush()
        return handle.step_id

    tools = [{"name": "Read", "description": "Read a file", "input_schema": {"type": "object"}}]
    call = {"type": "tool_use", "id": "call-1", "name": "Read", "input": {"path": "a.py"}}
    base = 1780185599000000
    # Turn 1: leading sidecar reminder block + real user text; assistant calls Read.
    send(base + 1, {"model": "synthetic", "max_tokens": 20, "system": "You are Claude Code.", "tools": tools,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>File ref context</system-reminder>"},
            {"type": "text", "text": "inspect a.py"},
        ]}]}, response={"id": "r1", "type": "message", "role": "assistant", "model": "synthetic",
        "content": [call], "stop_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 2}})
    # Same turn: tool result + pure sidecar reminder should NOT start a new turn.
    send(base + 2, {"model": "synthetic", "max_tokens": 20, "system": "You are Claude Code.", "tools": tools,
        "messages": [
            {"role": "user", "content": [
                {"type": "text", "text": "<system-reminder>File ref context</system-reminder>"},
                {"type": "text", "text": "inspect a.py"},
            ]},
            {"role": "assistant", "content": [call]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call-1", "content": "file body"},
                {"type": "text", "text": "<system-reminder>tool loop reminder</system-reminder>"},
            ]},
        ]})
    # Compact step (must be classified as compact and excluded from turns).
    compact_id = send(base + 3, {"model": "synthetic", "max_tokens": 20,
        "system": "You are a helpful AI assistant tasked with summarizing conversations.",
        "messages": [{"role": "user", "content": "Your task is to create a detailed summary of the conversation so far."}]})
    # Turn 2 after compact (context_break): inline reminder + real user text.
    send(base + 4, {"model": "synthetic", "max_tokens": 20, "system": "You are Claude Code.", "tools": tools,
        "messages": [
            {"role": "user", "content": "This session is being continued from a previous conversation."},
            {"role": "assistant", "content": [{"type": "text", "text": "Understood."}]},
            {"role": "user", "content": "<system-reminder>post-compact reminder</system-reminder>\nfix b.py now"},
        ]}, response={"id": "r4", "type": "message", "role": "assistant", "model": "synthetic",
        "content": [call | {"id": "call-2"}], "stop_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 2}})
    # Turn 3: user appends a new instruction mid-tool-loop alongside tool_result.
    send(base + 5, {"model": "synthetic", "max_tokens": 20, "system": "You are Claude Code.", "tools": tools,
        "messages": [
            {"role": "user", "content": "This session is being continued from a previous conversation."},
            {"role": "assistant", "content": [{"type": "text", "text": "Understood."}]},
            {"role": "user", "content": "<system-reminder>post-compact reminder</system-reminder>\nfix b.py now"},
            {"role": "assistant", "content": [call | {"id": "call-2"}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "call-2", "content": "b body"},
                {"type": "text", "text": "<system-reminder>inline</system-reminder>\nalso check c.py"},
            ]},
        ]})
    publish(system)
    span = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}
    session = read(system, params=span | {"client_session_id": "compact-session"})["data"]["items"][0]
    detail = read(system, "sessions.get", params=span, path={"id": session["session_id"]})["data"]
    turns = detail["turns"]
    assert len(turns) == 3
    assert [t["input_preview"] for t in turns] == ["inspect a.py", "fix b.py now", "also check c.py"]
    assert all(not (t["input_preview"] or "").startswith("<system-reminder>") for t in turns)
    assert compact_id not in {sid for t in turns for sid in t["step_ids"]}
    graph = read(system, "sessions.timeline", params=span, path={"id": session["session_id"]})["data"]
    compact_node = next(n for n in graph["nodes"] if n["step_id"] == compact_id)
    assert compact_node["kind"] == "compact"

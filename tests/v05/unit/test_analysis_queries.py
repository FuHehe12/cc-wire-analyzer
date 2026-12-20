"""Real store/job analysis contracts against synthetic multi-day captures."""
from urllib.parse import parse_qs, urlsplit
import pytest

from ccwa.core.errors import AppError
from ccwa.core.schema import json_value, validate_json
from ccwa.query.analysis_service import AnalysisService
from ccwa.query.analysis_contracts import register_analysis
from ccwa.query.cursors import canonical
from ccwa.query.jobs import JobManager
from ccwa.query.reads import ReadService
from ccwa.query.registry import Registry
from ccwa.store.prompt_snapshots import PromptSnapshots
from test_timeline_store import system, record, publish

RANGE = {"since": "2026-01-01T00:00:00Z", "until": "2027-01-01T00:00:00Z"}


@pytest.fixture
def analysis(system):
    reads = ReadService(system[0], system[2], system[1])
    jobs = JobManager(system[1])
    snapshots = PromptSnapshots(system[1]).start()
    service = AnalysisService(reads, jobs, snapshots=snapshots).start()
    jobs.start()
    yield service
    jobs.close()


def cursor(link):
    return parse_qs(urlsplit(link).query)["cursor"][0]


def checked(service, operation, params):
    result = service.read(operation, params)
    registry = Registry()
    register_analysis(registry, service.execute)
    validate_json(json_value(registry.get(operation).output_schema), result)
    return result


def completed(service, operation, params=None, path=None):
    args = RANGE | (params or {}) | {"_context": {"path": path or {}}}
    pending = checked(service, operation, args)
    assert service.jobs.wait_idle(30)
    if "job" not in pending["data"]:
        return pending
    job = service.jobs.get(pending["data"]["job"]["job_id"])
    assert job["state"] == "succeeded", job
    return checked(service, operation, {"cursor": cursor(pending["next"]["page"]), "_context": {"path": path or {}}})


def pages(service, operation, first, path=None):
    page = first
    while True:
        yield page
        if not page["next"]["page"]:
            break
        page = checked(service, operation, {"cursor": cursor(page["next"]["page"]), "_context": {"path": path or {}}})


def request(text="question", **extra):
    return {"model": "synthetic", "max_tokens": 20, "messages": [{"role": "user", "content": text}], **extra}


def test_retained_day_search_continues_on_its_own_snapshot_after_deletion(system, analysis):
    from ccwa.core.ids import DayRef
    from ccwa.store.bundle import BundleManager

    raw, artifacts, store = system[:3]
    old = record(system, request=request("needle before"))
    kept = [record(system, request=request(f"needle kept {n}"), stamp=1780271999999900+n)
            for n in range(2)]
    publish(system)
    bundles = BundleManager(raw, artifacts)
    before = bundles.preview_delete([DayRef(raw.source_id, old.day)])
    bundles.confirm_delete(before["preview_token"])
    first = completed(analysis, "search.list", {"q": "needle", "limit": 1})
    assert "timeline" not in store.get_snapshot(first["snapshot_id"])["capabilities"]
    result = list(pages(analysis, "search.list", first))
    assert len(result) == 2
    assert all(page["snapshot_id"] == first["snapshot_id"] for page in result)
    assert [page["data"]["items"][0]["step_id"] for page in result] == [h.step_id for h in reversed(kept)]
    assert all(page["data"]["items"][0]["session_id"] is None for page in result)


def test_search_reuses_readers_across_batches_and_preserves_frozen_stars(system, analysis, monkeypatch):
    import sqlite3

    handles = [record(system, request=request(f"needle {n}")) for n in range(34)]
    publish(system)
    selected = [handles[n].step_id for n in (0, 16, 33)]
    for step_id in selected:
        system[1].save_annotation(step_id, expected_revision=0, star=True)
    context, *_ = analysis.context("search.list", RANGE | {"q": "needle", "star": True})
    system[1].save_annotation(selected[0], expected_revision=1, star=False)
    opened = {"annotations": set(), "locations": set(), "occurrences": set()}
    connect = sqlite3.connect

    class TrackedConnection(sqlite3.Connection):
        closed = False

        def close(self):
            super().close()
            self.closed = True

    def track(*args, **kwargs):
        db = connect(*args, factory=TrackedConnection, **kwargs)
        def trace(sql):
            for name, clause in (("annotations", "FROM annotations "), ("locations", "FROM ingest_receipts r JOIN"),
                                 ("occurrences", "FROM search_occurrences")):
                if clause in sql:
                    opened[name].add(db)
        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(sqlite3, "connect", track)
    monkeypatch.setattr(analysis, "should_defer", lambda *args: True)
    pending = checked(analysis, "search.list", {"q": "needle", "snapshot_id": context["snapshot_id"]})
    assert analysis.jobs.wait_idle(20)
    assert analysis.jobs.get(pending["data"]["job"]["job_id"])["state"] == "succeeded"
    result = checked(analysis, "search.list", {"cursor": cursor(pending["next"]["page"])})
    assert result["coverage"]["scanned"] == 34 and result["coverage"]["complete"]
    assert [hit["step_id"] for hit in result["data"]["items"]] == selected[::-1]
    assert result["snapshot_id"] == context["snapshot_id"]
    assert {name: len(readers) for name, readers in opened.items()} == {
        "annotations": 1, "locations": 1, "occurrences": 1}
    for readers in opened.values():
        assert next(iter(readers)).closed
        with pytest.raises(sqlite3.ProgrammingError):
            next(iter(readers)).execute("SELECT 1")


def test_search_cross_day_unicode_zones_frozen_pages(system, analysis):
    first = record(system, request=request("x"*4095+"汉😀字 straße suffix"))
    second = record(system, stamp=1780271999999999, request=request("汉😀字 STRASSE suffix"))
    publish(system)
    page = completed(analysis, "search.list", {"q": 'STRASSE suffix', "match": "fts", "zone": ["request.text"], "limit": 1})
    assert page["coverage"]["selected"] == 2
    record(system, request=request("STRASSE suffix"))
    publish(system)
    outputs = list(pages(analysis, "search.list", page))
    hits = [hit for item in outputs for hit in item["data"]["items"]]
    assert {hit["step_id"] for hit in hits} == {first.step_id, second.step_id}
    assert len(hits) == 4 and all(hit["zone"] == "request.text" for hit in hits)
    assert any(hit["start_char"] == 4099 and hit["end_char"] == 4105 for hit in hits)
    assert len({item["snapshot_id"] for item in outputs}) == 1
    assert completed(analysis, "search.list", {"q": "汉😀字", "zone": ["response"]})["data"]["items"] == []
    with pytest.raises(AppError) as error:
        analysis.read("search.list", {"cursor": cursor(page["next"]["page"]), "q": "changed"})
    assert error.value.code == "cursor_mismatch"


def test_statistics_count_scope_before_pagination_and_missing_usage(system, analysis):
    record(system, session="one", request=request(model="a"))
    record(system, session="one", request=request(model="b"))
    record(system, session="excluded", request=request(model="b"))
    publish(system)
    page = completed(analysis, "stats.get", {"client_session_id": "one", "group_by": ["model", "usage"], "limit": 1})
    outputs = list(pages(analysis, "stats.get", page))
    assert len(outputs) == 2
    assert all(item["data"]["totals"]["step_count"] == 2 for item in outputs)
    assert outputs[0]["data"]["totals"]["usage"]["reasoning"] == {"sum": None, "known": 0, "missing": 2}
    assert {group["values"]["model"] for item in outputs for group in item["data"]["groups"]} == {"a", "b"}
    with pytest.raises(AppError):
        analysis.read("stats.get", {"group_by": ["model", "model"]})


def test_search_index_coverage_does_not_mean_only_matching_candidates(system, analysis):
    record(system, request=request("整理发布文档"))
    publish(system)
    found = completed(analysis, "search.list", {"q": "整理发布文档", "zone": ["request.text"]})
    missing = completed(analysis, "search.list", {"q": "not present", "zone": ["request.text"]})
    assert found["data"]["items"] and not missing["data"]["items"]
    assert found["data"]["index_coverage"]["indexed_parts"] == 1
    assert missing["data"]["index_coverage"]["indexed_parts"] == 1


def test_rare_search_reads_only_possible_occurrences_but_counts_every_step(system, analysis, monkeypatch):
    import sqlite3

    for word in ("ordinary", "unrelated", "ordinary"):
        record(system, request=request(word))
    chosen = record(system, request=request("x"*4095+"斑马线"))
    publish(system)
    queries, connect = [], sqlite3.connect

    def traced(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(lambda sql: queries.append(sql)
            if "FROM search_occurrences" in sql else None)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced)
    result = completed(analysis, "search.list", {"q": "斑马线", "zone": ["request", "request.text"]})
    assert [(i["step_id"], i["start_char"]) for i in result["data"]["items"]] == [(chosen.step_id, 4095)]
    assert result["coverage"]["scanned"] == 4
    assert result["data"]["index_coverage"]["indexed_parts"] == 12  # text, model and max_tokens, once each
    assert len(queries) == 1 and chosen.step_id in queries[0]
    queries.clear()
    missing = completed(analysis, "search.list", {"q": "稀有字", "zone": ["request.text"]})
    assert not missing["data"]["items"] and missing["data"]["index_coverage"]["indexed_parts"] == 4
    assert not queries


def test_error_exact_groups_full_samples_parameter_missing_and_unknown_evidence(system, analysis):
    for index in range(7):
        record(system, request=request(**({"temperature": 1} if index < 6 else {}), extra_shape={"unknown": True}),
            response={"type": "error", "error": {"type": "overloaded_error", "message": "request-id=one 1234567890123456"}})
    record(system, response={"type": "error", "error": {"type": "overloaded_error", "message": "request-id=two 1234567890123456"}})
    publish(system)
    output = completed(analysis, "errors.list")
    groups = output["data"]["items"]
    assert len(groups) == 2 and sorted(g["count"] for g in groups) == [1, 7]
    assert len({g["display_fingerprint"] for g in groups}) == 1
    large = next(g for g in groups if g["count"] == 7)
    detail = checked(analysis, "errors.list", {"cursor": cursor(large["details_link"])})
    details = [row for page in pages(analysis, "errors.list", detail) for row in page["data"]["items"]]
    assert len([row for row in details if row["kind"] == "sample"]) == 7
    temperature = next(row for row in details if row.get("path") == "/temperature")
    assert temperature["missing"] == 1 and not temperature["common"]
    unknown = completed(analysis, "unknowns.list", {"category": "unknown_field"})["data"]["items"]
    shape = next(g for g in unknown if g["protocol_path"] == "/extra_shape")
    assert shape["occurrences"] == 7 and shape["affected_steps"] == 7
    assert shape["responsibility"] == "undetermined" and shape["evidence_rule"] is None


def test_chat_stream_error_after_usage_keeps_zero_output_and_one_protocol_failure(system, analysis):
    raw = system[0]
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/chat/completions",
        "upstream_safe": "https://opencode.ai/zen/go/v1", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185500000000})
    raw.offer(handle, "request", b'{"model":"synthetic","messages":[{"role":"user","content":"sum"}],"stream":true}')
    raw.event(handle, "request_body_end")
    raw.event(handle, "upstream_send_end")
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "text/event-stream"),))
    raw.offer(handle, "response", b'data: {"id":"test","created":1,"object":"chat.completion.chunk","model":"synthetic",'
        b'"choices":[{"index":0,"delta":{"role":"assistant","content":""},"finish_reason":null}],'
        b'"usage":{"prompt_tokens":12,"completion_tokens":0,"total_tokens":12}}\n\n')
    raw.offer(handle, "response", b'data: {"error":{"message":"synthetic provider failure"}}\n\n')
    raw.finish(handle, status_code=200)
    assert raw.flush()
    publish(system)

    row, = analysis.reads.read("steps.list", RANGE)["data"]["items"]
    assert (row["capture_state"], row["parse_state"], row["status"]) == ("complete", "partial", "upstream_error")
    assert row["usage"]["input_total"] == 12 and row["usage"]["output"] == 0
    errors = completed(analysis, "errors.list", {"max_bytes": 16384})
    error, = errors["data"]["items"]
    assert (error["http_status"], error["category"], error["count"]) == (200, "protocol", 1)
    assert error["sample_step_ids"] == [handle.step_id] and error["raw_message_link"]
    assert error["raw_message"] == "synthetic provider failure"
    assert not errors["next"].get("page") and len(canonical(errors)) <= 16384
    assert not completed(analysis, "unknowns.list")["data"]["items"]


def test_comparison_long_diff_pages_normalization_and_special_characters(system, analysis):
    a = record(system, request=request(system="2026-09-27 " + "ab"*5000 + "Ａ\u200b"))
    b = record(system, request=request(system="2027-10-28 " + "ba"*5000 + "A"))
    publish(system)
    first = completed(analysis, "compare.get", {"a": a.step_id, "b": b.step_id, "part": "system", "limit": 1, "max_bytes": 6000})
    results = list(pages(analysis, "compare.get", first))
    assert not first["data"]["raw_equal"] and not first["data"]["normalized_equal"]
    changes = [c for page in results for c in page["data"]["changes"] if c["kind"] == "change"]
    assert len(changes) > 3  # a single large change also fragments within the same snapshot
    # Anchored alignment recognizes the shared periodic run, so the reported
    # difference is smaller than positional stepping; it must still exceed one
    # page budget to exercise fragment paging.
    assert sum(len(c["a_text"]) for c in changes) >= 6000
    assert any(c["code_point"] == "U+200B" for page in results for c in page["data"]["special_characters"])
    assert all(len(canonical(page)) <= 6000 for page in results)
    for side, step in (("a", a), ("b", b)):
        section = checked(analysis, "compare.get", {"cursor": cursor(first["data"]["section_links"][side])})
        assert section["data"]["series"] == "sections_"+side
        assert step.step_id in section["data"]["items"][0]["read_link"]
    equal = completed(analysis, "compare.get", {"a": a.step_id, "b": a.step_id, "part": "system"})
    assert equal["data"]["raw_equal"] and equal["data"]["changes"] == []


def test_comparison_named_section_links_keep_an_empty_side_null(system, analysis):
    first, second = record(system), record(system, request=request(system="only b"))
    publish(system)
    value = completed(analysis, "compare.get", {"a": first.step_id, "b": second.step_id})
    assert value["data"]["section_links"]["a"] is None
    assert value["data"]["section_links"]["b"] == value["next"]["parts"][0]


def test_long_prompt_insertion_is_one_small_aligned_change(system, analysis):
    text = "".join(f"Rule {i}: preserve evidence and exact input boundaries.\n" for i in range(350))
    a = record(system, request=request(system=text))
    b = record(system, request=request(system="added"+text))
    publish(system)
    page = completed(analysis,"compare.get",{"a":a.step_id,"b":b.step_id,"part":"system","max_bytes":32768})
    assert page["next"]["page"] is None
    changes = [c for c in page["data"]["changes"] if c["kind"] == "change"]
    assert len(changes) == 1
    assert changes[0]["operation"] == "insert" and changes[0]["b_text"] == "added"
    assert len(canonical(page)) < 32768


def test_adding_tool_does_not_replace_following_definitions(system, analysis):
    tools = [{"name":f"Tool{i}","description":f"description {i} "+"unchanged "*200,"input_schema":{"type":"object"}} for i in range(4)]
    extra = {"name":"Extra","description":"new tool","input_schema":{"type":"object"}}
    a = record(system,request=request(system="Preserve system boundary",tools=tools))
    b = record(system,request=request(system="Preserve system boundary",tools=[extra,*tools]))
    publish(system)
    page = completed(analysis,"compare.get",{"a":a.step_id,"b":b.step_id,"part":"system_and_tools","max_bytes":32768})
    assert page["next"]["page"] is None
    changes = [c for c in page["data"]["changes"] if c["kind"] == "change"]
    assert changes and all(c["operation"] == "insert" for c in changes)
    assert not any("unchanged" in c["b_text"] for c in changes)


def test_system_and_tools_compare_answers_both_sections_without_user_history(system, analysis):
    tool = {"name": "Read", "description": "synthetic", "input_schema": {"type": "object"}}
    first = record(system, request=request("private history A", system="system A", tools=[tool]))
    second = record(system, request=request("private history B", system="system B", tools=[tool | {"name": "Write"}]))
    publish(system)
    value = completed(analysis, "compare.get", {"a": first.step_id, "b": second.step_id, "part": "system_and_tools"})
    data = value["data"]
    # The tool preserves its definition, description and schema content refs.
    assert data["sections"] == {"a": 4, "b": 4}
    assert not data["raw_equal"]
    assert "private history" not in str(data["changes"])
    for side in ("a", "b"):
        sections = checked(analysis, "compare.get", {"cursor": cursor(data["section_links"][side])})
        refs = [ref["json_pointer"] for s in sections["data"]["items"] for ref in s["source_refs"]]
        assert any(ref.startswith("/system") for ref in refs)
        assert any(ref.startswith("/tools") for ref in refs)
        assert all(ref.startswith(("/system", "/tools")) for ref in refs)


def test_system_and_definitions_compares_whole_tools_once_without_reusing_expanded_results(system, analysis):
    import json

    tools = [{"type": "function", "function": {"name": f"Read_{i:02}", "description": "item " * 146,
              "parameters": {"type": "object", "properties": {"file": {"type": "string"}}}}} for i in range(23)]
    a = record(system, request=request("first private question", system="code", tools=tools))
    b = record(system, request=request("second private question", system="summary", tools=[]))
    publish(system)
    full = completed(analysis, "compare.get", {"a": a.step_id, "b": b.step_id, "part": "system_and_tools"})
    assert full["data"]["sections"] == {"a": 70, "b": 1} and full["next"]["page"]
    for left, right, side in ((a, b, "a"), (b, a, "b")):
        args = {"a": left.step_id, "b": right.step_id, "part": "system_and_definitions",
                "max_bytes": 31000, "snapshot_id": full["snapshot_id"]}
        result = checked(analysis, "compare.get", args)
        assert result["next"]["page"] is None and len(canonical(result)) <= 31000
        data = result["data"]
        assert data["part"] == args["part"] and data["sections"][side] == 24
        assert all("private question" not in str(c) for c in data["changes"])
        raw = [c[side+"_text"] for c in data["changes"] if c["operation"] != "replace"]
        assert [json.loads(s) for s in raw] == tools
        assert "".join(c[side+"_text"] for c in data["changes"] if c["operation"] == "replace") == "code"
        link = data["section_links"][side]
        sections = checked(analysis, "compare.get", {"cursor": cursor(link)})["data"]["items"]
        definitions = [s for s in sections if s["kind"] == "tool_definition"]
        assert [s["source_refs"][0]["json_pointer"] for s in definitions] == [f"/tools/{i}" for i in range(23)]
        assert all(s["read_link"] and s["length"] == len(v) for s, v in zip(definitions, raw))


def test_system_and_definitions_preserves_repeated_definitions_and_exact_offsets_across_pages(system, analysis):
    import json

    tool = {"name": "Echo", "description": "同一段😀" * 240, "input_schema": {"type": "object"}}
    empty = record(system, request=request())
    repeated = record(system, request=request(tools=[tool, tool]))
    publish(system)
    args = {"a": empty.step_id, "b": repeated.step_id, "part": "system_and_definitions", "max_bytes": 6000}
    result = completed(analysis, "compare.get", args)
    all_pages = list(pages(analysis, "compare.get", result))
    assert len(all_pages) > 1 and all(len(canonical(p)) <= 6000 for p in all_pages)
    actual = ""
    for p in all_pages:
        assert p["data"]["sections"] == {"a": 0, "b": 2}
        for c in p["data"]["changes"]:
            assert c["b_start"] == len(actual) and c["operation"] == "insert"
            actual += c["b_text"]
            assert c["b_end"] == len(actual)
    assert actual == json.dumps(tool) * 2
    with pytest.raises(AppError) as bad:
        analysis.read("compare.get", {"cursor": cursor(result["next"]["page"]), "part": "system_and_tools"})
    assert bad.value.code == "cursor_mismatch"


def test_system_and_definitions_never_pairs_missing_system_text_with_tool_json(system, analysis):
    import json

    tool = {"name": "Read", "description": "read one item", "input_schema": {}}
    a = record(system, request=request(system="title"))
    b = record(system, request=request(tools=[tool]))
    c = record(system, request=request(tools=[tool | {"namespace": "file"}]))
    publish(system)
    args = {"a": a.step_id, "b": b.step_id, "part": "system_and_definitions"}
    data = completed(analysis, "compare.get", args)["data"]
    assert [(v["operation"], v["a_text"], v["b_text"]) for v in data["changes"]] == [
        ("delete", "title", ""), ("insert", "", json.dumps(tool))]
    with pytest.raises(AppError) as bad:
        analysis.read("compare.get", RANGE | args | {"b": c.step_id})
    assert bad.value.code == "source_unavailable"
    with pytest.raises(AppError) as bad:
        analysis.read("compare.get", RANGE | args | {"b": "snapshot:00000000-0000-4000-8000-000000000001"})
    assert bad.value.code == "bad_parameter" and bad.value.details["reason"] == "requires_recorded_steps"


def test_system_and_definitions_requires_complete_definition_evidence(system, analysis, monkeypatch):
    tool = {"name": "Read", "description": "one", "input_schema": {}}
    valid = record(system, request=request(tools=[tool]))
    missing = record(system, request=request(tools={"not": "a list"}))
    publish(system)
    args = RANGE | {"a": valid.step_id, "b": missing.step_id, "part": "system_and_definitions"}
    with pytest.raises(AppError) as bad:
        analysis.read("compare.get", args)
    assert bad.value.code == "source_unavailable"
    original = analysis.reads.project

    def without_raw_definition(*params):
        row, predicate, parsed, root = original(*params)
        return row, predicate, parsed | {"parts": [p for p in parsed["parts"] if p["kind"] != "tool_definition"]}, root

    monkeypatch.setattr(analysis.reads, "project", without_raw_definition)
    with pytest.raises(AppError) as bad:
        analysis.read("compare.get", args | {"b": valid.step_id})
    assert bad.value.code == "source_unavailable"


def test_tool_result_long_text_is_occurrence_scoped_and_complete(system, analysis):
    answer = {"id": "r", "type": "message", "role": "assistant", "model": "synthetic", "content": [
        {"type": "tool_use", "id": "call", "name": "Read", "input": {"file_path": "synthetic.txt"}}], "stop_reason": "tool_use"}
    record(system, response=answer, actor="a")
    text = "完整😀"*4000
    record(system, stamp=1780185600000000, actor="a", request=request(messages=[
        {"role": "user", "content": "question"}, {"role": "assistant", "content": answer["content"]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call", "content": text}]}]))
    publish(system)
    call = analysis.reads.read("tools.list", RANGE)["data"]["items"][0]
    path = {"id": call["tool_call_id"]}
    result = completed(analysis, "tools.result", {"occurrence_id": call["result_occurrences"][0], "max_bytes": 6000}, path)
    values = list(pages(analysis, "tools.result", result, path))
    assert "".join(v["data"]["content"]["text"] for v in values) == text
    assert len(values) > 2 and all(len(canonical(value)) <= 6000 for value in values)
    with pytest.raises(AppError) as error:
        analysis.read("tools.result", {"cursor": cursor(result["next"]["page"]), "_context": {"path": {"id": "other"}}})
    assert error.value.code == "cursor_mismatch"


def test_tool_media_results_are_declarations_and_raw_references_with_exact_ownership(system, analysis):
    answer = {"id": "r", "type": "message", "role": "assistant", "model": "synthetic", "content": [
        {"type": "tool_use", "id": "media", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "other", "name": "Write", "input": {}}], "stop_reason": "tool_use"}
    record(system, response=answer, actor="a")
    images = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "c3ludGhldGlj"}}
              for _ in range(2)]
    record(system, stamp=1780185600000000, actor="a", request=request(messages=[
        {"role": "user", "content": "question"}, {"role": "assistant", "content": answer["content"]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "media", "content": images},
                                     {"type": "tool_result", "tool_use_id": "other", "content": "saved"}]}]))
    publish(system)
    calls = {call["name"]: call for call in analysis.reads.read("tools.list", RANGE)["data"]["items"]}
    occurrence = calls["Read"]["result_occurrences"][0]
    path = {"id": calls["Read"]["tool_call_id"]}
    first = completed(analysis, "tools.result", {"occurrence_id": occurrence, "limit": 1}, path)
    results = list(pages(analysis, "tools.result", first, path))
    assert len(results) == 2
    media = [item for page in results for item in page["data"]["content"]["media"]]
    assert all(page["data"]["content"]["kind"] == "binary_reference" for page in results)
    assert all(item["declared_mime"] == "image/png" and item["source_refs"] and "/raw?" in item["raw_link"] for item in media)
    assert "c3ludGhldGlj" not in str(results)  # never expand/decode binary data in the reference DTO
    with pytest.raises(AppError) as error:
        analysis.read("tools.result", RANGE | {"occurrence_id": occurrence, "_context": {"path": {"id": calls["Write"]["tool_call_id"]}}})
    assert error.value.code == "not_found"
    with pytest.raises(AppError) as error:
        analysis.read("tools.result", RANGE | {"occurrence_id": occurrence, "exclude_session": calls["Read"].get("session_id") or
            analysis.reads.read("sessions.list", RANGE)["data"]["items"][0]["session_id"], "_context": {"path": path}})
    assert error.value.code == "not_found"


def test_search_uses_recorded_part_order_not_opaque_identifier_order(system, analysis):
    record(system, request=request(messages=[{"role": "user", "content": "needle first"},
        {"role": "assistant", "content": "needle second"}, {"role": "user", "content": "needle third"}]))
    publish(system)
    result = completed(analysis, "search.list", {"q": "needle", "zone": ["request.text"], "limit": 1})
    hits = [hit for page in pages(analysis, "search.list", result) for hit in page["data"]["items"]]
    assert [hit["snippet"] for hit in hits] == ["needle first", "needle second", "needle third"]


def test_alignment_limit_is_visible_on_each_frozen_page(system, analysis):
    a = record(system, request=request(system="a\n"*33000+"x"))
    b = record(system, request=request(system="different"))
    publish(system)
    first = completed(analysis, "compare.get", {"a": a.step_id, "b": b.step_id, "part": "system", "max_bytes": 6000})
    results = list(pages(analysis, "compare.get", first))
    assert len(results) > 1
    assert all(p["data"]["alignment_limits"] == ["line_count"] for p in results)
    assert all(len(canonical(p)) <= 6000 for p in results)

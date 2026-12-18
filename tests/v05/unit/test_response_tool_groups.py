# feature_ids: PRO-02, PRO-03, TOOL-03, SEQ-01
"""Synthetic Responses requests with tool groups in additional_tools."""
import json

import pytest

from ccwa.core.errors import AppError
from ccwa.query.timeline_projection import changes
from ccwa.timeline.content import reader_for
from support.protocol_samples import PATHS, complete_body, encoded
from test_analysis_queries import RANGE, analysis, checked, completed, cursor
from test_timeline import make_step
from test_timeline_store import system, publish, record


TOOL = {"type": "function", "name": "lookup", "parameters": {"type": "object"}, "strict": True}
GROUP = {"type": "namespace", "name": "math", "description": "Calculate.", "tools": [
    {"type": "custom", "name": "square", "format": {"type": "text"}}, TOOL]}


def inputs(tools):
    return [{"type": "additional_tools", "role": "developer", "tools": tools},
            {"role": "user", "content": "private test question"}]


def capture(raw, tools, *, base=()):
    body = {"model": "synthetic-model", "input": inputs(tools), "tools": list(base)}
    handle = raw.begin({"line_id": "line", "method": "POST", "path": PATHS["responses"],
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json")],
        "started_utc_us": 1780185500000000})
    raw.offer(handle, "request", encoded(body))
    raw.event(handle, "request_body_end")
    raw.event(handle, "upstream_send_end")
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.offer(handle, "response", encoded(complete_body("responses")))
    raw.finish(handle, status_code=200)
    assert raw.flush()
    return handle.step_id


def test_compare_complete_group_once_including_empty_and_repeated_groups(system, analysis):
    empty = capture(system[0], [])
    extra = [GROUP, GROUP | {"tools": []}, GROUP, TOOL]
    full = capture(system[0], extra, base=[TOOL])
    publish(system)
    page = completed(analysis, "compare.get", {"a": empty, "b": full, "part": "system_and_definitions"})
    data = page["data"]
    assert not page["next"]["page"] and data["sections"] == {"a": 0, "b": 5}
    assert "".join(c["b_text"] for c in data["changes"]) == "".join(encoded(v).decode() for v in [TOOL, *extra])
    sections = checked(analysis, "compare.get", {"cursor": cursor(data["section_links"]["b"])})["data"]["items"]
    assert [s["source_refs"][0]["json_pointer"] for s in sections] == [
        "/tools/0", *[f"/input/0/tools/{i}" for i in range(4)]]
    assert all(s["read_link"] for s in sections)


def test_only_the_namespace_name_changes_in_both_comparisons(system, analysis):
    left = capture(system[0], [GROUP])
    right = capture(system[0], [GROUP | {"name": "science"}])
    publish(system)
    for part in ("system_and_tools", "system_and_definitions"):
        data = completed(analysis, "compare.get", {"a": left, "b": right, "part": part})["data"]
        assert not data["raw_equal"] and data["changes"]
        assert "private test question" not in json.dumps(data["changes"])


@pytest.mark.parametrize("updated", [
    GROUP | {"description": "Calculate twice."},
    GROUP | {"tools": [GROUP["tools"][0], TOOL | {"strict": False}]},
    GROUP | {"name": "other"},
])
def test_changes_table_tracks_the_complete_tool_definition(updated):
    first, same, changed = [make_step(i, protocol="responses", messages=inputs([item]))
                            for i, item in enumerate((GROUP, GROUP, updated))]
    reader = reader_for([first, same, changed])
    assert changes(same, first, reader)["tools_change"] == "same"
    assert changes(changed, same, reader)["tools_change"] == "changed"


@pytest.mark.parametrize("corruption", ["parent", "child", "pointer", "count", "invalid"])
def test_compare_does_not_infer_missing_namespace_evidence(system, analysis, monkeypatch, corruption):
    sid = capture(system[0], [GROUP if corruption != "invalid" else GROUP | {"tools": "broken"}])
    publish(system)
    project = analysis.reads.project
    def damaged(*args):
        row, pred, parsed, root = project(*args)
        parts = []
        for p in parsed["parts"]:
            payload = p["payload"]
            if "namespace_size" in payload:
                if corruption == "parent":
                    continue
                if corruption == "pointer":
                    p = p | {"source_refs": [ref | {"json_pointer": "/tools/100"} for ref in p["source_refs"]]}
                if corruption == "count":
                    p = p | {"payload": payload | {"namespace_size": 3}}
            if payload.get("definition_index") == 0 and corruption == "child":
                continue
            parts.append(p)
        return row, pred, parsed | {"parts": parts}, root
    monkeypatch.setattr(analysis.reads, "project", damaged)
    with pytest.raises(AppError) as caught:
        analysis.read("compare.get", RANGE | {"a": sid, "b": sid, "part": "system_and_definitions"})
    assert caught.value.code == "source_unavailable"


@pytest.mark.parametrize("during_request", [True, False])
def test_interruption_records_which_side_lost_the_tool_evidence(monkeypatch, during_request):
    from ccwa.protocol.builder import Builder
    from ccwa.protocol.types import ParseStop

    first = make_step(1, protocol="responses", messages=inputs([GROUP]))
    original = Builder.field
    def interrupt(self, state, name, value, ref, *args, **kwargs):
        if (ref.json_pointer == "/input/0/tools/0" if during_request else ref.direction == "response"):
            raise ParseStop("memory_budget_exceeded")
        return original(self, state, name, value, ref, *args, **kwargs)
    monkeypatch.setattr(Builder, "field", interrupt)
    second = make_step(2, protocol="responses", messages=inputs([GROUP]))
    assert second.parsed.coverage.state == "partial"
    row = changes(second, first, reader_for([first, second]))
    assert row["tools_change"] == ("unknown" if during_request else "same")
    assert ("request:memory_budget_exceeded" in second.parsed.coverage.reasons) == during_request


@pytest.mark.parametrize("version,group", [
    ("0.5.4", GROUP),
    ("0.5.3", {"type": "namespace", "name": "empty", "tools": []}),
    ("0.5.2", GROUP),
])
def test_frozen_responses_without_namespace_evidence(system, analysis, monkeypatch, version, group):
    a = capture(system[0], [group])
    b = capture(system[0], [group | {"name": "other"}])
    ordinary = record(system, request={"model": "m", "tools": [{"name": "Read", "input_schema": {}}],
                                       "messages": [{"role": "user", "content": "sample"}]})
    publish(system)
    original = analysis.reads.project

    def old_projection(*args):
        row, pred, parsed, root = original(*args)
        parts = [p for p in parsed["parts"] if "namespace_size" not in p["payload"]]
        for part in parts:
            part["payload"].pop("namespace_description", None)
        return row, pred, parsed | {"parser_version": version, "parts": parts}, root

    monkeypatch.setattr(analysis.reads, "project", old_projection)
    params = RANGE | {"a": a, "b": b}
    system_page = checked(analysis, "compare.get", params | {"part": "system"})
    frozen = params | {"snapshot_id": system_page["snapshot_id"]}
    assert checked(analysis, "compare.get", frozen | {"part": "response"})["data"]["raw_equal"]
    other = frozen | {"a": ordinary.step_id, "b": ordinary.step_id, "part": "system_and_tools"}
    assert checked(analysis, "compare.get", other)["data"]["raw_equal"]
    for mode in ("system_and_tools", "tools", "system_and_definitions"):
        with pytest.raises(AppError) as error:
            checked(analysis, "compare.get", frozen | {"part": mode})
        assert error.value.code == "source_unavailable"

"""Query real stores with many synthetic Messages deltas for one short part."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.cursors import canonical
from test_analysis_queries import analysis, completed
from test_query_reads import system, read, replay


def streamed(raw, count, marker="SearchCheckOmega"):
    h = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json"),
        ("user-agent", "claude-cli/2.1.280"), ("x-claude-code-session-id", "many-deltas")]})
    raw.offer(h, "request", json.dumps({"model": "synthetic", "stream": True, "max_tokens": 4200,
        "messages": [{"role": "user", "content": "Write a test comment."}]}).encode())
    raw.event(h, "request_body_end")
    raw.event(h, "upstream_send_end")
    raw.event(h, "response_headers", {"status_code": 200}, headers=(("content-type", "text/event-stream"),))
    def event(kind, **payload):
        return "event: " + kind + "\ndata: " + json.dumps({"type": kind, **payload}) + "\n\n"
    body = event("message_start", message={"id": "m", "type": "message", "role": "assistant",
        "model": "synthetic", "content": [], "usage": {"input_tokens": 3, "output_tokens": 0}})
    body += event("content_block_start", index=0, content_block={"type": "text", "text": ""})
    chars = ["开"] + ["a"] * count + [marker, "尾"]
    body += "".join(event("content_block_delta", index=0, delta={"type": "text_delta", "text": c}) for c in chars)
    body += event("content_block_stop", index=0)
    body += event("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": count})
    body += event("message_stop")
    raw.offer(h, "response", body.encode())
    raw.finish(h, status_code=200)
    assert raw.flush()
    return h.step_id, "".join(chars)


def setup_stream(system, count=80):
    step, expected = streamed(system[0], count)
    replay(system)
    page = read(system, "steps.get", {"max_bytes": 16384}, {"id": step})
    assert len(canonical(page)) <= 16384
    item = next(p for p in page["data"]["parts"] if p["direction"] == "response" and p["kind"] == "text")
    day = DayRef(**{k: system[0].get_days()[0][k] for k in ("source_id", "day")})
    store = system[2]
    data = store.read_entity(day, "protocol", step, store.get_generation(day))["normalized"]
    refs = next(p for p in data["parts"] if p["part_id"] == item["part_id"])["source_refs"]
    assert len(refs) > count and len(refs) == item["source_refs_total"]
    return {"id": step, "part": item["part_id"]}, item["field"], expected, refs, page["snapshot_id"]


def test_streamed_search_hit_fits_and_keeps_original_location(system, analysis):
    path, field, text, refs, _ = setup_stream(system)
    result = completed(analysis, "search.list", {"q": "SearchCheckOmega", "max_bytes": 16384})
    assert len(canonical(result)) <= 16384 and result["coverage"]["complete"]
    hit, = result["data"]["items"]
    assert hit["step_id"] == path["id"] and hit["part_id"] == path["part"] and hit["field"] == field
    assert hit["source_refs_total"] == len(refs) and hit["source_refs_truncated"]
    assert hit["source_refs"] == refs[:len(hit["source_refs"])] and hit["source_refs"]
    assert text[hit["start_char"]:hit["end_char"]] == "SearchCheckOmega"
    params = parse_qs(urlsplit(hit["read_link"]).query)
    assert params["snapshot_id"] == [result["snapshot_id"]]
    value = read(system, "steps.part", {"field": field, "snapshot_id": result["snapshot_id"]}, path)
    assert value["data"]["text"] == text


def test_earlier_search_cache_with_full_sources_keeps_a_bounded_public_hit(system, analysis, monkeypatch):
    _, _, _, refs, _ = setup_stream(system)
    original = analysis.cache.rows
    compact = []

    def historical_rows(*args, **kwargs):
        rows = original(*args, **kwargs)
        for row in rows:
            data = row["data"]
            compact.append((len(data["source_refs"]), data["source_refs_total"]))
            data.pop("source_refs_total")
            data.pop("source_refs_truncated")
            data["source_refs"] = refs
        return rows

    monkeypatch.setattr(analysis.cache, "rows", historical_rows)
    page = completed(analysis, "search.list", {"q": "SearchCheckOmega", "max_bytes": 16384})
    hit, = page["data"]["items"]
    assert compact == [(len(hit["source_refs"]), len(refs))]
    assert hit["source_refs_truncated"] and hit["source_refs_total"] == len(refs)
    assert len(canonical(page)) <= 16384


def test_part_content_and_all_source_coordinates_have_independent_frozen_pages(system):
    path, field, text, refs, snapshot = setup_stream(system, 190)
    params = {"snapshot_id": snapshot, "field": field, "max_bytes": 4096}
    page = read(system, "steps.part", params, path)
    assert page["data"]["text"] == text and page["data"]["is_last"] and not page["next"]["parts"]
    gathered = []
    first = True
    while True:
        assert page["snapshot_id"] == snapshot and len(canonical(page)) <= 4096
        value = page["data"]
        assert value["source_refs"] and value["source_refs_total"] == len(refs)
        assert value["source_refs_offset"] == len(gathered) and value["source_refs_truncated"]
        if not first:
            assert value["text"] == "" and value["offset_chars"] == len(text) and value["is_last"]
        gathered.extend(value["source_refs"])
        assert len(gathered) <= len(refs)
        if not value["source_refs_next"]:
            break
        cursor = parse_qs(urlsplit(value["source_refs_next"]).query)["cursor"][0]
        if first:
            for changed, target in [({"max_bytes": 16384}, path), ({}, path | {"part": "another"})]:
                with pytest.raises(AppError) as e:
                    read(system, "steps.part", {"cursor": cursor, **changed}, target)
                assert e.value.code == "cursor_mismatch"
        first = False
        page = read(system, "steps.part", {"cursor": cursor}, path)
    assert gathered == refs
    full = read(system, "steps.part", params | {"max_bytes": 262144, "view": "full"}, path)
    assert full["data"]["text"] == text and full["data"]["source_refs"] == refs
    assert not full["data"]["source_refs_truncated"] and not full["data"]["source_refs_next"]
    system[2].release_snapshot(snapshot)
    with pytest.raises(AppError) as e:
        read(system, "steps.part", {"cursor": cursor}, path)
    assert e.value.code == "cursor_expired"


def test_text_offset_and_link_are_independent_of_source_paging(system):
    path, field, text, refs, snapshot = setup_stream(system)
    page = read(system, "steps.part", {"snapshot_id": snapshot, "field": field,
        "length_chars": 12, "max_bytes": 4096}, path)
    assert page["data"]["text"] == text[:12] and not page["data"]["is_last"]
    assert page["data"]["source_refs_next"] and page["data"]["source_refs_total"] == len(refs)
    params = {k: v[0] for k, v in parse_qs(urlsplit(page["next"]["parts"][0]).query).items()}
    for k in ("offset_chars", "max_bytes"):
        params[k] = int(params[k])
    tail = read(system, "steps.part", params, path)
    assert tail["data"]["text"] == text[12:] and tail["data"]["is_last"]

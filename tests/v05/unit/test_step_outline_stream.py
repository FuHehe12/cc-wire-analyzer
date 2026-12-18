"""The small outline must still describe both sides of a streamed exchange."""
import json
from urllib.parse import parse_qs, urlsplit

from ccwa.query.cursors import canonical
from test_query_reads import read, replay, system


def recorded_step(system):
    raw = system[0]
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages",
        "upstream_safe": "https://synthetic.invalid", "headers": [("content-type", "application/json"),
        ("user-agent", "claude-cli/2.1.334"), ("x-claude-code-session-id", "synthetic-outline")]})
    messages = [{"role": "assistant" if i%2 else "user", "content": "snippet "+str(i)} for i in range(17)]
    raw.offer(handle, "request", json.dumps({"model": "synthetic", "max_tokens": 128, "stream": True,
                                               "messages": messages}).encode())
    raw.event(handle, "request_body_end")
    raw.event(handle, "upstream_send_end")
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "text/event-stream"),))

    def emit(kind, **data):
        body = "event: "+kind+"\ndata: "+json.dumps({"type": kind, **data})+"\n\n"
        assert raw.offer(handle, "response", body.encode())

    emit("message_start", message={"type": "message", "id": "m", "role": "assistant", "content": [],
                                   "model": "synthetic", "usage": {"input_tokens": 5, "output_tokens": 0}})
    emit("content_block_start", index=0, content_block={"type": "thinking", "thinking": ""})
    for i in range(38):
        emit("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "ab "})
    emit("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "opaque-marker"})
    emit("content_block_stop", index=0)
    emit("content_block_start", index=1, content_block={"type": "text", "text": ""})
    for char in "321":
        emit("content_block_delta", index=1, delta={"type": "text_delta", "text": char})
    emit("content_block_stop", index=1)
    emit("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 12})
    emit("message_stop")
    raw.finish(handle, status_code=200)
    assert raw.flush()
    replay(system)
    return {"id": handle.step_id}


def test_no_signature_preview_in_either_step_or_response(system):
    path = recorded_step(system)
    for operation in ("steps.get", "steps.response"):
        page = read(system, operation, {"max_bytes": 262144}, path)
        signature, = [row for row in page["data"]["parts"] if row["visibility"] == "signature"]
        assert signature["field"] == "signature_ref"
        assert signature["preview"] is None
        assert b"opaque-marker" not in canonical(page)


def test_bounded_outline_keeps_answer_and_request_then_covers_original_order(system):
    path = recorded_step(system)
    head = read(system, "steps.get", {"max_bytes": 16384}, path)
    parts = head["data"]["parts"]
    assert any(p["direction"] == "response" and p["preview"] == "321" for p in parts)
    assert any(p["direction"] == "request" and p["preview"] == "snippet 16" for p in parts)
    reasoning, = [p for p in parts if p["kind"] == "reasoning" and p["visibility"] == "plain"]
    assert reasoning["source_refs_total"] >= 38 and reasoning["source_refs_truncated"]
    assert 0 < len(reasoning["source_refs"]) <= 4
    snapshot = head["snapshot_id"]
    full = read(system, "steps.get", {"view": "full", "max_bytes": 262144, "snapshot_id": snapshot}, path)
    expected = full["data"]["parts"]
    assert not full["next"]["page"] and len(expected) > len(parts)
    actual = []
    while True:
        assert head["snapshot_id"] == snapshot and len(canonical(head)) <= 16384
        assert head["data"]["parts"]
        actual.extend(head["data"]["parts"])
        assert len(actual) <= len(expected)
        if not head["next"]["page"]:
            break
        cursor = parse_qs(urlsplit(head["next"]["page"]).query)["cursor"][0]
        head = read(system, "steps.get", {"cursor": cursor}, path)
    for small, big in zip(actual, expected, strict=True):
        assert small["source_refs"] == big["source_refs"][:len(small["source_refs"])]
        assert small["source_refs_truncated"] == (len(small["source_refs"]) < big["source_refs_total"])
        assert small | {key: big[key] for key in ("source_refs", "source_refs_truncated")} == big
    body = read(system, "steps.part", {"snapshot_id": snapshot, "field": reasoning["field"],
                "view": "full", "max_bytes": 262144}, path | {"part": reasoning["part_id"]})["data"]
    assert body["text"] == "ab "*38
    assert len(body["source_refs"]) == reasoning["source_refs_total"] and not body["source_refs_next"]
    assert body["source_refs"][:len(reasoning["source_refs"])] == reasoning["source_refs"]

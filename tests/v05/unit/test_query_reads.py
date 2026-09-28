"""Replay and query real SQLite facts across fixed cursor/content revisions."""
import json
from urllib.parse import urlsplit, parse_qs

import pytest

from ccwa.core.errors import AppError
from ccwa.core.schema import validate_json
from ccwa.query.read_contracts import register_reads
from ccwa.query.reads import ReadService
from ccwa.query.registry import Registry
from ccwa.query.workers import ReplayWorkers
from ccwa.store import CaptureStore, ExchangeStart
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.derived import DerivedStore


@pytest.fixture
def system(tmp_path):
    raw = CaptureStore(tmp_path).start()
    artifacts = ArtifactStore(tmp_path).start()
    derived = DerivedStore(raw.catalog, artifacts).start()
    query = ReadService(raw, derived, artifacts)
    workers = ReplayWorkers(raw, derived, lambda: None)
    yield raw, artifacts, derived, query, workers
    raw.close()
    artifacts.close()


def record(raw, text="hello", model="synthetic"):
    handle = raw.begin({"line_id": "line", "method": "POST", "path": "/v1/messages", "upstream_safe": "https://synthetic.invalid",
        "request_headers": (("content-type", "application/json"),)})
    raw.offer(handle, "request", json.dumps({"model": model, "max_tokens": 20,
        "messages": [{"role": "user", "content": "synthetic question"}]}).encode())
    raw.event(handle, "response_headers", {"status_code": 200}, headers=(("content-type", "application/json"),))
    raw.offer(handle, "response", json.dumps({"id": "fixture-message", "type": "message", "role": "assistant",
        "model": model, "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
        "usage": {"input_tokens": 4, "output_tokens": 3}}).encode())
    raw.finish(handle, status_code=200)
    raw.flush()
    return handle.step_id


def replay(system):
    raw, _, _, _, workers = system
    staged = [workers.replay_day(item) for item in raw.get_watermarks()]
    assert all(staged)
    workers.timeline.refresh(staged)


def read(system, operation="steps.list", params=None, path=None):
    result = system[3].read(operation, (params or {}) | {"_context": {"path": path or {}}})
    registry = Registry()
    register_reads(registry, lambda *args: None)
    validate_json(dict(registry.get(operation).output_schema), result)
    return result


def test_pending_rows_survive_then_real_parser_publishes(system):
    step = record(system[0])
    before = read(system)
    assert before["data"]["items"][0]["step_id"] == step
    assert before["data"]["items"][0]["parse_state"] == "pending"
    replay(system)
    after = read(system)
    assert after["data"]["items"][0]["model"] == "synthetic"
    assert after["data"]["items"][0]["parse_state"] == "complete"
    assert read(system, "steps.get", {"snapshot_id": before["snapshot_id"]}, {"id": step})["data"]["pending"]


def test_keyset_freezes_new_records_annotations_and_cursor_budget(system):
    raw, artifacts, _, query, _ = system
    first, second = record(raw), record(raw)
    replay(system)
    page = read(system, params={"limit": 1})
    assert page["data"]["items"][0]["step_id"] == second
    record(raw)
    artifacts.save_annotation(first, expected_revision=0, star=True, note="later")
    cursor = parse_qs(urlsplit(page["next"]["page"]).query)["cursor"][0]
    tail = read(system, params={"cursor": cursor})
    assert [row["step_id"] for row in tail["data"]["items"]] == [first]
    assert tail["data"]["items"][0]["annotation"]["star"] is False
    assert not tail["truncated"]
    with pytest.raises(AppError) as error:
        read(system, params={"cursor": cursor, "limit": 2})
    assert error.value.code == "cursor_mismatch"
    query.cursors.secret = b"another-boot"
    with pytest.raises(AppError) as error:
        read(system, params={"cursor": cursor})
    assert error.value.code == "bad_parameter"
    assert error.value.details["reason"] == "invalid_cursor"


def test_content_is_reconstructed_on_unicode_boundaries_with_budget(system):
    text = "中😀e\u0301<&>👨‍👩‍👧‍👦🇨🇳"*600
    step = record(system[0], text)
    replay(system)
    outline = read(system, "steps.get", path={"id": step})
    links = outline["data"]["parts"]
    content = next(item for item in links if item["unicode_chars"] == len(text))
    target = {"id": step, "part": content["part_id"]}
    params = {"snapshot_id": outline["snapshot_id"], "field": content["field"], "max_bytes": 3500}
    import regex
    boundaries = {0, *(match.end() for match in regex.finditer(r"\X", text))}
    joined = ""
    while True:
        result = read(system, "steps.part", params, target)
        assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 3500
        assert result["data"]["offset_chars"] == len(joined)
        joined += result["data"]["text"]
        assert len(joined) in boundaries
        if result["data"]["is_last"]:
            break
        params["offset_chars"] = len(joined)
    assert joined == text

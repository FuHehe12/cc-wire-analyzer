"""Metadata retention and bounded evidence hints, with no request/response text."""
from datetime import datetime, timezone

from ccwa.store.artifacts import ArtifactStore
from ccwa.store.usage import UsageStore
from ccwa.query.usage import suggestions
from ccwa.query.registry import build_registry
from ccwa.app.runtime import runtime_schema


def test_usage_midnight_retention_and_flush(tmp_path):
    stamp = [int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()*1_000_000)]
    artifacts = ArtifactStore(tmp_path, clock_us=lambda: stamp[0]).start()
    usage = UsageStore(artifacts, keep_days=2).start()
    def record():
        usage.record(operation_id="steps.list", parameter_names=["cursor", "source", "cursor"],
            status=200, response_bytes=450, elapsed_ms=12, truncated=True, request_id="synthetic")
        usage.queue.join()
    try:
        record()
        stamp[0] += 3*86400*1_000_000
        record()
        view = usage.view()
        assert view["operations"][0]["calls"] == 1
        assert view["recent"][0]["day"] == "2026-01-04"
        assert view["recent"][0]["parameter_names"] == ["cursor", "source"]
        assert view["health"] == {"failed_count": 0, "dropped_count": 0}
    finally:
        usage.close()
        artifacts.close()


def test_usage_hints_are_bounded_and_do_not_claim_shared_caller():
    registry = build_registry(lambda: {}, runtime_schema=runtime_schema())
    view = {"operations": [{"operation_id": "unknown", "errors": 8, "truncated_responses": 4}],
        "recent": [{"ordinal": n, "operation_id": "unknown", "status": 400 if n < 2 else 200,
            "parameter_names": ["cursor"], "at": n*1_000_000} for n in range(5)]}
    rows = suggestions(view, registry)
    assert len(rows) == 3
    assert {row["signal"] for row in rows} == {"errors", "truncated", "pagination"}
    assert all(row["question_ids"] == ["Q-01"] for row in rows)
    view["operations"] = []
    view["recent"] = view["recent"][:2]
    assert "可能来自不同调用者" in suggestions(view, registry)[0]["suggestion"]

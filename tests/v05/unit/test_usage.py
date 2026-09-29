"""Metadata retention and bounded evidence hints, with no request/response text."""
from datetime import datetime, timezone

from ccwa.store.artifacts import ArtifactStore
from ccwa.store.usage import UsageStore
from ccwa.query.usage import suggestions
from ccwa.query.registry import build_registry
from ccwa.app.runtime import runtime_schema


def test_truncated_tool_detail_then_step_part_is_a_cross_operation_hint():
    from ccwa import entry
    from ccwa.query.usage import CONTENT
    registry = entry._registry()
    rows = [{"ordinal": n, "at": n*1_000_000, "operation_id": operation,
        "status": 200, "parameter_names": [], "truncated": n == 0}
        for n, operation in enumerate(("tools.get", "steps.part"))]
    hints = suggestions({"operations": [], "recent": rows}, registry)
    assert any(row["signal"] == "truncated_then_content" for row in hints)
    assert all("不能证明" in row["suggestion"] for row in hints)
    assert CONTENT <= {spec.operation_id for spec in registry.specs()}


def test_unrelated_truncated_operation_does_not_claim_content_continuation():
    from ccwa import entry
    rows = [{"ordinal": n, "at": n*1_000_000, "operation_id": operation,
        "status": 200, "parameter_names": [], "truncated": n == 0}
        for n, operation in enumerate(("stats.get", "snapshots.part"))]
    hints = suggestions({"operations": [], "recent": rows}, entry._registry())
    assert not any(row["signal"] == "truncated_then_content" for row in hints)


def test_all_retained_usage_is_analyzed_even_when_recent_display_limit_is_one(tmp_path):
    import asyncio
    from ccwa.query.usage import read_usage
    from ccwa.query.read_contracts import register_reads
    stamp = [1_800_000_000_000_000]
    artifacts = ArtifactStore(tmp_path, clock_us=lambda: stamp[0]).start()
    usage = UsageStore(artifacts).start()
    registry = build_registry(lambda: {}, runtime_schema=runtime_schema())
    register_reads(registry, lambda *args: None)
    def record(operation, *, parameters=(), truncated=False, status=200):
        stamp[0] += 1_000_000
        usage.record(operation_id=operation, parameter_names=parameters, status=status,
            response_bytes=100, elapsed_ms=2, truncated=truncated, request_id="synthetic")
    try:
        record("steps.get", parameters=["<unknown>"], status=400)
        record("steps.get", truncated=True)
        record("steps.part", parameters=["length_chars"])
        for _ in range(150):
            record("runtime.get")
        usage.queue.join()
        view = asyncio.run(read_usage(usage, registry, {"limit": 1}))
        assert len(view["recent"]) == 1
        signals = {row["signal"] for row in view["suggestions"]}
        assert {"unsupported_parameter", "truncated_then_content"} <= signals
    finally:
        usage.close()
        artifacts.close()


def test_shared_question_switching_is_a_metadata_hint_not_a_task_identity_claim():
    from ccwa.query.registry import Registry, OperationSpec
    from ccwa.core.schema import object_schema
    registry = Registry()
    for name in ("sample.first", "sample.second"):
        registry.register(OperationSpec(name, "GET", "/api/"+name, "synthetic", ("APP-04",), ("Q-06",),
            object_schema({}), object_schema({})), lambda _: {})
    rows = [{"ordinal": n, "at": n*1_000_000, "operation_id": "sample.first" if n%2 else "sample.second",
        "parameter_names": [], "status": 200, "truncated": False} for n in range(5)]
    hints = suggestions({"operations": [], "recent": rows}, registry)
    assert any(row["signal"] == "multiple_operations" for row in hints)
    assert all("不能证明" in row["suggestion"] for row in hints)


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
        stamp[0] += 3*86400*1_000_000
        # Even without a new shared API request, expired metadata is outside the view.
        assert usage.view()["recent"] == []
        assert list(usage.iter_events()) == []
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

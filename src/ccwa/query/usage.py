# feature_ids: APP-06, APP-04, NFR-08
"""At most three evidence-backed interface friction hints, no transcript input."""
import asyncio

from ccwa.core.schema import object_schema
from ccwa.core.errors import AppError
from ccwa.query.registry import OperationSpec


def suggestions(view, registry):
    candidates = []
    for row in view["operations"]:
        if row["operation_id"] in {"runtime.get", "jobs.get", "guide.read"}:
            continue
        try:
            questions = list(registry.get(row["operation_id"]).question_ids)
        except AppError:
            questions = ["Q-01"]
        if row["errors"]:
            candidates.append({"operation_id": row["operation_id"], "question_ids": questions or ["Q-01"],
                "signal": "errors", "count": row["errors"], "suggestion": "核对同一操作的失败状态及接口说明，优先补充可执行的错误处理示例。"})
        if row["truncated_responses"]:
            candidates.append({"operation_id": row["operation_id"], "question_ids": questions or ["Q-01"],
                "signal": "truncated", "count": row["truncated_responses"], "suggestion": "检查续页与完整正文入口是否容易找到，并验证客户端沿 next 链继续读取。"})
    recent = sorted(view["recent"], key=lambda item: item["ordinal"])
    signals = {}
    previous = None
    for row in recent:
        operation = row["operation_id"]
        if operation in {"runtime.get", "jobs.get", "guide.read"}:
            continue
        if "cursor" in row["parameter_names"]:
            signals[operation, "pagination"] = signals.get((operation, "pagination"), 0)+1
        if previous and previous["operation_id"] == operation and previous["status"] >= 400 and row["at"]-previous["at"] <= 60_000_000:
            signals[operation, "retry_near_error"] = signals.get((operation, "retry_near_error"), 0)+1
        previous = row
    messages = {"pagination": "近期出现多次续页请求，检查概览是否已经足够回答问题，必要时补充聚合入口。",
        "retry_near_error": "错误后短时间内再次调用同一接口；可能来自不同调用者，建议核对错误说明与恢复步骤。"}
    for (operation, signal), count in signals.items():
        if count < (3 if signal == "pagination" else 1):
            continue
        try:
            questions = list(registry.get(operation).question_ids) or ["Q-01"]
        except AppError:
            questions = ["Q-01"]
        candidates.append({"operation_id": operation, "question_ids": questions, "signal": signal,
            "count": count, "suggestion": messages[signal]})
    return sorted(candidates, key=lambda item: (-item["count"], item["operation_id"], item["signal"]))[:3]


async def read_usage(store, registry, arguments):
    value = await asyncio.to_thread(store.view, limit=arguments.get("limit", 50))
    return value | {"suggestions": suggestions(value, registry)}


def register_usage(registry, handler):
    text, count = {"type": "string"}, {"type": "integer", "minimum": 0}
    texts = {"type": "array", "items": text}
    totals = object_schema({"operation_id": text, **{name: count for name in ("calls", "errors", "truncated_responses", "response_bytes", "mean_elapsed_ms")}})
    record = object_schema({"ordinal": count, "day": text, "at": count, "operation_id": text,
        "parameter_names": texts, "status": count, "response_bytes": count, "elapsed_ms": count,
        "truncated": {"type": "boolean"}, "request_id": text})
    suggestion = object_schema({"operation_id": text, "question_ids": texts,
        "signal": {"enum": ["errors", "truncated", "pagination", "retry_near_error"]}, "count": count, "suggestion": text})
    output = object_schema({"retention_days": count, "operations": {"type": "array", "items": totals},
        "recent": {"type": "array", "items": record}, "health": object_schema({"failed_count": count, "dropped_count": count}),
        "suggestions": {"type": "array", "maxItems": 3, "items": suggestion}})
    registry.register(OperationSpec("ui.usage.get", "GET", "/api/ui/usage", "Read retained interface usage metadata without parameter values or response bodies.",
        ("APP-06",), (), object_schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}, []),
        output, audience="ui", capability="ui"), handler)

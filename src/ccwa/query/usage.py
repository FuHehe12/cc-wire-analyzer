# feature_ids: APP-06, APP-04, NFR-08
"""At most three evidence-backed interface friction hints, no transcript input."""
import asyncio

from ccwa.core.schema import object_schema
from ccwa.core.errors import AppError
from ccwa.query.registry import OperationSpec


SIGNALS = {
    "unsupported_parameter": "出现未登记参数被拒绝；未知参数名不留存。优先把支持字段与纠错示例放到错误说明里。",
    "unknown_operation": "调用了未登记的接口；不记录原始路径。检查默认帮助与接口发现是否够直接。",
    "truncated_then_content": "截断后短时间出现同类正文读取；仅凭元数据不能证明同一对象或已取到全文，建议检查内联预算和续读入口。",
    "multiple_operations": "同一问题编号下短时间切换多个接口；不能证明同一任务或调用者，也可能是正常分步查阅。建议复核是否可一次回答。",
    "content_reads": "反复调用正文读取入口；不能证明在逐条下载不同对象。检查概览、聚合和续读是否满足问题。",
    "pagination": "出现多次续页请求，检查概览是否已经足够回答问题，必要时补充聚合入口。",
    "retry_near_error": "错误后短时间内再次调用同一接口；可能来自不同调用者，建议核对错误说明与恢复步骤。",
    "errors": "核对同一操作的失败状态及接口说明，优先补充可执行的错误处理示例。",
    "truncated": "检查续页与完整正文入口是否容易找到，并验证客户端沿 next 链继续读取。",
}
POLLING = {"runtime.get", "jobs.get", "guide.read"}
CONTENT = {"steps.part", "steps.raw", "tools.result", "snapshots.part"}
# These registered response shapes actually provide cross-operation content
# links. This is a metadata hint, never an inferred object/caller identity.
CONTENT_CONTINUATIONS = {
    "tools.get": {"steps.part"}, "tools.result": {"steps.part"},
    "compare.get": {"steps.part", "snapshots.part"},
}


def suggestions(view, registry, events=None):
    questions = {}
    def question_ids(operation):
        if operation not in questions:
            try:
                questions[operation] = list(registry.get(operation).question_ids) or ["Q-01"]
            except AppError:
                questions[operation] = ["Q-01"]
        return questions[operation]
    signals = {}
    def count(operation, signal, amount=1):
        signals[operation, signal] = signals.get((operation, signal), 0)+amount
    for row in view["operations"]:
        if row["operation_id"] in POLLING:
            continue
        for field, signal in (("errors", "errors"), ("truncated_responses", "truncated")):
            if row[field]:
                count(row["operation_id"], signal, row[field])
    previous = None
    for row in events if events is not None else sorted(view["recent"], key=lambda item: item["ordinal"]):
        operation = row["operation_id"]
        if row["status"] >= 400 and "<unknown>" in row["parameter_names"]:
            count(operation, "unsupported_parameter")
        if operation == "unknown" and row["status"] == 404:
            count(operation, "unknown_operation")
        if operation in POLLING:
            continue
        if "cursor" in row["parameter_names"]:
            count(operation, "pagination")
        if operation in CONTENT:
            count(operation, "content_reads")
        if previous and 0 <= row["at"]-previous["at"] <= 60_000_000:
            before = previous["operation_id"]
            if before == operation and previous["status"] >= 400:
                count(operation, "retry_near_error")
            if previous.get("truncated") and operation in CONTENT and (
                    before.split(".")[0] == operation.split(".")[0]
                    or operation in CONTENT_CONTINUATIONS.get(before, ())):
                count(operation, "truncated_then_content")
            common = set(question_ids(before)) & set(question_ids(operation)) - {"Q-01"}
            if before != operation and common and previous["status"] < 400 and row["status"] < 400:
                count(operation, "multiple_operations")
        previous = row
    thresholds = {"pagination": 3, "content_reads": 3, "multiple_operations": 2}
    candidates = [{"operation_id": op, "question_ids": question_ids(op), "signal": signal,
        "count": number, "suggestion": SIGNALS[signal]}
        for (op, signal), number in signals.items() if number >= thresholds.get(signal, 1)]
    specific = {"unsupported_parameter", "unknown_operation", "truncated_then_content", "multiple_operations"}
    return sorted(candidates, key=lambda item: (item["signal"] not in specific, -item["count"], item["operation_id"], item["signal"]))[:3]


async def read_usage(store, registry, arguments):
    def analyze():
        value = store.view(limit=arguments.get("limit", 50))
        return value | {"suggestions": suggestions(value, registry, store.iter_events())}
    return await asyncio.to_thread(analyze)


def register_usage(registry, handler):
    text, count = {"type": "string"}, {"type": "integer", "minimum": 0}
    texts = {"type": "array", "items": text}
    totals = object_schema({"operation_id": text, **{name: count for name in ("calls", "errors", "truncated_responses", "response_bytes", "mean_elapsed_ms")}})
    record = object_schema({"ordinal": count, "day": text, "at": count, "operation_id": text,
        "parameter_names": texts, "status": count, "response_bytes": count, "elapsed_ms": count,
        "truncated": {"type": "boolean"}, "request_id": text})
    suggestion = object_schema({"operation_id": text, "question_ids": texts,
        "signal": {"enum": list(SIGNALS)}, "count": count, "suggestion": text})
    output = object_schema({"retention_days": count, "operations": {"type": "array", "items": totals},
        "recent": {"type": "array", "items": record}, "health": object_schema({"failed_count": count, "dropped_count": count}),
        "suggestions": {"type": "array", "maxItems": 3, "items": suggestion}})
    registry.register(OperationSpec("ui.usage.get", "GET", "/api/ui/usage", "Read retained interface usage metadata without parameter values or response bodies.",
        ("APP-06",), (), object_schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}}, []),
        output, audience="ui", capability="ui"), handler)

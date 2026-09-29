# feature_ids: APP-04
"""Three bounded help levels, independent of runtime or user configuration."""
from ccwa.core.schema import dumps


USAGE = ("Usage: ccwa serve starts service; no arguments opens desktop. "
         "GET /api/ai-guide?topic=<operation_id> gives parameters, schemas and errors. "
         "CLI: help <operation_id> --json; query <operation_id> --param KEY=VALUE. "
         "UTF-8 percent-encode HTTP values; Windows code pages may corrupt them. "
         "Reads default to recent data; set source/since/until for history and max_bytes for your budget (Q-05 steps.get: 16384). "
         "Follow next.page/next.parts unchanged. coverage counts steps, not sessions/parts; null means missing evidence. "
         "For jobs save next.page; poll jobs.get only in queued/running/cancelling. On succeeded follow saved next.page; result_ref may be internal. failed/cancelled/interrupted are terminal. "
         "Q-06: chronological tool_call_ids in sessions.get/sessions.turns; tools.get defaults distinct, occurrences=all includes history. Q-10: sessions.timeline fields=relations reads subagent evidence. "
         "Writes need UUID Idempotency-Key; UI operations require desktop capability and are omitted.")


def document(operations, usage):
    return {"schema_version": 1, "operations": operations, "errors": [], "actions": [], "usage": usage}


def static_guide():
    return document([
        {"operation_id": "guide.read", "method": "GET", "path": "/api/ai-guide"},
        {"operation_id": "runtime.get", "method": "GET", "path": "/api/runtime"},
    ], "Static fallback: the operation index could not be generated. Start with these fixed entry points. " + USAGE)


def index(primary, minimal):
    """Budget includes room for the common HTTP envelope; failures are visible."""
    for detailed, candidate in ((True, primary), (False, minimal)):
        try:
            rows = []
            for spec in candidate():
                if spec.audience != "shared":
                    continue
                row = {"operation_id": spec.operation_id, "method": spec.method, "path": spec.path}
                if detailed:
                    row.update(question_ids=list(spec.question_ids), summary=spec.summary)
                rows.append(row)
            data = document(rows, USAGE if detailed else "Route-only fallback: full metadata is unavailable. " + USAGE)
            if rows and len(dumps(data).encode("utf-8")) <= 7500:
                return data
        except Exception:
            # The next level states degradation; no exception text or secrets
            # escape into a help response. This never handles requested topics.
            continue
    return static_guide()


def markdown(data):
    lines = ["# CC Wire Analyzer", "", data["usage"], ""]
    for row in data["operations"]:
        questions = ",".join(row.get("question_ids", ()))
        lines.append(f"- {row['operation_id']}: {row['method']} {row['path']}" +
                     (f" [{questions}]" if questions else "") +
                     (f" — {row['summary']}" if row.get("summary") else ""))
    return "\n".join(lines) + "\n"


def index_data(data):
    """Only the small operation directory has a dedicated bounded rendering."""
    if isinstance(data, dict) and {"data", "coverage", "next", "snapshot_id", "as_of", "truncated"} <= data.keys():
        data = data["data"]
    if (isinstance(data, dict) and set(data) == {"schema_version", "operations", "errors", "actions", "usage"}
            and not data["errors"] and not data["actions"]):
        return data
    return None

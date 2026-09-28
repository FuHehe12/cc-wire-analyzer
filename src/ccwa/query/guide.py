# feature_ids: APP-04
"""Three bounded help levels, independent of runtime or user configuration."""
from ccwa.core.schema import dumps


USAGE = ("Usage: ccwa serve starts the local service; no arguments opens the desktop. "
         "Read the index first; GET /api/ai-guide?topic=<operation_id> for exact parameters, result schema and errors. "
         "CLI: help <operation_id> --json; query <operation_id> --param KEY=VALUE. "
         "HTTP query values must be UTF-8 percent-encoded; Windows shell code pages can corrupt non-ASCII input. "
         "Reads default to recent data; use explicit source/since/until for history. "
         "Follow next.page and next.parts unchanged; coverage counts steps, not sessions or text parts. null values report missing evidence. "
         "Long queries return a job: save next.page and poll jobs.get only while queued/running/cancelling; on succeeded follow saved next.page when present (result_ref may be an internal reference). failed/cancelled/interrupted are terminal: report error, do not keep polling. Q-06: discover chronological tool_call_ids in sessions.get or sessions.turns. tools.get defaults to distinct results; occurrences=all pages repeated history. Q-10: sessions.timeline fields=relations reads subagent evidence without graph nodes. "
         "Writes require a UUID Idempotency-Key. UI operations require the desktop capability and are omitted from this index.")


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
        lines.append(f"- {row['operation_id']}: {row['method']} {row['path']}" +
                     (f" — {row['summary']}" if row.get("summary") else ""))
    return "\n".join(lines) + "\n"

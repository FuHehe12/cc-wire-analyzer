# feature_ids: APP-04
"""Three bounded help levels, independent of runtime or user configuration."""
from ccwa.core.schema import dumps


USAGE = ("Usage: ccwa serve starts service; no arguments opens desktop. "
         "Help: /api/ai-guide?topic=<operation_id>; CLI help <operation_id> --json; query <operation_id> --param KEY=VALUE. "
         "Get thread_id via threads.list/resolve. threads.tree shows descendants. "
         "For a CCWA session_id use session=session_... or exclude_session=session_... (Q-16). "
         "Use client_session_id only for native IDs. "
         "HTTP values use UTF-8. Reads default recent; history uses source/since/until. Set max_bytes (Q-05: 16384). "
         "Follow frozen next.page/next.parts as given. Coverage counts steps. Null is unknown. "
         "Jobs: save next.page, poll jobs.get; on succeeded follow saved link. failed/cancelled/interrupted are terminal. "
         "Q-03: sessions.list fields=counts. "
         "Q-06 use tool_call_ids from sessions.turns. occurrences=all repeats history. "
         "Q-10: threads.tree or sessions.timeline fields=relations. Writes require UUID Idempotency-Key; UI operations omitted.")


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
                    # The directory is a first-call index. Topic help retains
                    # full descriptions and executable contracts for every route.
                    summary = spec.summary if len(spec.summary) <= 56 else spec.summary[:53].rsplit(" ", 1)[0]+"…"
                    row.update(question_ids=list(spec.question_ids), summary=summary)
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

# feature_ids: NFR-11, APP-04, SEQ-05, TOOL-07
"""One predicate for lists, graphs, statistics and search."""
from datetime import datetime, timezone


def timestamp(microseconds):
    # Directory, session and aggregate keys compare the UTC text directly.
    # A bare Z sorts after .000001Z even though the whole second is earlier.
    return datetime.fromtimestamp(microseconds / 1_000_000, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def matches(row, scope, local_source, *, without=None):
    def selected(field):
        return field != without
    source = scope.source
    if selected("source") and source != "all" and row["source_id"] != (local_source if source == "local" else source):
        return False
    instant = datetime.fromtimestamp(row["started_utc_us"] / 1_000_000, timezone.utc)
    if selected("since") and scope.since and instant < scope.since:
        return False
    if selected("until") and scope.until and instant >= scope.until:
        return False
    for field in ("session", "client_session_id", "launch_id", "line_id", "tool", "star"):
        value = getattr(scope, field)
        if value is None or not selected(field):
            continue
        if field == "tool":
            if value not in row.get("tool_names", ()):
                return False
        elif field == "star":
            if row.get("annotation", {}).get("star", False) != value:
                return False
        elif row.get("session_id" if field == "session" else field) != value:
            return False
    if scope.exclude_session and selected("exclude_session") and row.get("session_id") == scope.exclude_session:
        return False
    if scope.thread_id and selected("thread_id"):
        if row.get("thread_id") != scope.thread_id and not (
                scope.include_descendants and scope.thread_id in row.get("_thread_ancestor_ids", ())):
            return False
    for field in ("client", "protocol", "provider", "model", "kind", "status"):
        values = getattr(scope, field)
        if selected(field) and values and row.get(field) not in values:
            return False
    return True


def coverage(rows, *, scanned=None):
    counts = {"selected": len(rows), "scanned": len(rows) if scanned is None else scanned,
              "parsed": 0, "partial": 0, "unavailable": 0, "pending": 0,
              "complete": True, "reasons": []}
    for row in rows:
        state = row.get("parse_state", "pending")
        if state == "complete" and row.get("capture_state") == "partial":
            counts["partial"] += 1
        elif state == "complete":
            counts["parsed"] += 1
        elif state in ("pending", "not_computed"):
            counts["pending"] += 1
        elif state in ("unavailable", "failed"):
            counts["unavailable"] += 1
        else:
            counts["partial"] += 1
    if counts["pending"]:
        counts["complete"] = False
        counts["reasons"].append("derived_pending")
    if counts["unavailable"]:
        counts["complete"] = False
        counts["reasons"].append("derived_unavailable")
    if counts["partial"]:
        counts["complete"] = False
        counts["reasons"].append("partial_evidence")
    return counts

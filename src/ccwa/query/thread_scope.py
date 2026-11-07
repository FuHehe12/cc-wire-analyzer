# feature_ids: APP-04, SEQ-01, NFR-11
"""Narrow a frozen directory without replacing its observations or widening it."""
from datetime import datetime, timezone

from ccwa.core.errors import AppError
from ccwa.core.scope import parse_scope_page


def narrow_context(reads, context, arguments):
    changes = {key: arguments[key] for key in ("thread_id", "include_descendants") if key in arguments}
    if not changes:
        return context
    old = context["scope"]
    values = {key: old[key] for key in ("thread_id", "include_descendants") if old.get(key) is not None}
    values.update(changes)
    normalized, _ = parse_scope_page(values, now=datetime.now(timezone.utc), default_range="object")
    wanted = {"thread_id": normalized.thread_id, "include_descendants": normalized.include_descendants}
    if old.get("thread_id") and (wanted["thread_id"] != old["thread_id"] and not (
            old.get("include_descendants") and reads.derived.thread_is_descendant(context, wanted["thread_id"], old["thread_id"])) or
            wanted["include_descendants"] and not old.get("include_descendants", False)):
        raise AppError("cursor_mismatch", details={"field": "thread_id", "reason": "snapshot_scope_widened"})
    if all(old.get(key, False if key == "include_descendants" else None) == value for key, value in wanted.items()):
        return context
    return reads.derived.narrow_snapshot(context["snapshot_id"], old | wanted)


def predicate_membership(predicate, timeline):
    """Private relationship values belong to filtering, never the public step DTO."""
    thread = (timeline or {}).get("thread") or {}
    predicate["_thread_ancestor_ids"] = thread.get("ancestor_thread_ids", ())
    return predicate

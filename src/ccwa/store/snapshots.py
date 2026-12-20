# feature_ids: APP-04, REC-04, REC-06, SEQ-01, TOOL-03
"""Bounded persistent query leases, with no long-lived SQLite read transaction."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.store.db import opened, transaction, canonical
from ccwa.store.cache_policy import touch, timeline_ready
from ccwa.store.capture_recovery import failure_reason
from ccwa.store.query_io import checkpoint_connection


_SNAPSHOT_WAIT_MS = 2000


@contextmanager
def _snapshot_transaction(store):
    # Opening the workspace starts several reads together. Each pins its own
    # snapshot in the catalog. Give only these connections time to queue.
    try:
        with checkpoint_connection(store.catalog.path) as connection:
            connection.execute(f"PRAGMA busy_timeout={_SNAPSHOT_WAIT_MS}")
            with transaction(connection):
                yield connection
    except sqlite3.OperationalError as error:
        if failure_reason(error) == "database_busy":
            raise AppError("busy") from error
        raise


def _prune(connection, stamp):
    rows = connection.execute("""DELETE FROM query_snapshots WHERE expires_at<=? OR invalidated=1
        RETURNING expires_at,invalidated""", (stamp,))
    return sum(not invalid and expiry <= stamp for expiry, invalid in rows)


def freeze(store, scope, operation, ordering, resolved_days, *, session_id=None, exclude_session=None,
           lifetime_seconds=600, max_snapshots=128, max_metadata_bytes=256*1024*1024):
    references = sorted(set(resolved_days), key=lambda ref: (str(ref.source_id), ref.day))
    if store.before_freeze:
        store.before_freeze(scope, operation, ordering, references)
    with _snapshot_transaction(store) as connection:
        stamp = store.clock_us()
        for ref in references:
            state = connection.execute("SELECT state FROM cache_days WHERE source_id=? AND day=?",
                (str(ref.source_id), ref.day.isoformat())).fetchone()
            if state and state[0] == "evicting":
                raise AppError("day_busy", details={"reason": "cache_eviction"})
        revision = connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
        membership_revision = connection.execute("SELECT COALESCE(MAX(catalog_revision),0) FROM timeline_publications WHERE state='ready'").fetchone()[0]
        # Old immutable publications lack this optional lookup. Fall back to
        # projecting facts until all relevant current publications carry it.
        lookup = bool(scope.get("client_session_id")) and all(connection.execute(
            "SELECT 1 FROM client_session_publications WHERE revision=?", (row[0],)).fetchone()
            for row in connection.execute("SELECT DISTINCT catalog_revision FROM generation_roots"))
        if session_id or exclude_session:
            if not timeline_ready(connection, {str(ref.source_id) for ref in references}):
                raise AppError("capability_unavailable", details={"state": "building", "required_capabilities": ["timeline"]})
            for ref in references:
                row = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? AND day=?",
                                         (str(ref.source_id), ref.day.isoformat())).fetchone()
                store.require_capability(ref, "timeline", json.loads(row[0]) if row else None)
            if session_id:
                rows = connection.execute("""SELECT DISTINCT source_id,day FROM session_members WHERE session_id=?
                  AND valid_from_catalog_revision<=? AND (valid_to_catalog_revision IS NULL OR valid_to_catalog_revision>?)""",
                  (session_id, membership_revision, membership_revision)).fetchall()
                member_days = {(row[0], row[1]) for row in rows}
                references = [ref for ref in references if (str(ref.source_id), ref.day.isoformat()) in member_days]
        generations, watermarks, capabilities = [], [], None
        for ref in references:
            source, day = str(ref.source_id), ref.day.isoformat()
            row = connection.execute("SELECT state FROM days WHERE source_id=? AND day=?", (source, day)).fetchone()
            if row is None or row[0] != "ready":
                raise AppError("day_busy")
            with opened(store.catalog.path_for(ref), readonly=True) as raw:
                watermark = raw.execute("SELECT COALESCE(MAX(commit_seq),0) FROM commits").fetchone()[0]
            watermarks.append({"source_id": source, "day": day, "commit_seq": watermark})
            root = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? AND day=?", (source, day)).fetchone()
            if root:
                generation = store.validate_ref(ref, json.loads(root[0]))
                generations.append({"source_id": source, "day": day, "generation_ref": generation})
                enabled = set(store.generation_info(ref, generation)["capabilities"])
                capabilities = enabled if capabilities is None else capabilities & enabled
            else:
                capabilities = set()
        if capabilities and not timeline_ready(connection, {str(ref.source_id) for ref in references}):
            capabilities.discard("timeline")
        maximum = connection.execute("SELECT COALESCE(MAX(ingest_seq),0) FROM ingest_receipts WHERE state='ready' AND ready_catalog_revision<=?", (revision,)).fetchone()[0]
        context = {"snapshot_id": "qs_"+uuid4().hex, "scope": scope, "operation": operation, "ordering": ordering,
                   "commit_seq": watermarks, "catalog_revision": revision, "membership_catalog_revision": membership_revision,
                   "annotation_revision": store.artifacts.annotation_revision, "max_ready_ingest_seq": maximum,
                   "resolved_days": [ref.to_dict() for ref in references], "cache_generation": generations,
                   "capabilities": sorted(capabilities or ()), "member_predicate": {"session_id": session_id, "exclude_session": exclude_session},
                   "as_of": datetime.fromtimestamp(stamp/1_000_000, timezone.utc).isoformat().replace("+00:00", "Z"),
                   "expires_at": stamp+int(lifetime_seconds*1_000_000)}
        if lookup and "timeline" in context["capabilities"]:
            context["member_predicate"]["client_session_id"] = scope["client_session_id"]
        from ccwa.store.thread_index import lookup_ready
        context["thread_lookup_ready"] = "timeline" in context["capabilities"] and lookup_ready(connection)
        if context["thread_lookup_ready"] and scope.get("thread_id"):
            context["member_predicate"].update(thread_id=scope["thread_id"], include_descendants=scope.get("include_descendants", False))
        encoded = canonical(context)
        size = len(encoded.encode("utf-8"))
        if size > max_metadata_bytes or max_snapshots < 1:
            raise AppError("input_too_large", details={"reason": "snapshot_budget"})
        expired = _prune(connection, stamp)
        rows = connection.execute("SELECT snapshot_id,length(CAST(context_json AS BLOB)) FROM query_snapshots ORDER BY last_used_at,created_at,snapshot_id").fetchall()
        total = sum(row[1] for row in rows)
        while rows and (len(rows) >= max_snapshots or total+size > max_metadata_bytes):
            row = rows.pop(0)
            total -= row[1]
            connection.execute("DELETE FROM query_snapshots WHERE snapshot_id=?", (row[0],))
        connection.execute("INSERT INTO query_snapshots VALUES(?,?,?,?,?,0)", (context["snapshot_id"], encoded, stamp, context["expires_at"], stamp))
        # Browsing the date directory must not heat every listed day.
        if operation not in {"sources.list", "sources.dates"}:
            touch(connection, context["resolved_days"], stamp)
    store._count_expired(removed=expired)
    return context


def dependent_days(context):
    """Only a published timeline reads across capture days.

    A retained day's protocol and search still use its own validated revision
    while its old timeline is unavailable after a deletion.
    """
    for item in context["resolved_days"]:
        yield item["source_id"], item["day"], "day_removed"
    if "timeline" in context["capabilities"]:
        for item in context["cache_generation"]:
            for dependency in item["generation_ref"]["raw_watermarks"]:
                yield dependency["source_id"], dependency["day"], "dependency_day_removed"


def uses_days(context, keys):
    return any((source, day) in keys for source, day, _ in dependent_days(context))


def get_snapshot(store, snapshot_id):
    with _snapshot_transaction(store) as connection:
        stamp = store.clock_us()
        row = connection.execute("SELECT * FROM query_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if row is None or row["invalidated"]:
            raise AppError("cursor_expired")
        if row["expires_at"] <= stamp:
            store._count_expired(reads=1)
            raise AppError("cursor_expired")
        context = json.loads(row["context_json"])
        checked = set()
        for source, name, reason in dependent_days(context):
            key = source, name
            if key in checked:
                continue
            day = connection.execute("SELECT state FROM days WHERE source_id=? AND day=?", key).fetchone()
            if day is None or day[0] != "ready":
                raise AppError("cursor_expired", details={"reason": reason})
            checked.add(key)
        for item in context["cache_generation"]:
            try:
                store.validate_ref(DayRef(item["source_id"], item["day"]), item["generation_ref"], fresh=True)
            except AppError:
                raise AppError("cursor_expired", details={"reason": "generation_removed"}) from None
        connection.execute("UPDATE query_snapshots SET last_used_at=? WHERE snapshot_id=?", (stamp, snapshot_id))
        if context["operation"] not in {"sources.list", "sources.dates"}:
            touch(connection, context["resolved_days"], stamp)
    return context


def narrow_snapshot(store, snapshot_id, scope):
    """Lease the same frozen facts with a stricter thread predicate.

    No current generation or annotation revision is consulted. The parent lease
    and raw membership restrictions remain intact, including its expiry.
    """
    context = get_snapshot(store, snapshot_id)
    old = context["scope"]
    allowed = {"thread_id", "include_descendants"}
    if any(old.get(key) != scope.get(key) for key in (old.keys() | scope.keys()) - allowed):
        raise AppError("cursor_mismatch", details={"reason": "snapshot_scope_changed"})
    if not scope.get("thread_id") or (old.get("thread_id") and (
            scope["thread_id"] != old["thread_id"] and not (old.get("include_descendants") and
                store.thread_is_descendant(context, scope["thread_id"], old["thread_id"])) or
            scope.get("include_descendants") and not old.get("include_descendants"))):
        raise AppError("cursor_mismatch", details={"reason": "snapshot_scope_widened"})
    import hashlib
    # All analyses reached from the same frozen thread link share one lease.
    # Repeated navigation must not consume the 128-snapshot budget again.
    narrowed_id = "qs_" + hashlib.sha256(canonical({"parent": snapshot_id, "scope": scope}).encode("utf-8")).hexdigest()[:32]
    narrowed = context | {"snapshot_id": narrowed_id, "scope": scope}
    if context.get("thread_lookup_ready"):
        narrowed["member_predicate"] = context["member_predicate"] | {
            "thread_id": scope["thread_id"], "include_descendants": scope.get("include_descendants", False)}
    encoded = canonical(narrowed)
    with _snapshot_transaction(store) as connection:
        # Removal, eviction or expiry can race the earlier read of the parent.
        # Validate it under the same write lock that creates the narrower lease.
        stamp = store.clock_us()
        if not connection.execute("""SELECT 1 FROM query_snapshots
                WHERE snapshot_id=? AND expires_at>? AND invalidated=0""", (snapshot_id, stamp)).fetchone():
            raise AppError("cursor_expired")
        expired = _prune(connection, stamp)
        existing = connection.execute("SELECT context_json FROM query_snapshots WHERE snapshot_id=?", (narrowed_id,)).fetchone()
        if existing:
            if existing[0] != encoded:
                raise AppError("integrity_failed", details={"reason": "snapshot_identity_conflict"})
            connection.execute("UPDATE query_snapshots SET last_used_at=? WHERE snapshot_id=?", (stamp, narrowed_id))
        else:
            count, size = connection.execute("SELECT COUNT(*),COALESCE(SUM(length(CAST(context_json AS BLOB))),0) FROM query_snapshots").fetchone()
            if count >= 128 or size + len(encoded.encode("utf-8")) > 256 * 1024 * 1024:
                raise AppError("busy", details={"reason": "snapshot_budget"})
            connection.execute("INSERT INTO query_snapshots VALUES(?,?,?,?,?,0)",
                (narrowed["snapshot_id"], encoded, stamp, context["expires_at"], stamp))
    store._count_expired(removed=expired)
    return narrowed


def retire_generation(store, day, generation_id, *, force=False, raw=None):
    # The generation lock prevents reactivation. Only explicit invalidation
    # writes to the catalog, so ordinary cleanup needs no catalog write lock.
    with opened(store.catalog.path, readonly=not force) as connection, (transaction(connection) if force else nullcontext()):
        row = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? AND day=?", (str(day.source_id), day.day.isoformat())).fetchone()
        if row and json.loads(row[0])["generation_id"] == generation_id:
            raise AppError("busy", details={"reason": "active_generation"})
        affected = []
        for row in connection.execute("SELECT * FROM query_snapshots WHERE invalidated=0 AND expires_at>?", (store.clock_us(),)):
            context = json.loads(row["context_json"])
            if any(item["source_id"] == str(day.source_id) and item["day"] == day.day.isoformat()
                   and item["generation_ref"]["generation_id"] == generation_id for item in context["cache_generation"]):
                affected.append(row["snapshot_id"])
        if affected and not force:
            raise AppError("day_busy", details={"reason": "snapshot_lease"})
        for snapshot_id in affected:
            connection.execute("UPDATE query_snapshots SET invalidated=1 WHERE snapshot_id=?", (snapshot_id,))
        if raw is None:
            return erase_generation(store, day, generation_id)
        from ccwa.store.read_session import FactReadSession
        with FactReadSession(raw) as facts:
            facts.pin_day(day)
            erase_generation(store, day, generation_id)


def erase_generation(store, day, generation_id):
    """Physical deletion only. Caller must exclude active and leased generations."""
    with opened(store._path(day)) as derived, transaction(derived):
        if derived.execute("SELECT 1 FROM sqlite_master WHERE name='search_documents'").fetchone():
            for document in derived.execute("SELECT document_id,text FROM search_documents WHERE generation_id=?", (generation_id,)):
                derived.execute("INSERT INTO search_fts(search_fts,rowid,text) VALUES('delete',?,?)", tuple(document))
            derived.execute("DELETE FROM search_occurrences WHERE generation_id=?", (generation_id,))
            if derived.execute("SELECT 1 FROM sqlite_master WHERE name='search_steps'").fetchone():
                derived.execute("DELETE FROM search_steps WHERE generation_id=?", (generation_id,))
            derived.execute("DELETE FROM search_documents WHERE generation_id=?", (generation_id,))
        derived.execute("DELETE FROM content_chunks WHERE generation_id=?", (generation_id,))
        derived.execute("DELETE FROM contents WHERE generation_id=?", (generation_id,))
        derived.execute("DELETE FROM entities WHERE generation_id=?", (generation_id,))
        derived.execute("DELETE FROM revisions WHERE generation_id=?", (generation_id,))
        derived.execute("DELETE FROM generations WHERE generation_id=?", (generation_id,))

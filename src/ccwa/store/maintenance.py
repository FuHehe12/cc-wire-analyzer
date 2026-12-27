# feature_ids: REC-07, REC-08, NFR-04
"""Prepared filesystem intents. Recovery consults durable state and verifies both paths."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import time
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, parse_uuid
from ccwa.store.bundle import _read_json, file_hash, safe_child
from ccwa.store.db import opened, transaction, canonical, now_us, backup
from ccwa.store.day_versions import versions
from ccwa.store.deletion_impact import deletion_impact
from ccwa.store.snapshots import uses_days


def move_directory(source, target):
    # A Windows reader can briefly deny delete-sharing after its read finishes.
    # Retry only the same atomic rename, for less than one second in total.
    for delay in (.025, .05, .1, .2, .2, .2, .2, None):
        try:
            os.rename(source, target)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            if delay is None:
                raise AppError("file_in_use", retryable=True) from None
            time.sleep(delay)


class Maintenance:
    def __init__(self, bundles):
        self.bundles = bundles
        self.store = bundles.store
        self.catalog = bundles.catalog
        self.root = bundles.root

    def _fault(self, point, value):
        if self.bundles.fault_hook:
            self.bundles.fault_hook(point, value)

    def confirm(self, preview_token, *, reservation=None, job_id=None):
        token = str(parse_uuid(preview_token, "preview_token"))
        staging = self.root/"imports"/".staging"/token
        report = _read_json(staging/"preview.json", 4*1024*1024)
        if self.bundles.clock_us() >= report["expires_at"]:
            raise AppError("revision_conflict", details={"reason": "preview_expired"})
        manifest = self.bundles._validate(staging)
        if manifest != report["manifest"]:
            raise AppError("integrity_failed", details={"reason": "preview_changed"})
        conflicts = self.bundles._conflicts(manifest, staging=staging)
        if conflicts:
            raise AppError(conflicts[0]["code"], details={"conflicts": conflicts})
        managed_job = job_id is None
        reservation, job_id = self._job(reservation, job_id, "ui.storage.import", {"preview_token": token})
        intent_id = str(uuid4())
        with opened(self.catalog.path) as connection, transaction(connection):
            revision = connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
            if revision != report["catalog_revision"]:
                raise AppError("revision_conflict")
            existing = connection.execute("SELECT intent_id FROM maintenance_intents WHERE job_id=?", (job_id,)).fetchone()
            if existing:
                intent_id = existing[0]
            else:
                connection.execute("INSERT INTO maintenance_intents VALUES(?,?,?,?,?,'prepared',?,?,?,NULL)",
                                   (intent_id, job_id, reservation.principal, reservation.operation, reservation.key,
                                    revision, canonical({"bundle": manifest, "preview_token": token, "managed_job": managed_job,
                                                         "annotations": self.bundles.read_annotations(staging),
                                                         "thread_annotations": self.bundles.read_thread_annotations(staging)}), now_us()))
                for index, day in enumerate(manifest["days"]):
                    source, date = day["source_id"], day["day"]
                    original = f"imports/{source}/{date}"
                    staged = f"imports/.staging/{token}/sources/{source}/{date}"
                    if safe_child(self.root, original).exists():
                        raise AppError("source_day_conflict")
                    connection.execute("INSERT INTO maintenance_items VALUES(?,?,?,?,?,?,?,'prepared')",
                                       (intent_id, index, source, date, original, staged, day["raw_sha256"]))
        self._fault("prepared", intent_id)
        result = self.apply(intent_id)
        return result

    def _job(self, reservation, job_id, operation, input):
        if self.bundles.artifacts is None:
            from ccwa.store.artifacts import ArtifactStore
            self.bundles.artifacts = ArtifactStore(self.root).start(recover=False)
        artifacts = self.bundles.artifacts
        if reservation is None and job_id is not None:
            reservation = artifacts.job_reservation(job_id)
        if reservation is None:
            reservation = artifacts.idem_begin("service", operation, str(uuid4()), input)
        elif reservation.operation != operation:
            raise AppError("bad_parameter", details={"reason": "reservation_operation_mismatch"})
        if job_id is None:
            job = artifacts.create_job(reservation, object_ref={"type": "source", "id": self.catalog.source_id}, unit="items")
            job_id = job["job_id"]
            artifacts.update_job(job_id, state="running", phase="prepared", cancellable=False)
        return reservation, job_id

    def delete(self, days, *, expected_catalog_revision, reservation=None, job_id=None, preview_token=None,
               automatic=False, expected_day_versions=None, expected_impact=None):
        refs = sorted(set(days), key=lambda ref: (str(ref.source_id), ref.day))
        if not refs:
            raise AppError("bad_parameter", details={"field": "days"})
        managed_job = job_id is None
        reservation, job_id = self._job(reservation, job_id, "ui.storage.delete", {"days": [ref.to_dict() for ref in refs], "revision": expected_catalog_revision})
        intent_id = str(uuid4())
        with self.store.maintenance_guard(refs) as pending_captures:
            items = []
            for index, ref in enumerate(refs):
                source = self.catalog.path_for(ref).parent
                items.append((intent_id, index, str(ref.source_id), ref.day.isoformat(), source.relative_to(self.root).as_posix(),
                              f".tombstones/{intent_id}/{index}", file_hash(source/"raw.sqlite")))
            with opened(self.catalog.path) as connection, transaction(connection):
                revision = connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
                if ((expected_day_versions is None and revision != expected_catalog_revision) or
                        (expected_day_versions is not None and versions(self.catalog, connection, refs) != expected_day_versions)):
                    raise AppError("revision_conflict")
                if automatic and connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='query_snapshots'").fetchone():
                    wanted = {(str(ref.source_id), ref.day.isoformat()) for ref in refs}
                    for row in connection.execute("SELECT context_json FROM query_snapshots WHERE invalidated=0 AND expires_at>?", (self.bundles.clock_us(),)):
                        if uses_days(json.loads(row[0]), wanted):
                            raise AppError("day_busy", details={"reason": "snapshot_lease"})
                if preview_token:
                    if expected_impact != deletion_impact(self.bundles, connection, refs)[1]:
                        raise AppError("revision_conflict", details={"reason": "delete_preview_changed"})
                    updated = connection.execute("UPDATE delete_previews SET used_intent_id=? WHERE preview_token=? AND used_intent_id IS NULL AND expires_at>?",
                                                 (intent_id, preview_token, self.bundles.clock_us()))
                    if updated.rowcount != 1:
                        raise AppError("revision_conflict", details={"reason": "delete_preview_expired_or_used"})
                connection.execute("INSERT INTO maintenance_intents VALUES(?,?,?,?,?,'prepared',?,?,?,NULL)",
                                   (intent_id, job_id, reservation.principal, reservation.operation, reservation.key,
                                    revision, canonical({"days": [ref.to_dict() for ref in refs], "managed_job": managed_job,
                                                         "pending_captures": pending_captures}), now_us()))
                for item in items:
                    connection.execute("INSERT INTO maintenance_items VALUES(?,?,?,?,?,?,?,'prepared')", item)
                    connection.execute("UPDATE days SET state='deleting' WHERE source_id=? AND day=?", (item[2], item[3]))
            self._fault("prepared", intent_id)
            result = self.apply(intent_id)
        return result

    def _rows(self, intent_id):
        with opened(self.catalog.path, readonly=True) as connection:
            intent = connection.execute("SELECT * FROM maintenance_intents WHERE intent_id=?", (intent_id,)).fetchone()
            items = connection.execute("SELECT * FROM maintenance_items WHERE intent_id=? ORDER BY item_no", (intent_id,)).fetchall()
        if intent is None:
            raise AppError("not_found")
        return dict(intent), [dict(item) for item in items]

    def _cancel_unmoved_delete(self, intent, items):
        # Before the first move the only published change was the 'deleting'
        # flag. Keep the consumed preview invalid and require a fresh review.
        if intent["operation"] != "ui.storage.delete" or intent["state"] != "prepared":
            return False
        for item in items:
            original = safe_child(self.root, item["original_path"])
            if (item["state"] != "prepared" or not (original / "raw.sqlite").is_file() or
                    safe_child(self.root, item["staging_path"]).exists()):
                return False
        with opened(self.catalog.path) as connection, transaction(connection):
            result = connection.execute("""UPDATE maintenance_intents SET state='failed',error='file_in_use'
                WHERE intent_id=? AND state='prepared'""", (intent["intent_id"],))
            if result.rowcount != 1:
                return False
            for item in items:
                changed = connection.execute("""UPDATE days SET state='ready'
                    WHERE source_id=? AND day=? AND state='deleting'""", (item["source_id"], item["day"]))
                if changed.rowcount != 1:
                    raise AppError("integrity_failed")
        return True

    def apply(self, intent_id, *, recovering=False):
        intent, items = self._rows(intent_id)
        importing = intent["operation"] == "ui.storage.import"
        if intent["state"] == "failed":
            raise AppError("integrity_failed", details={"intent_id": intent_id})
        retry_receipt = False
        if recovering and self.bundles.artifacts:
            job = self.bundles.artifacts.get_job(intent["job_id"])
            if job["state"] == "failed":
                if ((job["error"] or {}).get("code") != "file_in_use" or job["operation_id"] != intent["operation"]
                        or job["idempotency_key"] != intent["idempotency_key"] or job["principal_scope"] != intent["principal_scope"]):
                    raise AppError("integrity_failed")
                # An older service could report failure before the first move
                # and leave a prepared delete behind. Do not silently run it.
                if self._cancel_unmoved_delete(intent, items):
                    return {"intent_id": intent_id, "job_id": intent["job_id"], "state": "failed", "days": 0}
                retry_receipt = True
        if importing and self.bundles.artifacts is None:
            from ccwa.store.artifacts import ArtifactStore
            self.bundles.artifacts = ArtifactStore(self.root).start(recover=False)
        if importing and self.bundles.artifacts:
            metadata = json.loads(intent["manifest_json"])
            try:
                self.bundles.artifacts.import_bundle_annotations(metadata.get("annotations", []),
                    metadata.get("thread_annotations", []), import_id=intent_id)
            except AppError as error:
                # New intents import labels before moving any facts. A concurrent
                # edit can safely reject that prepared intent without blocking
                # all future startup recovery.
                if intent["state"] == "prepared" and all(
                        safe_child(self.root, item["staging_path"]).exists() and
                        not safe_child(self.root, item["original_path"]).exists() for item in items):
                    with opened(self.catalog.path) as connection, transaction(connection):
                        connection.execute("UPDATE maintenance_intents SET state='failed',error=? WHERE intent_id=?",
                                           (error.code, intent_id))
                    self.bundles.artifacts.update_job(intent["job_id"], state="failed", error={"code": error.code})
                raise
            self._fault("metadata_imported", intent_id)
        if intent["state"] in ("prepared", "moving"):
            for item in items:
                original, staged = (safe_child(self.root, item[key]) for key in ("original_path", "staging_path"))
                source, target = (staged, original) if importing else (original, staged)
                if source.exists() and target.exists():
                    return self._failed(intent_id, "both_paths_exist")
                if not source.exists() and not target.exists():
                    return self._failed(intent_id, "both_paths_missing")
                actual = source if source.exists() else target
                if file_hash(actual/"raw.sqlite") != item["expected_sha256"]:
                    return self._failed(intent_id, "content_changed")
                if source.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        move_directory(source, target)
                    except AppError as error:
                        if error.code != "file_in_use" or importing or recovering:
                            raise
                        cancelled = item["item_no"] == 0 and self._cancel_unmoved_delete(intent, items)
                        reason = "delete_not_started" if cancelled else "delete_pending_recovery"
                        if cancelled and json.loads(intent["manifest_json"]).get("managed_job", True):
                            self.bundles.artifacts.update_job(intent["job_id"], state="failed",
                                error={"code": error.code, "details": {"reason": reason}}, cancellable=False)
                        raise AppError(error.code, retryable=cancelled, details={"reason": reason}) from None
                self._fault("after_move", item["item_no"])
                with opened(self.catalog.path) as connection, transaction(connection):
                    connection.execute("UPDATE maintenance_items SET state='moved' WHERE intent_id=? AND item_no=?", (intent_id, item["item_no"]))
                    connection.execute("UPDATE maintenance_intents SET state='moving' WHERE intent_id=?", (intent_id,))
            self._publish(intent, items, importing)
            self._fault("catalog_committed", intent_id)
            backup(self.catalog.path, self.root/"catalog.backup.sqlite")
        if not importing:
            for item in items:
                staged = safe_child(self.root, item["staging_path"])
                if staged.exists():
                    shutil.rmtree(staged)
                self._fault("after_cleanup", item["item_no"])
        else:
            preview = json.loads(intent["manifest_json"])["preview_token"]
            staged = self.root/"imports"/".staging"/str(parse_uuid(preview))
            if staged.exists():
                shutil.rmtree(staged)
        self.store.catalog_revision = self.catalog.revision
        result = {"intent_id": intent_id, "job_id": intent["job_id"], "state": "completed", "days": len(items)}
        if self.bundles.artifacts and (recovering or json.loads(intent["manifest_json"]).get("managed_job", True)):
            if retry_receipt:
                # The original operation is already durable. Reconcile its
                # failed receipt without submitting any new work to the queue.
                self.bundles.artifacts.update_job(intent["job_id"], state="queued", cancellable=False)
                self.bundles.artifacts.update_job(intent["job_id"], state="running", cancellable=False)
            job = self.bundles.artifacts.get_job(intent["job_id"])
            if job["state"] != "succeeded":
                self.bundles.artifacts.update_job(intent["job_id"], state="succeeded", phase="completed", completed_units=len(items),
                                                  total_units=len(items), cancellable=False, result_ref={"type": "job", "id": intent["job_id"]})
            self.bundles.artifacts.complete_job_reservation(intent["job_id"], result)
        with opened(self.catalog.path) as connection, transaction(connection):
            connection.execute("UPDATE maintenance_intents SET state='completed' WHERE intent_id=?", (intent_id,))
        return result

    def _publish(self, intent, items, importing):
        manifest = json.loads(intent["manifest_json"])
        with opened(self.catalog.path) as connection, transaction(connection):
            revision = self.catalog.bump(connection)
            if importing:
                bundle = manifest["bundle"]
                for source in bundle["sources"]:
                    connection.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?)", (source["source_id"], source.get("host") or "unknown", source.get("host")))
                for item in items:
                    connection.execute("INSERT INTO days VALUES(?,?,'imported','ready',1,?,?)",
                                       (item["source_id"], item["day"], now_us(), item["expected_sha256"]))
                    path = safe_child(self.root, item["original_path"])/"raw.sqlite"
                    with opened(path, readonly=True) as raw:
                        for row in raw.execute("SELECT exchange_id FROM exchanges ORDER BY origin_ingest_seq,exchange_id"):
                            existing = connection.execute("SELECT state FROM ingest_receipts WHERE source_id=? AND exchange_id=? ORDER BY ingest_seq DESC LIMIT 1", (item["source_id"], row[0])).fetchone()
                            if existing:
                                # Deletion keeps old sequence receipts; reimport receives a fresh local ordinal.
                                if existing[0] != "deleted":
                                    raise AppError("source_day_conflict")
                            seq = connection.execute("INSERT INTO ingest_receipts(source_id,exchange_id,day,state,ready_catalog_revision) VALUES(?,?,?,'ready',?)",
                                                     (item["source_id"], row[0], item["day"], revision)).lastrowid
                            connection.execute("INSERT INTO exchange_locations VALUES(?,?,?,?)", (item["source_id"], row[0], item["day"], seq))
                connection.execute("INSERT OR IGNORE INTO imported_bundles VALUES(?,?)", (bundle["bundle_id"], file_hash(self.root/"imports"/".staging"/manifest["preview_token"]/"manifest.json")))
            else:
                removed = {(item["source_id"], item["day"]) for item in items}
                for item in items:
                    parameters = (item["source_id"], item["day"])
                    connection.execute("DELETE FROM exchange_locations WHERE source_id=? AND day=?", parameters)
                    connection.execute("UPDATE ingest_receipts SET state='deleted' WHERE source_id=? AND day=? AND state IN ('pending','ready')", parameters)
                    connection.execute("DELETE FROM days WHERE source_id=? AND day=?", parameters)
                # A failed reserve may have no receipt yet. Persist only the
                # identities captured at the writer barrier, in this deletion's
                # commit, so retries cannot resurrect them or ban future captures.
                for pending in manifest.get("pending_captures", []):
                    identity = (pending["source_id"], pending["exchange_id"])
                    connection.execute("""INSERT INTO ingest_receipts(source_id,exchange_id,day,state)
                      SELECT ?,?,?,'deleted' WHERE NOT EXISTS (
                        SELECT 1 FROM ingest_receipts WHERE source_id=? AND exchange_id=?)""",
                        (*identity, pending["day"], *identity))
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name='thread_members'").fetchone():
                    from ccwa.store.thread_index import close_members
                    close_members(connection, removed, revision)
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name='generation_roots'").fetchone():
                    for source, day in removed:
                        connection.execute("DELETE FROM generation_roots WHERE source_id=? AND day=?", (source, day))
                        connection.execute("UPDATE session_members SET valid_to_catalog_revision=? WHERE source_id=? AND day=? AND valid_to_catalog_revision IS NULL",
                                           (revision, source, day))
                    connection.execute("INSERT INTO timeline_publications VALUES(?,?,NULL,'[]','','ready')", (str(uuid4()), revision))
                    for snapshot in connection.execute("SELECT snapshot_id,context_json FROM query_snapshots WHERE invalidated=0").fetchall():
                        if uses_days(json.loads(snapshot[1]), removed):
                            connection.execute("UPDATE query_snapshots SET invalidated=1 WHERE snapshot_id=?", (snapshot[0],))
            connection.execute("UPDATE maintenance_intents SET state='catalog_committed' WHERE intent_id=?", (intent["intent_id"],))

    def _failed(self, intent_id, reason):
        with opened(self.catalog.path) as connection, transaction(connection):
            connection.execute("UPDATE maintenance_intents SET state='failed',error=? WHERE intent_id=?", (reason, intent_id))
        raise AppError("integrity_failed", details={"reason": reason, "intent_id": intent_id})

    def recover(self):
        with opened(self.catalog.path, readonly=True) as connection:
            intents = connection.execute("SELECT intent_id FROM maintenance_intents WHERE state NOT IN ('completed','failed') ORDER BY created_at,intent_id").fetchall()
        results = []
        for row in intents:
            results.append(self.apply(row[0], recovering=True))
        return results

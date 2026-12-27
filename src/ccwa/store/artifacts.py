# feature_ids: APP-04, TOOL-02, TOOL-06, NFR-07
"""Durable mutation reservations and job state; no workers or external side effects."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import parse_uuid
from ccwa.store.db import opened, transaction, canonical, now_us, integrity, schema_version
from ccwa.store.query_io import checkpoint_connection

ARTIFACT_SCHEMA = """
CREATE TABLE jobs(job_id TEXT PRIMARY KEY,operation_id TEXT NOT NULL,object_ref_json TEXT NOT NULL,
 input_revision TEXT,input_digest TEXT NOT NULL,settings_revision INTEGER,created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL,state TEXT NOT NULL,phase TEXT NOT NULL,completed_units INTEGER NOT NULL,
 total_units INTEGER,unit TEXT NOT NULL,cancellable INTEGER NOT NULL,result_ref_json TEXT,error_json TEXT,
 revision INTEGER NOT NULL,principal_scope TEXT NOT NULL,control_session_id TEXT,idempotency_key TEXT,
 args_safe_json TEXT NOT NULL,input_snapshot_json TEXT NOT NULL,checkpoint_json TEXT NOT NULL,
 lease_refs_json TEXT NOT NULL,cancel_requested INTEGER NOT NULL DEFAULT 0);
CREATE TABLE job_parts(job_id TEXT REFERENCES jobs,part_no INTEGER,input_hash TEXT NOT NULL,state TEXT NOT NULL,
 result_ref_json TEXT,attempts INTEGER NOT NULL,updated_at INTEGER NOT NULL,PRIMARY KEY(job_id,part_no));
CREATE TABLE idempotency_records(principal_scope TEXT,operation_id TEXT,idempotency_key TEXT,
 input_digest TEXT NOT NULL,state TEXT NOT NULL,job_id TEXT REFERENCES jobs,response_ref_json TEXT,
 created_at INTEGER NOT NULL,finished_at INTEGER,expires_at INTEGER,owner_token TEXT NOT NULL,
 PRIMARY KEY(principal_scope,operation_id,idempotency_key));
CREATE TABLE annotations(annotation_id TEXT,valid_from_revision INTEGER,valid_to_revision INTEGER,
 target_step_id TEXT NOT NULL,star INTEGER NOT NULL,note TEXT NOT NULL,revision INTEGER NOT NULL,updated_at INTEGER NOT NULL,
 PRIMARY KEY(annotation_id,valid_from_revision));
CREATE UNIQUE INDEX current_annotation ON annotations(target_step_id) WHERE valid_to_revision IS NULL;
CREATE TABLE artifact_meta(id INTEGER PRIMARY KEY CHECK(id=1),annotation_revision INTEGER NOT NULL);
INSERT INTO artifact_meta VALUES(1,0);
PRAGMA user_version=1;
"""


@dataclass(frozen=True)
class Reservation:
    state: str
    principal: str
    operation: str
    key: str
    input_digest: str
    owner_token: str | None = None
    response: object = None
    job_id: str | None = None


class ArtifactStore:
    def __init__(self, root: Path, *, clock_us=None):
        self.root = Path(root)
        self.path = self.root / "artifacts.sqlite"
        self.clock_us = clock_us or now_us

    def start(self, *, recover=True):
        from ccwa.store.thread_annotations import initialize
        exists = self.path.exists()
        with opened(self.path) as connection:
            if not exists:
                connection.executescript(ARTIFACT_SCHEMA)
            schema_version(connection)
            initialize(connection)
            integrity(connection)
        if recover:
            self.recover()
        return self

    def close(self):
        # Each call or query closes its own handles. None are shared across threads.
        return None

    def recover(self):
        stamp = self.clock_us()
        with opened(self.path) as connection, transaction(connection):
            connection.execute("""UPDATE jobs SET state='interrupted',revision=revision+1,updated_at=?,cancellable=0
              WHERE state IN ('queued','running','cancelling')""", (stamp,))
            # A crash between effect and response cannot safely repeat an external effect.
            connection.execute("UPDATE idempotency_records SET state='outcome_unknown' WHERE state IN ('reserved','running') AND job_id IS NULL")
            connection.execute("UPDATE job_parts SET state='outcome_unknown',updated_at=? WHERE state='running'", (stamp,))

    def idem_begin(self, principal, operation, key, input):
        if principal not in ("shared", "ui", "service"):
            raise bad_parameter("principal", "unknown_principal")
        if not isinstance(operation, str) or not operation or len(operation) > 128:
            raise bad_parameter("operation", "invalid_operation")
        key = str(parse_uuid(key, "idempotency_key"))
        input_digest = hashlib.sha256(canonical(input).encode("utf-8")).hexdigest()
        stamp = self.clock_us()
        with opened(self.path) as connection, transaction(connection):
            row = connection.execute("SELECT * FROM idempotency_records WHERE principal_scope=? AND operation_id=? AND idempotency_key=?",
                                     (principal, operation, key)).fetchone()
            if row and row["expires_at"] is not None and stamp >= row["expires_at"]:
                connection.execute("DELETE FROM idempotency_records WHERE principal_scope=? AND operation_id=? AND idempotency_key=?",
                                   (principal, operation, key))
                row = None
            if row:
                if row["input_digest"] != input_digest:
                    raise AppError("idempotency_conflict")
                state = "replay" if row["state"] == "completed" or row["job_id"] else "outcome_unknown" if row["state"] == "outcome_unknown" else "in_progress"
                return Reservation(state, principal, operation, key, input_digest,
                                   response=json.loads(row["response_ref_json"]) if row["response_ref_json"] else None,
                                   job_id=row["job_id"])
            token = str(uuid4())
            connection.execute("INSERT INTO idempotency_records VALUES(?,?,?,?,'reserved',NULL,NULL,?,NULL,NULL,?)",
                               (principal, operation, key, input_digest, stamp, token))
            return Reservation("owner", principal, operation, key, input_digest, token)

    @staticmethod
    def _owned(connection, reservation):
        if reservation.state != "owner":
            raise AppError("idempotency_conflict")
        row = connection.execute("SELECT * FROM idempotency_records WHERE principal_scope=? AND operation_id=? AND idempotency_key=?",
                                 (reservation.principal, reservation.operation, reservation.key)).fetchone()
        if row is None or row["owner_token"] != reservation.owner_token or row["input_digest"] != reservation.input_digest or row["state"] not in ("reserved", "running"):
            raise AppError("idempotency_conflict")
        return row

    def idem_complete(self, reservation, response):
        encoded = canonical(response)
        stamp = self.clock_us()
        with opened(self.path) as connection, transaction(connection):
            existing = connection.execute("SELECT * FROM idempotency_records WHERE principal_scope=? AND operation_id=? AND idempotency_key=?",
                                          (reservation.principal, reservation.operation, reservation.key)).fetchone()
            if (existing is not None and existing["state"] == "completed" and existing["owner_token"] == reservation.owner_token
                    and existing["input_digest"] == reservation.input_digest and existing["response_ref_json"] == encoded):
                return response
            owned = self._owned(connection, reservation)
            if owned["job_id"]:
                job = self._job(connection, owned["job_id"])
                if job["state"] not in ("succeeded", "failed", "cancelled"):
                    connection.execute("UPDATE idempotency_records SET state='running',response_ref_json=? WHERE job_id=?",
                                       (encoded, owned["job_id"]))
                    return response
            connection.execute("""UPDATE idempotency_records SET state='completed',response_ref_json=?,finished_at=?,expires_at=?
              WHERE principal_scope=? AND operation_id=? AND idempotency_key=?""",
              (encoded, stamp, stamp+24*3600*1_000_000, reservation.principal, reservation.operation, reservation.key))
        return response

    def idem_unknown(self, reservation):
        with opened(self.path) as connection, transaction(connection):
            self._owned(connection, reservation)
            connection.execute("UPDATE idempotency_records SET state='outcome_unknown' WHERE principal_scope=? AND operation_id=? AND idempotency_key=?",
                               (reservation.principal, reservation.operation, reservation.key))

    def complete_job_reservation(self, job_id, response):
        """Recovery links the already committed result to its original durable key."""
        stamp = self.clock_us()
        with opened(self.path) as connection, transaction(connection):
            connection.execute("""UPDATE idempotency_records SET state='completed',response_ref_json=COALESCE(response_ref_json,?),finished_at=?,expires_at=?
              WHERE job_id=? AND state<>'completed'""", (canonical(response), stamp, stamp+24*3600*1_000_000, job_id))

    def create_job(self, reservation, *, object_ref=None, phase="queued", unit="items", total_units=None,
                   args_safe=None, input_snapshot=None, input_revision=None, settings_revision=None,
                   control_session_id=None, cancellable=True):
        if unit not in ("bytes", "steps", "parts", "items") or (total_units is not None and (type(total_units) is not int or total_units < 0)):
            raise bad_parameter("progress", "invalid_progress")
        stamp, job_id = self.clock_us(), str(uuid4())
        with opened(self.path) as connection, transaction(connection):
            owned = self._owned(connection, reservation)
            if owned["job_id"]:
                return self._job(connection, owned["job_id"])
            connection.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)", (
                job_id, reservation.operation, canonical(object_ref), input_revision, reservation.input_digest,
                settings_revision, stamp, stamp, "queued", phase, 0, total_units, unit, int(cancellable),
                None, None, 1, reservation.principal, control_session_id, reservation.key, canonical(args_safe or {}),
                canonical(input_snapshot or {}), "{}", "[]"))
            connection.execute("UPDATE idempotency_records SET state='running',job_id=? WHERE principal_scope=? AND operation_id=? AND idempotency_key=?",
                               (job_id, reservation.principal, reservation.operation, reservation.key))
            return self._job(connection, job_id)

    @staticmethod
    def _job(connection, job_id):
        row = connection.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise AppError("not_found")
        result = dict(row)
        for field in ("object_ref", "result_ref", "error", "args_safe", "input_snapshot", "checkpoint", "lease_refs"):
            encoded = result.pop(field+"_json")
            result[field] = json.loads(encoded) if encoded is not None else None
        result["cancellable"] = bool(result["cancellable"])
        result["cancel_requested"] = bool(result["cancel_requested"])
        return result

    def get_job(self, job_id):
        with checkpoint_connection(self.path, readonly=True) as connection:
            return self._job(connection, job_id)

    def job_reservation(self, job_id):
        """Domain recovery links an existing job; it never creates a second key."""
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM idempotency_records WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise AppError("not_found")
        return Reservation("owner", row["principal_scope"], row["operation_id"], row["idempotency_key"],
                           row["input_digest"], row["owner_token"], job_id=job_id)

    def list_jobs(self, *, principal=None, control_session_id=None, limit=100):
        with opened(self.path, readonly=True) as connection:
            rows = connection.execute("""SELECT job_id FROM jobs WHERE (? IS NULL OR principal_scope=?)
              AND (? IS NULL OR control_session_id=?) ORDER BY created_at DESC,job_id DESC LIMIT ?""",
              (principal, principal, control_session_id, control_session_id, limit)).fetchall()
            return [self._job(connection, row[0]) for row in rows]

    def update_job(self, job_id, *, expected_revision=None, state=None, phase=None, completed_units=None,
                   total_units=None, cancellable=None, result_ref=None, error=None, checkpoint=None, unit=None):
        transitions = {"queued": {"running", "cancelled", "failed", "interrupted"},
                       "running": {"cancelling", "succeeded", "failed", "interrupted"},
                       "cancelling": {"cancelled", "failed", "interrupted"},
                       "interrupted": {"queued", "failed", "succeeded"},
                       "succeeded": set(), "failed": {"queued"}, "cancelled": {"queued"}}
        with checkpoint_connection(self.path) as connection, transaction(connection):
            current = self._job(connection, job_id)
            if expected_revision is not None and current["revision"] != expected_revision:
                raise AppError("revision_conflict")
            target = state or current["state"]
            if target != current["state"] and target not in transitions[current["state"]]:
                raise bad_parameter("state", "invalid_job_transition")
            next_phase = phase or current["phase"]
            changed_phase = next_phase != current["phase"]
            units = (0 if changed_phase else current["completed_units"]) if completed_units is None else completed_units
            total = (None if changed_phase else current["total_units"]) if total_units is None else total_units
            next_unit = unit or current["unit"]
            if next_unit not in ("bytes", "steps", "parts", "items") or (not changed_phase and next_unit != current["unit"]):
                raise bad_parameter("unit", "invalid_phase_unit")
            if type(units) is not int or units < 0 or (total is not None and (type(total) is not int or total < units)):
                raise bad_parameter("progress", "invalid_progress")
            if next_phase == current["phase"] and units < current["completed_units"]:
                raise bad_parameter("progress", "nonmonotonic_progress")
            if target == "succeeded" and result_ref is None and current["result_ref"] is None:
                raise bad_parameter("result_ref", "committed_result_required")
            connection.execute("""UPDATE jobs SET state=?,phase=?,completed_units=?,total_units=?,cancellable=?,
              result_ref_json=?,error_json=?,checkpoint_json=?,unit=?,revision=revision+1,updated_at=? WHERE job_id=?""", (
                target, next_phase, units, total, int(current["cancellable"] if cancellable is None else cancellable),
                canonical(result_ref) if result_ref is not None else canonical(current["result_ref"]),
                canonical(error) if error is not None else canonical(current["error"]),
                canonical(checkpoint if checkpoint is not None else current["checkpoint"]), next_unit, self.clock_us(), job_id))
            if target == "queued" and current["state"] != "queued":
                connection.execute("UPDATE jobs SET cancel_requested=0,error_json=NULL WHERE job_id=?", (job_id,))
                connection.execute("UPDATE idempotency_records SET state='running',response_ref_json=NULL,finished_at=NULL,expires_at=NULL WHERE job_id=?", (job_id,))
            return self._job(connection, job_id)

    def cancel_job(self, job_id, *, expected_revision):
        with opened(self.path) as connection, transaction(connection):
            current = self._job(connection, job_id)
            if current["revision"] != expected_revision:
                raise AppError("revision_conflict")
            if not current["cancellable"] or current["state"] not in ("queued", "running"):
                raise AppError("busy")
            state = "cancelled" if current["state"] == "queued" else "cancelling"
            connection.execute("UPDATE jobs SET state=?,cancel_requested=1,updated_at=?,revision=revision+1 WHERE job_id=?",
                               (state, self.clock_us(), job_id))
            return self._job(connection, job_id)

    def put_job_part(self, job_id, part_no, input_hash, *, state, result_ref=None):
        if type(part_no) is not int or part_no < 0 or state not in ("queued", "running", "succeeded", "failed", "outcome_unknown"):
            raise bad_parameter("part", "invalid_part")
        with checkpoint_connection(self.path) as connection, transaction(connection):
            row = connection.execute("SELECT * FROM job_parts WHERE job_id=? AND part_no=?", (job_id, part_no)).fetchone()
            if row and row["input_hash"] != input_hash:
                raise AppError("revision_conflict")
            attempts = (row["attempts"] if row else 0) + int(state == "running")
            connection.execute("INSERT OR REPLACE INTO job_parts VALUES(?,?,?,?,?,?,?)",
                               (job_id, part_no, input_hash, state, canonical(result_ref), attempts, self.clock_us()))
            connection.execute("UPDATE jobs SET revision=revision+1,updated_at=? WHERE job_id=?", (self.clock_us(), job_id))

    def list_job_parts(self, job_id):
        with opened(self.path, readonly=True) as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM job_parts WHERE job_id=? ORDER BY part_no", (job_id,))]

    def get_job_part(self, job_id, part_no):
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM job_parts WHERE job_id=? AND part_no=?", (job_id, part_no)).fetchone()
            return dict(row) if row else None

    @property
    def annotation_revision(self):
        with opened(self.path, readonly=True) as connection:
            return connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]

    def get_annotation(self, step_id, *, as_of_revision=None):
        from ccwa.store.annotations import get_annotation
        with checkpoint_connection(self.path, readonly=True) as connection:
            return get_annotation(connection, step_id, as_of_revision)

    def annotations_at(self, step_ids, revision):
        """Read a bounded query batch at its frozen annotation revision."""
        with self.annotation_reader(revision) as read:
            return read(step_ids)

    @contextmanager
    def annotation_reader(self, revision):
        from ccwa.store.annotations import get_annotation
        with checkpoint_connection(self.path, readonly=True) as connection:
            def read(step_ids):
                if len(step_ids) > 1000:
                    raise ValueError("annotation batch exceeds 1000 steps")
                return {key: get_annotation(connection, key, revision) for key in step_ids}
            yield read

    def save_annotation(self, step_id, *, expected_revision, star=None, note=None, reservation=None):
        from ccwa.store.annotations import save_annotation, get_annotation
        with opened(self.path) as connection, transaction(connection):
            current = get_annotation(connection, step_id)
            star = current["star"] if star is None else star
            note = current["note"] if note is None else note
            result = save_annotation(connection, step_id, expected_revision, star, note, self.clock_us())
            if reservation is not None:
                self._owned(connection, reservation)
                stamp = self.clock_us()
                connection.execute("""UPDATE idempotency_records SET state='completed',response_ref_json=?,finished_at=?,expires_at=?
                  WHERE principal_scope=? AND operation_id=? AND idempotency_key=?""",
                  (canonical({"status": 200, "data": result}), stamp, stamp+86400_000_000,
                   reservation.principal, reservation.operation, reservation.key))
            return result

    def export_annotations(self, step_ids):
        return [annotation for step_id in sorted(step_ids) if (annotation := self.get_annotation(step_id))["revision"]]

    def import_annotations(self, annotations):
        from ccwa.store.annotations import get_annotation, save_annotation, validate_annotation
        with opened(self.path) as connection, transaction(connection):
            for annotation in annotations:
                validate_annotation(annotation)
                current = get_annotation(connection, annotation["target_step_id"])
                if current["revision"]:
                    if current["star"] != annotation["star"] or current["note"] != annotation["note"]:
                        raise AppError("revision_conflict", details={"field": "annotation"})
                    continue
                save_annotation(connection, annotation["target_step_id"], 0, annotation["star"], annotation["note"], self.clock_us())

    def get_thread_annotation(self, thread_id, *, as_of_revision=None):
        from ccwa.store.thread_annotations import get
        with opened(self.path, readonly=True) as connection:
            return get(connection, thread_id, as_of_revision)

    def save_thread_annotation(self, thread_id, source_id, *, expected_revision,
                               title=None, tags=None, note=None, reservation=None):
        from ccwa.store.thread_annotations import save
        with opened(self.path) as connection, transaction(connection):
            stamp = self.clock_us()
            result = save(connection, thread_id, source_id, expected_revision, stamp,
                          title=title, tags=tags, note=note)
            if reservation is not None:
                self._owned(connection, reservation)
                connection.execute("""UPDATE idempotency_records SET state='completed',response_ref_json=?,finished_at=?,expires_at=?
                  WHERE principal_scope=? AND operation_id=? AND idempotency_key=?""",
                  (canonical({"status": 200, "data": result}), stamp, stamp+86400_000_000,
                   reservation.principal, reservation.operation, reservation.key))
            return result

    def export_thread_annotations(self, thread_ids):
        from ccwa.store.thread_annotations import export
        with opened(self.path, readonly=True) as connection:
            return export(connection, thread_ids)

    def has_thread_annotations(self, source_ids):
        with opened(self.path, readonly=True) as connection:
            return any(connection.execute("SELECT 1 FROM thread_annotations WHERE source_id=? AND valid_to_revision IS NULL LIMIT 1",
                (source,)).fetchone() for source in source_ids)

    def import_thread_annotations(self, rows):
        from ccwa.store.thread_annotations import import_rows
        with opened(self.path) as connection, transaction(connection):
            import_rows(connection, rows, self.clock_us)

    def import_bundle_annotations(self, annotations, thread_annotations, *, import_id=None):
        from ccwa.store.bundle_annotations import import_metadata
        return import_metadata(self, annotations, thread_annotations, import_id)

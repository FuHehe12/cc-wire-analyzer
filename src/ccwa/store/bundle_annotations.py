# feature_ids: REC-04, REC-07, APP-04, NFR-07
"""Bundle metadata validation and atomic, replayable artifact imports."""
import hashlib
import json

from ccwa.core.errors import AppError
from ccwa.core.ids import parse_uuid
from ccwa.store.annotations import get_annotation, save_annotation, validate_annotation
from ccwa.store import thread_annotations
from ccwa.store.db import canonical, opened, transaction


def read_threads(staging):
    path = staging / "thread_annotations.jsonl"
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        while line := stream.readline(300000):
            if len(line) >= 300000 or not line.endswith("\n"):
                raise AppError("integrity_failed", details={"reason": "thread_annotation_length"})
            rows.append(json.loads(line))
    return rows


def validate_threads(rows, sources):
    seen = set()
    for row in rows:
        value = thread_annotations.validate_annotation(row)
        if value["source_id"] not in sources or value["thread_id"] in seen:
            raise AppError("integrity_failed", details={"reason": "thread_annotation_target"})
        seen.add(value["thread_id"])


def conflicts(artifacts, annotations, threads):
    result = []
    with opened(artifacts.path, readonly=True) as connection:
        revision = connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]
        for row in annotations:
            current = get_annotation(connection, row["target_step_id"], revision)
            if current["revision"] and any(current[key] != row[key] for key in ("star", "note")):
                result.append({"code": "revision_conflict", "field": "annotation", "step_id": row["target_step_id"]})
        for row in threads:
            value = thread_annotations.validate_annotation(row)
            current = thread_annotations.get(connection, value["thread_id"], revision)
            if current["revision"] and any(current[key] != value[key] for key in ("source_id", "title", "tags", "note")):
                result.append({"code": "revision_conflict", "field": "thread_annotation", "thread_id": value["thread_id"]})
    return result


def import_metadata(artifacts, annotations, threads, import_id=None):
    """The receipt commits with both metadata kinds, before raw-file movement.

    On replay, a later intentional user edit must not be mistaken for a new
    import conflict. The fixed maintenance-intent ID binds the original input.
    """
    import_id = str(parse_uuid(import_id, "import_id")) if import_id is not None else None
    digest = hashlib.sha256(canonical({"annotations": annotations, "thread_annotations": threads}).encode("utf-8")).hexdigest()
    with opened(artifacts.path) as connection, transaction(connection):
        version = connection.execute("SELECT version FROM artifact_extensions WHERE name='bundle_annotations'").fetchone()
        if version is not None and version[0] != 1:
            raise AppError("source_unavailable", details={"reason": "unsupported_bundle_annotation_schema"})
        connection.execute("INSERT OR IGNORE INTO artifact_extensions VALUES('bundle_annotations',1)")
        connection.execute("""CREATE TABLE IF NOT EXISTS bundle_annotation_imports(
          import_id TEXT PRIMARY KEY,input_digest TEXT NOT NULL,imported_at INTEGER NOT NULL)""")
        if import_id:
            receipt = connection.execute("SELECT input_digest FROM bundle_annotation_imports WHERE import_id=?", (import_id,)).fetchone()
            if receipt:
                if receipt[0] != digest:
                    raise AppError("idempotency_conflict", details={"reason": "bundle_annotation_input_changed"})
                return
        for row in annotations:
            validate_annotation(row)
            current = get_annotation(connection, row["target_step_id"])
            if current["revision"]:
                if any(current[key] != row[key] for key in ("star", "note")):
                    raise AppError("revision_conflict", details={"field": "annotation"})
                continue
            save_annotation(connection, row["target_step_id"], 0, row["star"], row["note"], artifacts.clock_us())
        thread_annotations.import_rows(connection, threads, artifacts.clock_us)
        if import_id:
            connection.execute("INSERT INTO bundle_annotation_imports VALUES(?,?,?)", (import_id, digest, artifacts.clock_us()))

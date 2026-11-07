# feature_ids: APP-04, SEQ-01, REC-01, NFR-07
"""Versioned user thread metadata; native identities never depend on labels."""
import json
import re

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import parse_uuid
from ccwa.store.db import canonical

SCHEMA = """
INSERT OR IGNORE INTO artifact_extensions VALUES('thread_annotations',1);
CREATE TABLE IF NOT EXISTS thread_annotations(thread_id TEXT,source_id TEXT NOT NULL,
 valid_from_revision INTEGER NOT NULL,valid_to_revision INTEGER,title TEXT NOT NULL,
 tags_json TEXT NOT NULL,note TEXT NOT NULL,revision INTEGER NOT NULL,updated_at INTEGER NOT NULL,
 PRIMARY KEY(thread_id,valid_from_revision));
CREATE UNIQUE INDEX IF NOT EXISTS current_thread_annotation ON thread_annotations(thread_id)
 WHERE valid_to_revision IS NULL;
"""


def initialize(connection):
    connection.execute("CREATE TABLE IF NOT EXISTS artifact_extensions(name TEXT PRIMARY KEY,version INTEGER NOT NULL)")
    row = connection.execute("SELECT version FROM artifact_extensions WHERE name='thread_annotations'").fetchone()
    if row is not None and row[0] != 1:
        raise AppError("source_unavailable", details={"reason": "unsupported_thread_annotation_schema"})
    connection.executescript(SCHEMA)


def thread_id(value):
    if not isinstance(value, str) or re.fullmatch(r"thread_[0-9a-f]{32}", value) is None:
        raise bad_parameter("thread_id", "invalid_thread_id")
    return value


def text(value, field, maximum, *, nonempty=False):
    if not isinstance(value, str) or len(value) > maximum or nonempty and not value.strip():
        raise bad_parameter(field, "invalid_thread_annotation")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise bad_parameter(field, "invalid_unicode") from None
    return value


def fields(title, tags, note):
    title = text(title, "title", 256)
    note = text(note, "note", 65536)
    if not isinstance(tags, list) or len(tags) > 32:
        raise bad_parameter("tags", "invalid_thread_tags")
    for tag in tags:
        text(tag, "tags", 64, nonempty=True)
    if len(set(tags)) != len(tags):
        raise bad_parameter("tags", "duplicate_thread_tags")
    return {"title": title, "tags": sorted(tags), "note": note}


def validate_annotation(value):
    required = {"thread_id", "source_id", "title", "tags", "note"}
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - (required | {"revision", "updated_at"}):
        raise bad_parameter("thread_annotation", "invalid_fields")
    result = {"thread_id": thread_id(value["thread_id"]),
              "source_id": str(parse_uuid(value["source_id"]))} | fields(value["title"], value["tags"], value["note"])
    if "revision" in value and (type(value["revision"]) is not int or value["revision"] < 1):
        raise bad_parameter("revision", "invalid_thread_annotation_revision")
    if "updated_at" in value and (type(value["updated_at"]) is not int or value["updated_at"] < 0):
        raise bad_parameter("updated_at", "invalid_thread_annotation_time")
    return result


def get(connection, target, revision=None):
    target = thread_id(target)
    if revision is None:
        revision = connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]
    if type(revision) is not int or revision < 0:
        raise bad_parameter("as_of_revision", "invalid_annotation_revision")
    row = connection.execute("""SELECT * FROM thread_annotations WHERE thread_id=? AND valid_from_revision<=?
      AND (valid_to_revision IS NULL OR valid_to_revision>?)""", (target, revision, revision)).fetchone()
    if row is None:
        return {"thread_id": target, "source_id": None, "title": "", "tags": [], "note": "",
                "revision": 0, "updated_at": None}
    return {key: row[key] for key in ("thread_id", "source_id", "title", "note", "revision", "updated_at")} | {
        "tags": json.loads(row["tags_json"])}


def save(connection, target, source, expected_revision, stamp, *, title=None, tags=None, note=None):
    target, source = thread_id(target), str(parse_uuid(source))
    current = get(connection, target)
    if type(expected_revision) is not int or expected_revision != current["revision"]:
        raise AppError("revision_conflict", details={"current": current})
    if current["source_id"] not in (None, source):
        raise AppError("revision_conflict", details={"field": "source_id"})
    metadata = fields(current["title"] if title is None else title,
                      current["tags"] if tags is None else tags, current["note"] if note is None else note)
    connection.execute("UPDATE artifact_meta SET annotation_revision=annotation_revision+1 WHERE id=1")
    revision = connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]
    connection.execute("UPDATE thread_annotations SET valid_to_revision=? WHERE thread_id=? AND valid_to_revision IS NULL",
                       (revision, target))
    connection.execute("INSERT INTO thread_annotations VALUES(?,?,?,NULL,?,?,?,?,?)",
                       (target, source, revision, metadata["title"], canonical(metadata["tags"]),
                        metadata["note"], expected_revision+1, stamp))
    return get(connection, target)


def export(connection, targets):
    revision = connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]
    return [value for target in sorted(set(targets)) if (value := get(connection, target, revision))["revision"]]


def import_rows(connection, rows, clock_us):
    for row in rows:
        value = validate_annotation(row)
        current = get(connection, value["thread_id"])
        if current["revision"]:
            if any(current[key] != value[key] for key in ("source_id", "title", "tags", "note")):
                raise AppError("revision_conflict", details={"field": "thread_annotation"})
            continue
        save(connection, value["thread_id"], value["source_id"], 0, clock_us(),
             **{key: value[key] for key in ("title", "tags", "note")})

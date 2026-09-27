# feature_ids: TOOL-03, APP-02
"""Annotations retain every value needed by a frozen query."""
from uuid import NAMESPACE_URL, uuid5

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import decode_step_id


def validate_annotation(value):
    decode_step_id(value["target_step_id"])
    if type(value["star"]) is not bool or not isinstance(value["note"], str) or len(value["note"]) > 65536:
        raise bad_parameter("annotation", "invalid_annotation")


def get_annotation(connection, step_id, revision=None):
    decode_step_id(step_id)
    if revision is None:
        revision = connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]
    row = connection.execute("""SELECT * FROM annotations WHERE target_step_id=? AND valid_from_revision<=?
      AND (valid_to_revision IS NULL OR valid_to_revision>?)""", (step_id, revision, revision)).fetchone()
    if row is None:
        return {"annotation_id": str(uuid5(NAMESPACE_URL, step_id)), "target_step_id": step_id,
                "star": False, "note": "", "revision": 0, "updated_at": None}
    return {key: bool(row[key]) if key == "star" else row[key] for key in
            ("annotation_id", "target_step_id", "star", "note", "revision", "updated_at")}


def save_annotation(connection, step_id, expected_revision, star, note, stamp):
    validate_annotation({"target_step_id": step_id, "star": star, "note": note})
    current = get_annotation(connection, step_id)
    if type(expected_revision) is not int or current["revision"] != expected_revision:
        raise AppError("revision_conflict", details={"current": current})
    connection.execute("UPDATE artifact_meta SET annotation_revision=annotation_revision+1 WHERE id=1")
    revision = connection.execute("SELECT annotation_revision FROM artifact_meta WHERE id=1").fetchone()[0]
    connection.execute("UPDATE annotations SET valid_to_revision=? WHERE target_step_id=? AND valid_to_revision IS NULL", (revision, step_id))
    connection.execute("INSERT INTO annotations VALUES(?,?,NULL,?,?,?,?,?)",
                       (current["annotation_id"], revision, step_id, int(star), note, expected_revision+1, stamp))
    return get_annotation(connection, step_id)

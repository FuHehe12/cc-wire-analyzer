# feature_ids: TOOL-02, TOOL-03, NFR-07
"""Independent immutable text copies; edits only change snapshot metadata."""
from __future__ import annotations

import codecs
import hashlib
import json
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import decode_step_id, parse_uuid
from ccwa.store.db import canonical, opened, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS artifact_extensions(name TEXT PRIMARY KEY,version INTEGER NOT NULL);
INSERT OR IGNORE INTO artifact_extensions VALUES('prompt_snapshots',1);
CREATE TABLE IF NOT EXISTS prompt_snapshots(snapshot_id TEXT PRIMARY KEY,metadata_json TEXT NOT NULL,
 revision INTEGER NOT NULL,created_at INTEGER NOT NULL,immutable_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS artifact_contents(content_hash TEXT PRIMARY KEY,utf8_bytes INTEGER NOT NULL,
 unicode_chars INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS artifact_content_chunks(content_hash TEXT REFERENCES artifact_contents ON DELETE CASCADE,
 ordinal INTEGER,bytes BLOB NOT NULL,chunk_hash TEXT NOT NULL,PRIMARY KEY(content_hash,ordinal));
CREATE TABLE IF NOT EXISTS snapshot_sections(snapshot_id TEXT REFERENCES prompt_snapshots ON DELETE CASCADE,
 ordinal INTEGER,section_json TEXT NOT NULL,content_hash TEXT REFERENCES artifact_contents,
 PRIMARY KEY(snapshot_id,ordinal));
CREATE TABLE IF NOT EXISTS snapshot_previews(token TEXT PRIMARY KEY,kind TEXT NOT NULL,payload_json TEXT NOT NULL,
 expires_at INTEGER NOT NULL,used INTEGER NOT NULL DEFAULT 0);
"""


def metadata_fields(name, note, tags):
    if not isinstance(name, str) or not name.strip() or len(name) > 256:
        raise bad_parameter("name", "nonempty_max_256")
    if not isinstance(note, str) or len(note) > 65536:
        raise bad_parameter("note", "max_65536")
    if not isinstance(tags, list) or len(tags) > 64 or any(not isinstance(x, str) or not x or len(x) > 128 for x in tags):
        raise bad_parameter("tags", "invalid_tags")
    return {"name": name, "note": note, "tags": sorted(set(tags))}


class PromptSnapshots:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.path = artifacts.path
        self.clock_us = artifacts.clock_us

    def start(self):
        with opened(self.path) as connection:
            connection.executescript(SCHEMA)
            if connection.execute("SELECT version FROM artifact_extensions WHERE name='prompt_snapshots'").fetchone()[0] != 1:
                raise AppError("source_unavailable", details={"reason": "unsupported_snapshot_schema"})
        return self

    @staticmethod
    def _get(connection, snapshot_id):
        snapshot_id = str(parse_uuid(snapshot_id, "prompt_snapshot_id"))
        row = connection.execute("SELECT * FROM prompt_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if row is None:
            raise AppError("not_found")
        value = json.loads(row["metadata_json"])
        value.update(prompt_snapshot_id=snapshot_id, revision=row["revision"], created_at=row["created_at"])
        value["sections"] = [json.loads(section[0]) for section in connection.execute(
            "SELECT section_json FROM snapshot_sections WHERE snapshot_id=? ORDER BY ordinal", (snapshot_id,))]
        value["content_hashes"] = [section["content_hash"] for section in value["sections"]]
        return value

    def get(self, snapshot_id):
        with opened(self.path, readonly=True) as connection:
            return self._get(connection, snapshot_id)

    def list(self, *, q=None, tag=None, limit=100, before=None):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise bad_parameter("limit", "out_of_range")
        with opened(self.path, readonly=True) as connection:
            rows = connection.execute("""SELECT snapshot_id FROM prompt_snapshots WHERE
              (? IS NULL OR instr(lower(json_extract(metadata_json,'$.name')),lower(?))>0)
              AND (? IS NULL OR EXISTS(SELECT 1 FROM json_each(metadata_json,'$.tags') WHERE value=?))
              AND (? IS NULL OR snapshot_id<?) ORDER BY snapshot_id DESC LIMIT ?""",
              (q, q, tag, tag, before, before, limit)).fetchall()
            result = []
            for row in rows:
                value = self._get(connection, row[0])
                value["section_count"] = len(value.pop("sections"))
                result.append(value)
            return result

    def create(self, *, name, note="", tags=None, source_step_id=None, source_ref=None,
               normalization_version="1", provenance=None, sections, content, reservation=None,
               snapshot_id=None, created_at=None, revision=1):
        fields = metadata_fields(name, note, tags or [])
        if source_step_id is not None:
            decode_step_id(source_step_id)
        if not isinstance(normalization_version, str) or len(normalization_version) > 128:
            raise bad_parameter("normalization_version", "invalid_version")
        fields.update(source_step_id=source_step_id, source_ref=source_ref, normalization_version=normalization_version,
                      provenance=provenance or {})
        if len(canonical(fields).encode("utf-8")) > 256*1024:
            raise AppError("input_too_large")
        snapshot_id = str(parse_uuid(snapshot_id, "prompt_snapshot_id")) if snapshot_id else str(uuid4())
        created_at = self.clock_us() if created_at is None else created_at
        if type(created_at) is not int or created_at < 0 or type(revision) is not int or revision < 1:
            raise bad_parameter("snapshot", "invalid_revision_or_timestamp")
        with opened(self.path) as connection, transaction(connection):
            self._insert(connection, snapshot_id, fields, sections, content, created_at, revision)
            result = self._get(connection, snapshot_id)
            self.finish_mutation(connection, result, reservation=reservation)
            return result

    @staticmethod
    def _insert(connection, snapshot_id, fields, sections, content, stamp, revision):
        if not isinstance(sections, list) or not sections or len(sections) > 1000:
            raise bad_parameter("sections", "expected_1_to_1000")
        clean = []
        for ordinal, section in enumerate(sections):
            if not isinstance(section, dict) or set(section) != {"section_id", "part_id", "field", "kind", "source_refs", "content_hash", "utf8_bytes", "unicode_chars"}:
                raise bad_parameter("sections", "invalid_section")
            if section["section_id"] != str(ordinal) or any(not isinstance(section[k], str) for k in ("part_id", "field", "kind")):
                raise bad_parameter("sections", "invalid_section_identity")
            sha = section["content_hash"]
            if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
                raise bad_parameter("content_hash", "invalid_hash")
            if any(type(section[k]) is not int or section[k] < 0 for k in ("utf8_bytes", "unicode_chars")):
                raise bad_parameter("sections", "invalid_size")
            clean.append(section)
        if len(canonical(clean).encode("utf-8")) > 1024*1024:
            raise AppError("input_too_large")
        immutable = hashlib.sha256(canonical({"sections": clean, "source_ref": fields["source_ref"],
            "source_step_id": fields["source_step_id"], "normalization_version": fields["normalization_version"],
            "provenance": fields["provenance"]}).encode()).hexdigest()
        existing = connection.execute("SELECT * FROM prompt_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if existing:
            if (existing["immutable_hash"] == immutable and existing["metadata_json"] == canonical(fields)
                    and existing["revision"] == revision and existing["created_at"] == stamp):
                return False
            raise AppError("revision_conflict", details={"reason": "snapshot_id_conflict"})
        connection.execute("INSERT INTO prompt_snapshots VALUES(?,?,?,?,?)", (snapshot_id, canonical(fields), revision, stamp, immutable))
        for ordinal, section in enumerate(clean):
            PromptSnapshots._content(connection, section, content(section))
            connection.execute("INSERT INTO snapshot_sections VALUES(?,?,?,?)", (snapshot_id, ordinal, canonical(section), section["content_hash"]))
        return True

    @staticmethod
    def _content(connection, section, chunks):
        sha, expected = section["content_hash"], (section["utf8_bytes"], section["unicode_chars"])
        existing = connection.execute("SELECT utf8_bytes,unicode_chars FROM artifact_contents WHERE content_hash=?", (sha,)).fetchone()
        if existing and tuple(existing) != expected:
            raise AppError("integrity_failed")
        if not existing:
            connection.execute("INSERT INTO artifact_contents VALUES(?,?,?)", (sha, *expected))
        decoder, digest, count, chars, ordinal = codecs.getincrementaldecoder("utf-8")(), hashlib.sha256(), 0, 0, 0
        try:
            for block in chunks:
                if not isinstance(block, bytes) or len(block) > 1024*1024:
                    raise bad_parameter("content", "bounded_bytes_required")
                digest.update(block)
                count += len(block)
                chars += len(decoder.decode(block))
                if count > expected[0]:
                    raise AppError("integrity_failed")
                if not existing:
                    connection.execute("INSERT INTO artifact_content_chunks VALUES(?,?,?,?)", (sha, ordinal, block, hashlib.sha256(block).hexdigest()))
                ordinal += 1
            chars += len(decoder.decode(b"", final=True))
        except UnicodeError:
            raise AppError("integrity_failed", details={"reason": "snapshot_utf8"}) from None
        if (count, chars) != expected or digest.hexdigest() != sha:
            raise AppError("integrity_failed", details={"reason": "snapshot_content_hash_or_length"})

    def iter_content(self, snapshot_id, section_id):
        snapshot = self.get(snapshot_id)
        section = next((item for item in snapshot["sections"] if item["section_id"] == section_id), None)
        if section is None:
            raise AppError("not_found")
        digest, count = hashlib.sha256(), 0
        with opened(self.path, readonly=True) as connection:
            connection.execute("BEGIN")
            for row in connection.execute("SELECT bytes,chunk_hash FROM artifact_content_chunks WHERE content_hash=? ORDER BY ordinal", (section["content_hash"],)):
                block = bytes(row[0])
                if hashlib.sha256(block).hexdigest() != row[1]:
                    raise AppError("integrity_failed")
                digest.update(block)
                count += len(block)
                yield block
        if count != section["utf8_bytes"] or digest.hexdigest() != section["content_hash"]:
            raise AppError("integrity_failed")

    def read_part(self, snapshot_id, section_id, *, offset_chars=0, length_chars=65536):
        if type(offset_chars) is not int or offset_chars < 0 or type(length_chars) is not int or not 1 <= length_chars <= 1048576:
            raise bad_parameter("range", "invalid_char_range")
        decoder, position, pieces = codecs.getincrementaldecoder("utf-8")(), 0, []
        for block in self.iter_content(snapshot_id, section_id):
            text = decoder.decode(block)
            piece = text[max(0, offset_chars-position):max(0, min(len(text), offset_chars+length_chars-position))]
            if piece:
                pieces.append(piece)
            position += len(text)
        position += len(decoder.decode(b"", final=True))
        if offset_chars > position:
            raise AppError("range_invalid")
        text = "".join(pieces)
        end = offset_chars+len(text)
        return {"text": text, "offset_chars": offset_chars, "length_chars": len(text), "total_chars": position,
                "truncated": end < position, "next_offset_chars": end if end < position else None}

    def update(self, snapshot_id, *, expected_revision, name, note, tags, reservation=None):
        fields = metadata_fields(name, note, tags)
        with opened(self.path) as connection, transaction(connection):
            value = self._get(connection, snapshot_id)
            if value["revision"] != expected_revision:
                raise AppError("revision_conflict")
            metadata = {key: val for key, val in value.items() if key not in ("prompt_snapshot_id", "revision", "created_at", "sections", "content_hashes")}
            metadata.update(fields)
            connection.execute("UPDATE prompt_snapshots SET metadata_json=?,revision=revision+1 WHERE snapshot_id=?", (canonical(metadata), value["prompt_snapshot_id"]))
            result = self._get(connection, snapshot_id)
            self.finish_mutation(connection, result, reservation=reservation)
            return result

    def preview_delete(self, ids):
        ids = sorted({str(parse_uuid(value, "prompt_snapshot_id")) for value in ids})
        if not ids or len(ids) > 1000:
            raise bad_parameter("ids", "expected_1_to_1000")
        with opened(self.path) as connection, transaction(connection):
            values = [self._get(connection, sid) for sid in ids]
            report = {"preview_token": str(uuid4()), "object_ids": ids, "revisions": {v["prompt_snapshot_id"]: v["revision"] for v in values},
                      "count": len(ids), "bytes": sum(s["utf8_bytes"] for v in values for s in v["sections"]), "expires_at": self.clock_us()+60_000_000}
            connection.execute("INSERT INTO snapshot_previews VALUES(?,'delete',?,?,0)", (report["preview_token"], canonical(report), report["expires_at"]))
        return report

    def delete(self, token, *, job_id=None):
        with opened(self.path) as connection, transaction(connection):
            report = self.consume_preview(connection, token, "delete")
            for sid, revision in report["revisions"].items():
                if self._get(connection, sid)["revision"] != revision:
                    raise AppError("revision_conflict")
                connection.execute("DELETE FROM prompt_snapshots WHERE snapshot_id=?", (sid,))
            connection.execute("DELETE FROM artifact_contents WHERE NOT EXISTS(SELECT 1 FROM snapshot_sections s WHERE s.content_hash=artifact_contents.content_hash)")
            result = {"deleted": report["count"], "object_ids": report["object_ids"]}
            self.finish_mutation(connection, result, job_id=job_id)
            return result

    def consume_preview(self, connection, token, kind):
        token = str(parse_uuid(token, "preview_token"))
        row = connection.execute("SELECT * FROM snapshot_previews WHERE token=? AND kind=?", (token, kind)).fetchone()
        if row is None or row["used"] or row["expires_at"] <= self.clock_us():
            raise AppError("revision_conflict", details={"reason": "preview_expired_or_used"})
        connection.execute("UPDATE snapshot_previews SET used=1 WHERE token=?", (token,))
        return json.loads(row["payload_json"])

    def finish_mutation(self, connection, result, *, reservation=None, job_id=None):
        stamp = self.clock_us()
        if reservation:
            self.artifacts._owned(connection, reservation)
            connection.execute("""UPDATE idempotency_records SET state='completed',response_ref_json=?,finished_at=?,expires_at=?
              WHERE principal_scope=? AND operation_id=? AND idempotency_key=?""", (canonical({"status": 200, "data": result}), stamp,
              stamp+86400_000_000, reservation.principal, reservation.operation, reservation.key))
        if job_id:
            job = self.artifacts._job(connection, job_id)
            if job["cancel_requested"] or job["state"] not in ("running", "interrupted"):
                raise AppError("busy")
            connection.execute("UPDATE jobs SET state='succeeded',result_ref_json=?,cancellable=0,updated_at=?,revision=revision+1 WHERE job_id=?",
                               (canonical(result), stamp, job_id))
            connection.execute("UPDATE idempotency_records SET state='completed',finished_at=?,expires_at=? WHERE job_id=?", (stamp, stamp+86400_000_000, job_id))

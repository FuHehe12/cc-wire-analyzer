# feature_ids: TOOL-02, TOOL-06, NFR-07
"""Durable model input/output pieces; completion and job-part facts commit together."""
import hashlib
import json

from ccwa.core.text_boundary import page_text
from ccwa.core.errors import AppError
from ccwa.store.db import opened, transaction, canonical


class ModelResults:
    def __init__(self, artifacts):
        self.artifacts, self.path = artifacts, artifacts.path

    def start(self):
        with opened(self.path) as connection:
            connection.executescript("""
              CREATE TABLE IF NOT EXISTS model_results(job_id TEXT PRIMARY KEY REFERENCES jobs,
                metadata_json TEXT NOT NULL,prepared INTEGER NOT NULL,complete INTEGER NOT NULL,
                chars INTEGER NOT NULL,revision INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS model_segments(job_id TEXT REFERENCES model_results ON DELETE CASCADE,
                part_no INTEGER NOT NULL,parent_no INTEGER,start INTEGER NOT NULL,end INTEGER NOT NULL,
                input_text TEXT NOT NULL,input_hash TEXT NOT NULL,state TEXT NOT NULL,output_text TEXT,
                output_hash TEXT,usage_json TEXT NOT NULL,error_json TEXT,PRIMARY KEY(job_id,part_no));
            """)
        return self

    def prepare(self, job_id, metadata, pieces):
        # Preparing rows are private until the producer verifies the full source.
        # Release the writer between batches so cancellation/control can commit.
        with opened(self.path) as connection, transaction(connection):
            existing = connection.execute("SELECT prepared FROM model_results WHERE job_id=?", (job_id,)).fetchone()
            if existing and existing[0]:
                return
            connection.execute("DELETE FROM model_results WHERE job_id=?", (job_id,))
            connection.execute("INSERT INTO model_results VALUES(?,?,0,0,0,1)", (job_id, canonical(metadata)))
        expected, digest, batch = 0, hashlib.sha256(), []
        for ordinal, piece in enumerate(pieces):
            if piece["start"] != expected or piece["end"]-piece["start"] != len(piece["text"]):
                raise AppError("integrity_failed")
            batch.append((ordinal*15, piece))
            expected = piece["end"]
            digest.update(piece["text"].encode("utf-8"))
            if len(batch) == 32:
                self._prepare_batch(job_id, batch)
                batch = []
        if batch:
            self._prepare_batch(job_id, batch)
        if not expected:
            raise AppError("bad_parameter", details={"reason": "empty_model_input"})
        metadata = metadata | {"selection_hash": digest.hexdigest(), "total_chars": expected}
        with opened(self.path) as connection, transaction(connection):
            connection.execute("UPDATE model_results SET metadata_json=?,prepared=1,chars=? WHERE job_id=?",
                (canonical(metadata), expected, job_id))

    def _prepare_batch(self, job_id, batch):
        with opened(self.path) as connection, transaction(connection):
            for part_no, piece in batch:
                self._insert(connection, job_id, part_no, None, piece["start"], piece["text"])

    @staticmethod
    def _insert(connection, job_id, part_no, parent_no, start, text):
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        connection.execute("INSERT INTO model_segments VALUES(?,?,?,?,?,?,?,'queued',NULL,NULL,'{}',NULL)",
            (job_id, part_no, parent_no, start, start+len(text), text, sha))

    def metadata(self, job_id):
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM model_results WHERE job_id=? AND prepared=1", (job_id,)).fetchone()
            if not row:
                raise AppError("not_found")
            return json.loads(row["metadata_json"]) | {"job_id": job_id, "revision": row["revision"],
                "completeness": "complete" if row["complete"] else "incomplete"}

    def rows(self, job_id, *, after=-1, limit=100, roots=False):
        with opened(self.path, readonly=True) as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM model_segments WHERE job_id=? AND part_no>?"+
                (" AND parent_no IS NULL" if roots else "")+" ORDER BY part_no LIMIT ?", (job_id, after, limit))]

    def segment(self, job_id, part_no):
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM model_segments WHERE job_id=? AND part_no=?", (job_id, part_no)).fetchone()
            if not row:
                raise AppError("not_found")
            return dict(row)

    def finish_part(self, job_id, part_no, result=None, *, error=None, split=False):
        with opened(self.path) as connection, transaction(connection):
            row = connection.execute("SELECT * FROM model_segments WHERE job_id=? AND part_no=?", (job_id, part_no)).fetchone()
            if row is None:
                raise AppError("not_found")
            text = result["text"] if result else None
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else None
            state = "split" if split else "failed" if error else "succeeded"
            connection.execute("UPDATE model_segments SET state=?,output_text=?,output_hash=?,usage_json=?,error_json=? WHERE job_id=? AND part_no=?",
                (state, text, sha, canonical(result.get("usage", {}) if result else {}), canonical(error), job_id, part_no))
            if split:
                root, node = divmod(part_no, 15)
                midpoint = len(row["input_text"])//2
                self._insert(connection, job_id, root*15+2*node+1, part_no, row["start"], row["input_text"][:midpoint])
                self._insert(connection, job_id, root*15+2*node+2, part_no, row["start"]+midpoint, row["input_text"][midpoint:])
            reference = {"job_id": job_id, "part_no": part_no, "sha256": sha, "split": split}
            connection.execute("UPDATE job_parts SET state=?,result_ref_json=?,updated_at=? WHERE job_id=? AND part_no=?",
                ("failed" if error else "succeeded", canonical(reference), self.artifacts.clock_us(), job_id, part_no))
            connection.execute("UPDATE model_results SET revision=revision+1 WHERE job_id=?", (job_id,))

    def complete(self, job_id):
        with opened(self.path) as connection, transaction(connection):
            expected = 0
            for row in connection.execute("SELECT start,end,state FROM model_segments WHERE job_id=? AND state!='split' ORDER BY start", (job_id,)):
                if row["start"] != expected or row["state"] != "succeeded":
                    raise AppError("integrity_failed", details={"reason": "model_incomplete_coverage"})
                expected = row["end"]
            target = connection.execute("SELECT chars FROM model_results WHERE job_id=?", (job_id,)).fetchone()
            if target is None or expected != target[0]:
                raise AppError("integrity_failed")
            connection.execute("UPDATE model_results SET complete=1,revision=revision+1 WHERE job_id=?", (job_id,))
        return {"kind": "model_result", "job_id": job_id, "read_link": f"/api/ui/model/results/{job_id}"}

    def content(self, job_id, part_no, sha, offset, length):
        # SQLite length()/substr() stop at NUL. Model output is bounded to 4MiB;
        # Python slicing preserves NUL and Unicode scalar positions correctly.
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("SELECT output_hash,output_text FROM model_segments WHERE job_id=? AND part_no=?",
                (job_id, part_no)).fetchone()
        if row is None or row[0] is None:
            raise AppError("not_found")
        if row[0] != sha:
            raise AppError("revision_conflict")
        total = len(row[1])
        if not 0 <= offset <= total:
            raise AppError("range_invalid")
        text = row[1][offset:offset+length+1]
        text = page_text(text, length, complete=offset+len(text) == total)
        end = offset+len(text)
        return {"text": text, "offset_chars": offset, "length_chars": len(text), "total_chars": total,
            "sha256": sha, "next_offset_chars": end if end < total else None}

    def outlines(self, job_id):
        with opened(self.path, readonly=True) as connection:
            connection.execute("BEGIN")
            for row in connection.execute("""SELECT part_no,parent_no,start,end,state,input_hash,output_hash,usage_json,error_json
              FROM model_segments WHERE job_id=? ORDER BY start,part_no""", (job_id,)):
                yield {key: row[key] for key in ("part_no", "parent_no", "start", "end", "state", "input_hash", "output_hash")} | {
                    "usage": json.loads(row["usage_json"]), "error": json.loads(row["error_json"]) if row["error_json"] else None}

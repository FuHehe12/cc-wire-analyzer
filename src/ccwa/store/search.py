# feature_ids: TOOL-07, REC-04
"""Versioned content occurrences and SQLite FTS5 trigram candidate filtering."""
import json
from collections import OrderedDict

from ccwa.core.errors import AppError
from ccwa.store.db import opened, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS search_documents(document_id INTEGER PRIMARY KEY,generation_id TEXT NOT NULL,
 content_hash TEXT NOT NULL,chunk_no INTEGER NOT NULL,text TEXT NOT NULL,original_start_char INTEGER NOT NULL,
 overlap_chars INTEGER NOT NULL,UNIQUE(generation_id,content_hash,chunk_no));
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(text,content='search_documents',content_rowid='document_id',tokenize='trigram');
CREATE TABLE IF NOT EXISTS search_occurrences(generation_id TEXT NOT NULL,step_id TEXT NOT NULL,part_id TEXT NOT NULL,
 field TEXT NOT NULL,read_ref TEXT NOT NULL,content_hash TEXT NOT NULL,zone TEXT NOT NULL,
 valid_from_revision INTEGER NOT NULL,valid_to_revision INTEGER,
 PRIMARY KEY(generation_id,step_id,part_id,field,valid_from_revision)) WITHOUT ROWID;
"""


class SearchIndex:
    def __init__(self, derived):
        self.derived = derived
        self.plans = OrderedDict()

    def initialize(self, day):
        with opened(self.derived._path(day)) as connection:
            connection.executescript(SCHEMA)

    def publish(self, day, generation_ref, step_id, occurrences):
        return self.publish_many(day, generation_ref, [(step_id, occurrences)])

    def publish_many(self, day, generation_ref, rows):
        self.initialize(day)
        with opened(self.derived._path(day)) as connection, transaction(connection):
            # Only remember confirmed documents within this transaction. Every
            # occurrence still gets its own version, including repeated turns.
            indexed = OrderedDict()
            for step_id, occurrences in rows:
                self._publish(connection, generation_ref, step_id, occurrences, indexed)

    @staticmethod
    def _publish(connection, generation_ref, step_id, occurrences, indexed):
        generation, revision = generation_ref["generation_id"], generation_ref["cache_revision"]
        connection.execute("UPDATE search_occurrences SET valid_to_revision=? WHERE generation_id=? AND step_id=? AND valid_to_revision IS NULL",
                           (revision, generation, step_id))
        for item in occurrences:
            ref, zone = item["ref"], item["zone"]
            digest = ref["content_hash"]
            present = digest in indexed or connection.execute(
                "SELECT 1 FROM search_documents WHERE generation_id=? AND content_hash=? LIMIT 1",
                (generation, digest)).fetchone()
            if not present:
                tail, position, number = "", 0, 0
                for row in connection.execute("SELECT data FROM content_chunks WHERE generation_id=? AND read_ref=? ORDER BY chunk_no", (generation, ref["read_ref"])):
                    text = row[0].decode("utf-8")
                    for start in range(0, len(text), 4096):
                        piece = text[start:start+4096]
                        combined = tail+piece
                        cursor = connection.execute("INSERT INTO search_documents(generation_id,content_hash,chunk_no,text,original_start_char,overlap_chars) VALUES(?,?,?,?,?,?)",
                            (generation, ref["content_hash"], number, combined.casefold(), position-len(tail), len(tail)))
                        connection.execute("INSERT INTO search_fts(rowid,text) VALUES(?,?)", (cursor.lastrowid, combined.casefold()))
                        tail, position, number = combined[-2:], position+len(piece), number+1
                present = number > 0
            if present and digest not in indexed:
                indexed[digest] = True
                if len(indexed) > 1024:
                    indexed.popitem(last=False)
            connection.execute("INSERT INTO search_occurrences VALUES(?,?,?,?,?,?,?,?,NULL)",
                (generation, step_id, ref["part_id"], ref["field"], ref["read_ref"], ref["content_hash"], zone, revision))

    def indexed_parts(self, day, generation_ref, *, step_id, zones=()):
        """Count indexed occurrences in the frozen scope, independent of hits."""
        self.derived.require_capability(day, "search", generation_ref)
        generation, revision = generation_ref["generation_id"], generation_ref["cache_revision"]
        with self.derived._read_connection(day) as connection:
            rows = connection.execute("""SELECT zone,count(*) FROM search_occurrences
                WHERE generation_id=? AND step_id=? AND valid_from_revision<=?
                AND (valid_to_revision IS NULL OR valid_to_revision>?) GROUP BY zone""",
                (generation, step_id, revision, revision))
            return sum(count for zone, count in rows if not zones or any(
                zone == wanted or zone.startswith(wanted+".") for wanted in zones))

    def candidates(self, day, generation_ref, needles, *, step_id, zones=()):
        self.derived.require_capability(day, "search", generation_ref)
        generation, revision = generation_ref["generation_id"], generation_ref["cache_revision"]
        with self.derived._read_connection(day) as connection:
            trigrams = list(dict.fromkeys(term.casefold()[offset:offset+3] for term in needles for offset in range(max(0, len(term.casefold())-2))))
            key = (day, generation, revision, tuple(trigrams))
            if key not in self.plans:
                rarest, count = None, None
                for trigram in trigrams:
                    expression = '"'+trigram.replace('"', '""')+'"'
                    amount = connection.execute("SELECT count(*) FROM search_fts JOIN search_documents ON document_id=search_fts.rowid WHERE search_fts MATCH ? AND generation_id=?", (expression, generation)).fetchone()[0]
                    if count is None or amount < count:
                        rarest, count = expression, amount
                    if count == 0:
                        break
                self.plans[key] = rarest
                if len(self.plans) > 8:
                    self.plans.popitem(last=False)
            self.plans.move_to_end(key)
            rarest = self.plans[key]
            clauses, values = "", []
            if rarest is not None:
                clauses = """AND content_hash IN (SELECT content_hash FROM search_fts
                    JOIN search_documents ON document_id=search_fts.rowid
                    WHERE search_fts MATCH ? AND generation_id=?)"""
                values = [rarest, generation]
            # SQLite intersects candidates once, rather than rerunning the same
            # full FTS match separately for every accumulated message part.
            candidates = connection.execute("""SELECT * FROM search_occurrences WHERE generation_id=? AND step_id=?
                AND valid_from_revision<=? AND (valid_to_revision IS NULL OR valid_to_revision>?) """+clauses+
                " ORDER BY part_id,field", (generation, step_id, revision, revision, *values))
            for item in candidates:
                if zones and not any(item["zone"] == zone or item["zone"].startswith(zone+".") for zone in zones):
                    continue
                yield dict(item)

    def chunks(self, day, generation_ref, read_ref):
        self.derived.validate_ref(day, generation_ref)
        generation, revision = generation_ref["generation_id"], generation_ref["cache_revision"]
        with self.derived._read_connection(day) as connection:
            metadata = connection.execute("SELECT metadata_json FROM contents WHERE generation_id=? AND read_ref=? AND published_revision<=?", (generation, read_ref, revision)).fetchone()
            if metadata is None:
                raise AppError("not_found")
            for row in connection.execute("SELECT data,sha256 FROM content_chunks WHERE generation_id=? AND read_ref=? ORDER BY chunk_no", (generation, read_ref)):
                import hashlib
                if hashlib.sha256(row[0]).hexdigest() != row[1]:
                    raise AppError("integrity_failed")
                yield row[0].decode("utf-8")

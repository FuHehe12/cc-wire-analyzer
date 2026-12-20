# feature_ids: TOOL-07, REC-04
"""Versioned content occurrences and SQLite FTS5 trigram candidate filtering."""
import json
from collections import Counter, OrderedDict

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
CREATE TABLE IF NOT EXISTS search_steps(generation_id TEXT NOT NULL,step_id TEXT NOT NULL,revision INTEGER NOT NULL,
 zone_counts TEXT NOT NULL,documents TEXT, PRIMARY KEY(generation_id,step_id,revision)) WITHOUT ROWID;
"""

MAX_STEP_DOCUMENTS = 1024
MAX_CANDIDATE_CHUNKS = 64


def candidate_documents(connection, generation, expression, count):
    """Only a complete set of matching document IDs can rule out a step."""
    if expression is None or count > MAX_CANDIDATE_CHUNKS:
        return None
    roots = connection.execute("""SELECT root.document_id FROM search_fts
        JOIN search_documents hit ON hit.document_id=search_fts.rowid
        JOIN search_documents root ON root.generation_id=hit.generation_id
            AND root.content_hash=hit.content_hash AND root.chunk_no=0
        WHERE search_fts MATCH ? AND hit.generation_id=? LIMIT ?""",
        (expression, generation, MAX_CANDIDATE_CHUNKS+1)).fetchall()
    return {row[0] for row in roots} if len(roots) == count else None


class SearchIndex:
    def __init__(self, derived):
        self.derived = derived
        self.plans = OrderedDict()
        self._last_step = None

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
        self.plans.clear()
        self._last_step = None

    @staticmethod
    def _publish(connection, generation_ref, step_id, occurrences, indexed):
        generation, revision = generation_ref["generation_id"], generation_ref["cache_revision"]
        connection.execute("UPDATE search_occurrences SET valid_to_revision=? WHERE generation_id=? AND step_id=? AND valid_to_revision IS NULL",
                           (revision, generation, step_id))
        counts, documents = Counter(), set()
        for item in occurrences:
            ref, zone = item["ref"], item["zone"]
            digest = ref["content_hash"]
            counts[zone] += 1
            # The first chunk identifies the entire document, including matches in later chunks.
            first = indexed.get(digest)
            if first is None:
                row = connection.execute(
                    "SELECT document_id FROM search_documents WHERE generation_id=? AND content_hash=? AND chunk_no=0",
                    (generation, digest)).fetchone()
                first = row[0] if row else None
            if first is None:
                tail, position, number = "", 0, 0
                for row in connection.execute("SELECT data FROM content_chunks WHERE generation_id=? AND read_ref=? ORDER BY chunk_no", (generation, ref["read_ref"])):
                    text = row[0].decode("utf-8")
                    for start in range(0, len(text), 4096):
                        piece = text[start:start+4096]
                        combined = tail+piece
                        cursor = connection.execute("INSERT INTO search_documents(generation_id,content_hash,chunk_no,text,original_start_char,overlap_chars) VALUES(?,?,?,?,?,?)",
                            (generation, ref["content_hash"], number, combined.casefold(), position-len(tail), len(tail)))
                        connection.execute("INSERT INTO search_fts(rowid,text) VALUES(?,?)", (cursor.lastrowid, combined.casefold()))
                        if number == 0:
                            first = cursor.lastrowid
                        tail, position, number = combined[-2:], position+len(piece), number+1
            if first is not None and digest not in indexed:
                indexed[digest] = first
                if len(indexed) > 1024:
                    indexed.popitem(last=False)
            if documents is not None:
                documents.add(first)
                if first is None or len(documents) > MAX_STEP_DOCUMENTS:
                    documents = None
            connection.execute("INSERT INTO search_occurrences VALUES(?,?,?,?,?,?,?,?,NULL)",
                (generation, step_id, ref["part_id"], ref["field"], ref["read_ref"], ref["content_hash"], zone, revision))
        connection.execute("INSERT INTO search_steps VALUES(?,?,?,?,?)", (generation, step_id, revision,
            json.dumps(counts), json.dumps(sorted(documents)) if documents is not None else None))

    def _step(self, connection, day, generation, revision, step_id):
        key = day, generation, revision, step_id
        previous = self._last_step
        if previous is not None and previous[0] == key:
            return previous[1]
        summary = None, None
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='search_steps'").fetchone():
            # An older writer may have replaced this step without updating the summary.
            row = connection.execute("""SELECT zone_counts,documents FROM search_steps
                WHERE generation_id=? AND step_id=? AND revision=(
                    SELECT max(valid_from_revision) FROM entities
                    WHERE generation_id=? AND kind='protocol' AND entity_id=? AND valid_from_revision<=?)""",
                (generation, step_id, generation, step_id, revision)).fetchone()
            if row:
                summary = json.loads(row[0]), json.loads(row[1]) if row[1] is not None else None
        self._last_step = key, summary
        return summary

    def indexed_parts(self, day, generation_ref, *, step_id, zones=()):
        """Count indexed occurrences in the frozen scope, independent of hits."""
        self.derived.require_capability(day, "search", generation_ref)
        generation, revision = generation_ref["generation_id"], generation_ref["cache_revision"]
        with self.derived._read_connection(day) as connection:
            counts, _ = self._step(connection, day, generation, revision, step_id)
            if counts is not None:
                rows = counts.items()
            else:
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
                self.plans[key] = rarest, candidate_documents(connection, generation, rarest, count)
                if len(self.plans) > 8:
                    self.plans.popitem(last=False)
            self.plans.move_to_end(key)
            rarest, documents = self.plans[key]
            if documents is not None:
                _, step_documents = self._step(connection, day, generation, revision, step_id)
                if step_documents is not None and documents.isdisjoint(step_documents):
                    return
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

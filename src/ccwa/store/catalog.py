# feature_ids: REC-01, REC-07, REC-08
"""Local ingestion order and source/day locations, independent of source clocks."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Lock, local
from uuid import uuid4

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, ExchangeKey, parse_uuid
from ccwa.store.db import opened, transaction, integrity, schema_version, now_us
from ccwa.store.query_io import checkpoint_connection

CATALOG_SCHEMA = """
CREATE TABLE meta(id INTEGER PRIMARY KEY CHECK(id=1),local_source_id TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE sources(source_id TEXT PRIMARY KEY,display_name TEXT NOT NULL,host TEXT);
CREATE TABLE days(source_id TEXT REFERENCES sources,day TEXT,storage_class TEXT NOT NULL,
 state TEXT NOT NULL,raw_schema INTEGER NOT NULL,last_accessed_at INTEGER NOT NULL,raw_sha256 TEXT,
 PRIMARY KEY(source_id,day));
CREATE TABLE ingest_receipts(ingest_seq INTEGER PRIMARY KEY AUTOINCREMENT,source_id TEXT NOT NULL,
 exchange_id TEXT NOT NULL,day TEXT NOT NULL,state TEXT NOT NULL,ready_catalog_revision INTEGER);
CREATE UNIQUE INDEX live_receipt_identity ON ingest_receipts(source_id,exchange_id) WHERE state IN ('pending','ready');
CREATE TABLE exchange_locations(source_id TEXT,exchange_id TEXT,day TEXT NOT NULL,ingest_seq INTEGER NOT NULL UNIQUE,
 PRIMARY KEY(source_id,exchange_id),FOREIGN KEY(source_id,day) REFERENCES days);
CREATE TABLE maintenance_intents(intent_id TEXT PRIMARY KEY,job_id TEXT NOT NULL UNIQUE,
 principal_scope TEXT NOT NULL,operation TEXT NOT NULL,idempotency_key TEXT NOT NULL,state TEXT NOT NULL,
 expected_catalog_revision INTEGER NOT NULL,manifest_json TEXT NOT NULL,created_at INTEGER NOT NULL,error TEXT,
 UNIQUE(principal_scope,operation,idempotency_key));
CREATE TABLE maintenance_items(intent_id TEXT REFERENCES maintenance_intents,item_no INTEGER,source_id TEXT NOT NULL,
 day TEXT NOT NULL,original_path TEXT NOT NULL,staging_path TEXT NOT NULL,expected_sha256 TEXT NOT NULL,state TEXT NOT NULL,
 PRIMARY KEY(intent_id,item_no));
CREATE TABLE imported_bundles(bundle_id TEXT PRIMARY KEY,manifest_digest TEXT NOT NULL);
PRAGMA user_version=1;
"""


class Catalog:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / "catalog.sqlite"
        self.source_id = None
        # Serialize derived root switches and disposal without locking out
        # the independent raw writer while a large search index is removed.
        self.generation_lock = Lock()
        self._receipts = local()
        self._locations = local()

    def start(self, source_id=None) -> str:
        exists = self.path.exists()
        with opened(self.path) as connection:
            if not exists:
                connection.executescript(CATALOG_SCHEMA)
                source = str(parse_uuid(source_id)) if source_id else str(uuid4())
                with transaction(connection):
                    connection.execute("INSERT INTO meta VALUES(1,?,0)", (source,))
                    connection.execute("INSERT INTO sources VALUES(?,?,NULL)", (source, "local"))
            schema_version(connection)
            integrity(connection)
            source = connection.execute("SELECT local_source_id FROM meta WHERE id=1").fetchone()[0]
            if source_id and source != str(parse_uuid(source_id)):
                raise AppError("source_day_conflict", details={"reason": "local_source_identity"})
        self.source_id = source
        return source

    @contextmanager
    def receipt_batch(self):
        """Reuse one connection on the writer thread, never one transaction."""
        if hasattr(self._receipts, "writer"):
            yield
            return
        with opened(self.path) as connection:
            self._receipts.writer = connection
            try:
                yield
            finally:
                del self._receipts.writer

    def _receipt_db(self, *, readonly=False):
        writer = getattr(self._receipts, "writer", None)
        return nullcontext(writer) if writer is not None else opened(self.path, readonly=readonly)

    @property
    def revision(self) -> int:
        with self._receipt_db(readonly=True) as connection:
            return connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]

    @staticmethod
    def bump(connection) -> int:
        connection.execute("UPDATE meta SET revision=revision+1 WHERE id=1")
        return connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]

    def reserve(self, key: ExchangeKey, day: str) -> int:
        with self._receipt_db() as connection, transaction(connection):
            day_row = connection.execute("SELECT storage_class,state FROM days WHERE source_id=? AND day=?",
                                         (str(key.source_id), day)).fetchone()
            if day_row and tuple(day_row) != ("local", "ready"):
                raise AppError("day_busy")
            row = connection.execute("SELECT ingest_seq,state FROM ingest_receipts WHERE source_id=? AND exchange_id=? ORDER BY ingest_seq DESC LIMIT 1",
                                     (str(key.source_id), str(key.exchange_id))).fetchone()
            if row:
                if row["state"] in {"aborted", "deleted"}:
                    raise AppError("integrity_failed", details={"reason": "aborted_identity_reuse"})
                return row["ingest_seq"]
            connection.execute("INSERT OR IGNORE INTO days VALUES(?,?, 'local','ready',1,?,NULL)",
                               (str(key.source_id), day, now_us()))
            result = connection.execute("INSERT INTO ingest_receipts(source_id,exchange_id,day,state) VALUES(?,?,?,'pending')",
                                        (str(key.source_id), str(key.exchange_id), day))
            return result.lastrowid

    def recovery_state(self, key: ExchangeKey, day: str) -> str:
        """Check durable deletion before a failed writer opens any fact file."""
        with opened(self.path, readonly=True) as connection:
            receipt = connection.execute("SELECT state FROM ingest_receipts WHERE source_id=? AND exchange_id=? ORDER BY ingest_seq DESC LIMIT 1",
                (str(key.source_id), str(key.exchange_id))).fetchone()
            if receipt and receipt[0] in {"deleted", "aborted"}:
                return "deleted"
            row = connection.execute("SELECT storage_class,state FROM days WHERE source_id=? AND day=?",
                (str(key.source_id), day)).fetchone()
            return "writable" if row is None or tuple(row) == ("local", "ready") else "busy"

    def confirm(self, key: ExchangeKey) -> int:
        with self._receipt_db() as connection, transaction(connection):
            row = connection.execute("SELECT * FROM ingest_receipts WHERE source_id=? AND exchange_id=? ORDER BY ingest_seq DESC LIMIT 1",
                                     (str(key.source_id), str(key.exchange_id))).fetchone()
            if row is None or row["state"] == "aborted":
                raise AppError("integrity_failed", details={"reason": "missing_reservation"})
            if row["state"] == "ready":
                return row["ready_catalog_revision"]
            revision = self.bump(connection)
            connection.execute("UPDATE ingest_receipts SET state='ready',ready_catalog_revision=? WHERE ingest_seq=?",
                               (revision, row["ingest_seq"]))
            connection.execute("INSERT INTO exchange_locations VALUES(?,?,?,?)",
                               (row["source_id"], row["exchange_id"], row["day"], row["ingest_seq"]))
            return revision

    @contextmanager
    def location_reader(self):
        """Reuse a read-only handle, without pinning rows or sharing the receipt writer."""
        current = getattr(self._locations, "reader", None)
        if current is not None:
            yield current
            return
        with checkpoint_connection(self.path, readonly=True) as connection:
            self._locations.reader = connection
            try:
                yield connection
            finally:
                del self._locations.reader

    def path_for(self, ref: DayRef) -> Path:
        with self.location_reader() as connection:
            row = connection.execute("SELECT storage_class,state FROM days WHERE source_id=? AND day=?",
                                     (str(ref.source_id), ref.day.isoformat())).fetchone()
        if row is None:
            raise AppError("not_found")
        if row["state"] != "ready":
            raise AppError("day_busy")
        if row["storage_class"] == "local":
            return self.root / "local" / ref.day.isoformat() / "raw.sqlite"
        return self.root / "imports" / str(ref.source_id) / ref.day.isoformat() / "raw.sqlite"

    def locate(self, key: ExchangeKey) -> tuple[DayRef, int]:
        with self.location_reader() as connection:
            row = connection.execute("SELECT day,ingest_seq FROM exchange_locations WHERE source_id=? AND exchange_id=?",
                                     (str(key.source_id), str(key.exchange_id))).fetchone()
        if row is None:
            raise AppError("not_found")
        return DayRef(key.source_id, row["day"]), row["ingest_seq"]

    def list_locations(self, *, limit=100, before_ingest_seq=None, catalog_revision=None, resolved_days=None,
                       client_session_id=None, membership_revision=None, thread_id=None, include_descendants=False,
                       connection=None):
        revision = self.revision if catalog_revision is None else catalog_revision
        from ccwa.store.db import canonical
        day_filter = ""
        values = [revision, before_ingest_seq or 2**63-1]
        if resolved_days is not None:
            day_filter = """ AND EXISTS(SELECT 1 FROM json_each(?) d WHERE json_extract(d.value,'$.source_id')=r.source_id
              AND json_extract(d.value,'$.day')=r.day)"""
            values.append(canonical(resolved_days))
        if client_session_id is not None:
            # Positive lookup still includes unpublished facts: missing parse
            # cannot prove exclusion, and the query must report that gap.
            day_filter += """ AND (EXISTS(SELECT 1 FROM session_members m JOIN client_session_members c
                ON c.source_id=m.source_id AND c.exchange_id=m.exchange_id AND c.revision=m.valid_from_catalog_revision
                WHERE m.source_id=r.source_id AND m.exchange_id=r.exchange_id AND c.client_session_id=?
                AND m.valid_from_catalog_revision<=? AND (m.valid_to_catalog_revision IS NULL OR m.valid_to_catalog_revision>?))
                OR NOT EXISTS(SELECT 1 FROM session_members m WHERE m.source_id=r.source_id AND m.exchange_id=r.exchange_id
                AND m.valid_from_catalog_revision<=? AND (m.valid_to_catalog_revision IS NULL OR m.valid_to_catalog_revision>?)))"""
            values.extend([client_session_id, *([membership_revision]*4)])
        if thread_id is not None:
            from ccwa.store.thread_index import predicate_sql
            predicate, arguments = predicate_sql(thread_id, include_descendants, membership_revision)
            day_filter += predicate
            values.extend(arguments)
        values.append(limit)
        with (opened(self.path, readonly=True) if connection is None else nullcontext(connection)) as reader:
            rows = reader.execute("""SELECT r.* FROM ingest_receipts r JOIN exchange_locations e
              ON r.source_id=e.source_id AND r.exchange_id=e.exchange_id
              WHERE r.state='ready' AND r.ready_catalog_revision<=? AND r.ingest_seq<?"""+day_filter+
              " ORDER BY r.ingest_seq DESC LIMIT ?", values).fetchall()
        return [dict(row) for row in rows]

    def thread_ids_for_steps(self, step_ids):
        from ccwa.store.thread_index import for_steps
        return for_steps(self, step_ids)

    def thread_lookup_complete(self, step_ids):
        from ccwa.store.thread_index import complete_for_steps
        return complete_for_steps(self, step_ids)

    def days(self):
        with opened(self.path, readonly=True) as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM days ORDER BY source_id,day")]

    def visible_watermark(self, key, context):
        with opened(self.path, readonly=True) as connection:
            row = connection.execute("""SELECT day FROM ingest_receipts WHERE source_id=? AND exchange_id=?
              AND state='ready' AND ready_catalog_revision<=?""",
              (str(key.source_id), str(key.exchange_id), context["catalog_revision"])).fetchone()
        days = {(item["source_id"], item["day"]) for item in context["resolved_days"]}
        if row is None or (str(key.source_id), row[0]) not in days:
            raise AppError("not_found")
        for item in context["commit_seq"]:
            if item["source_id"] == str(key.source_id) and item["day"] == row[0]:
                return item["commit_seq"]
        raise AppError("bad_parameter", details={"reason": "missing_snapshot_watermark"})

    def recover_pending(self) -> None:
        with opened(self.path, readonly=True) as connection:
            rows = connection.execute("SELECT * FROM ingest_receipts WHERE state='pending' ORDER BY ingest_seq").fetchall()
        for row in rows:
            key = ExchangeKey(row["source_id"], row["exchange_id"])
            if self.recovery_state(key, row["day"]) != "writable":
                continue
            path = self.path_for(DayRef(key.source_id, row["day"]))
            exists = False
            if path.exists():
                with opened(path, readonly=True) as raw:
                    schema_version(raw)
                    exists = raw.execute("SELECT 1 FROM exchanges WHERE exchange_id=?",
                                         (row["exchange_id"],)).fetchone() is not None
            if exists:
                self.confirm(key)
            else:
                with opened(self.path) as connection, transaction(connection):
                    connection.execute("UPDATE ingest_receipts SET state='aborted' WHERE ingest_seq=?", (row["ingest_seq"],))

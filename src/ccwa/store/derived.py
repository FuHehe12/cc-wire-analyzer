# feature_ids: PRO-01, PRO-02, SEQ-01, REC-04, REC-06
"""Rebuildable generations with immutable entity revision intervals."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import DayRef
from ccwa.store.db import opened, transaction, canonical, now_us, schema_version
from ccwa.store import entity_codec

DERIVED_SCHEMA = """
CREATE TABLE generations(generation_id TEXT PRIMARY KEY,versions_json TEXT NOT NULL,capabilities_json TEXT NOT NULL,
 raw_watermark TEXT NOT NULL,state TEXT NOT NULL,created_at INTEGER NOT NULL,published_at INTEGER,cache_revision INTEGER NOT NULL);
CREATE TABLE revisions(generation_id TEXT REFERENCES generations,cache_revision INTEGER,raw_watermarks_json TEXT NOT NULL,
 created_at INTEGER NOT NULL,PRIMARY KEY(generation_id,cache_revision));
CREATE TABLE entities(generation_id TEXT REFERENCES generations,kind TEXT,entity_id TEXT,valid_from_revision INTEGER,
 valid_to_revision INTEGER,payload_json BLOB NOT NULL,payload_codec TEXT NOT NULL DEFAULT 'json',compact_json TEXT,
 PRIMARY KEY(generation_id,kind,entity_id,valid_from_revision));
CREATE UNIQUE INDEX current_entity ON entities(generation_id,kind,entity_id) WHERE valid_to_revision IS NULL;
CREATE TABLE contents(generation_id TEXT REFERENCES generations,read_ref TEXT,metadata_json TEXT NOT NULL,
 published_revision INTEGER,PRIMARY KEY(generation_id,read_ref)) WITHOUT ROWID;
CREATE TABLE content_chunks(generation_id TEXT,read_ref TEXT,chunk_no INTEGER,char_offset INTEGER NOT NULL,
 char_length INTEGER NOT NULL,byte_offset INTEGER NOT NULL,data BLOB NOT NULL,sha256 TEXT NOT NULL,
 PRIMARY KEY(generation_id,read_ref,chunk_no),FOREIGN KEY(generation_id,read_ref) REFERENCES contents) WITHOUT ROWID;
PRAGMA user_version=2;
"""

PUBLICATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS generation_roots(source_id TEXT,day TEXT,generation_ref_json TEXT NOT NULL,
 catalog_revision INTEGER NOT NULL,PRIMARY KEY(source_id,day));
CREATE TABLE IF NOT EXISTS session_members(session_id TEXT,source_id TEXT,exchange_id TEXT,valid_from_catalog_revision INTEGER,
 valid_to_catalog_revision INTEGER,day TEXT NOT NULL,generation_id TEXT NOT NULL,cache_revision INTEGER NOT NULL,
 started_utc_us INTEGER NOT NULL,membership_state TEXT NOT NULL,
 PRIMARY KEY(session_id,source_id,exchange_id,valid_from_catalog_revision));
CREATE INDEX IF NOT EXISTS members_session_revision ON session_members(session_id,valid_from_catalog_revision,valid_to_catalog_revision);
CREATE INDEX IF NOT EXISTS members_exchange ON session_members(source_id,exchange_id);
CREATE TABLE IF NOT EXISTS client_session_lookup_meta(version INTEGER NOT NULL);
INSERT INTO client_session_lookup_meta SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM client_session_lookup_meta);
CREATE TABLE IF NOT EXISTS client_session_members(source_id TEXT,exchange_id TEXT,revision INTEGER,client_session_id TEXT,
 PRIMARY KEY(source_id,exchange_id,revision));
CREATE INDEX IF NOT EXISTS client_session_lookup ON client_session_members(client_session_id,revision,source_id,exchange_id);
CREATE TABLE IF NOT EXISTS client_session_publications(revision INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS timeline_publications(publication_id TEXT PRIMARY KEY,catalog_revision INTEGER NOT NULL UNIQUE,
 source_id TEXT,generation_refs_json TEXT NOT NULL,member_digest TEXT NOT NULL,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS query_snapshots(snapshot_id TEXT PRIMARY KEY,context_json TEXT NOT NULL,created_at INTEGER NOT NULL,
 expires_at INTEGER NOT NULL,last_used_at INTEGER NOT NULL,invalidated INTEGER NOT NULL DEFAULT 0);
"""


class DerivedStore:
    def __init__(self, catalog, artifacts, *, clock_us=None):
        self._io = threading.local()
        self.catalog = catalog
        self.artifacts = artifacts
        self.clock_us = clock_us or now_us
        from ccwa.store.cache_policy import CachePolicy
        self.cache = CachePolicy(self)
        self.before_freeze = None
        self._snapshot_lock = threading.Lock()
        self._snapshot_stats = {"expired_snapshot_reads": 0, "expired_snapshots_removed": 0}

    def snapshot_health(self):
        with self._snapshot_lock:
            return dict(self._snapshot_stats)

    def _count_expired(self, *, reads=0, removed=0):
        with self._snapshot_lock:
            self._snapshot_stats["expired_snapshot_reads"] += reads
            self._snapshot_stats["expired_snapshots_removed"] += removed

    def start(self):
        with opened(self.catalog.path) as connection:
            schema_version(connection)
            if connection.execute("SELECT 1 FROM sqlite_master WHERE name='client_session_lookup_meta'").fetchone():
                if connection.execute("SELECT version FROM client_session_lookup_meta").fetchone()[0] != 1:
                    raise AppError("source_unavailable", details={"reason": "client_session_lookup_schema"})
            connection.executescript(PUBLICATION_SCHEMA)
            from ccwa.store.thread_index import start
            start(connection)
        self.cache.start()
        return self

    def _path(self, ref):
        return self.catalog.path_for(ref).with_name("derived.sqlite")

    def create_generation(self, day: DayRef, versions, capabilities=("protocol",)):
        capabilities = sorted(set(capabilities))
        if not capabilities or set(capabilities)-{"protocol", "timeline", "search"} or "protocol" not in capabilities:
            raise bad_parameter("capabilities", "invalid_capabilities")
        if not isinstance(versions, dict) or not all(key in versions for key in ("schema", "parser", "dialect", "known_set")):
            raise bad_parameter("versions", "missing_fingerprint")
        for capability in ("timeline", "search"):
            if capability in capabilities and not versions.get(capability):
                raise bad_parameter("versions", "missing_capability_version")
        path = self._path(day)
        exists = path.exists()
        generation = str(uuid4())
        with opened(path) as connection:
            if not exists:
                connection.executescript(DERIVED_SCHEMA)
            entity_codec.schema(connection, upgrade=True)
            with transaction(connection):
                states = {name: {"enabled": name in capabilities, "state": "building" if name in capabilities else "not_enabled",
                                 "version": versions.get("parser" if name == "protocol" else name)} for name in ("protocol", "timeline", "search")}
                connection.execute("INSERT INTO generations VALUES(?,?,?,'[]','building',?,NULL,0)",
                                   (generation, canonical(versions), canonical(states), self.clock_us()))
        return generation

    def _validate_vector(self, watermarks):
        if not isinstance(watermarks, list) or not watermarks:
            raise bad_parameter("raw_watermarks", "nonempty_vector_required")
        normalized, keys = [], set()
        for item in watermarks:
            ref = DayRef(item["source_id"], item["day"])
            key = (str(ref.source_id), ref.day.isoformat())
            value = item["commit_seq"]
            if key in keys or type(value) is not int or value < 0:
                raise bad_parameter("raw_watermarks", "invalid_vector")
            with opened(self.catalog.path_for(ref), readonly=True) as raw:
                actual = raw.execute("SELECT COALESCE(MAX(commit_seq),0) FROM commits").fetchone()[0]
                if value > actual:
                    raise AppError("revision_conflict", details={"reason": "uncommitted_raw_watermark"})
            keys.add(key)
            normalized.append({"source_id": key[0], "day": key[1], "commit_seq": value})
        return sorted(normalized, key=lambda row: (row["source_id"], row["day"]))

    @staticmethod
    def _encode_batch(entities):
        prepared, payloads, seen = [], [], set()
        for item in entities:
            kind, entity_id = item["kind"], item["id"]
            if any(not isinstance(value, str) or not value or len(value) > 512 for value in (kind, entity_id)) or (kind, entity_id) in seen:
                raise bad_parameter("entities", "duplicate_or_invalid_entity")
            seen.add((kind, entity_id))
            payload, codec = entity_codec.encode(item["data"])
            projection = {"protocol": entity_codec.protocol_summary, "timeline": entity_codec.timeline_summary}.get(kind)
            compact = canonical(projection(item["data"])) if projection else None
            prepared.append((kind, entity_id, payload, codec, compact))
            payloads.append(item["data"])
        return prepared, payloads

    def verify_contents(self, day, root, references, check):
        from ccwa.store.content import verify_content
        self.validate_ref(day, root)
        with self._read_connection(day) as db:
            for ref in references:
                verify_content(db, root, ref, check)

    def at_head(self, day, root):
        """A private revision after the published root may have an incomplete search index."""
        self.validate_ref(day, root)
        with self._read_connection(day) as db:
            return db.execute("""SELECT 1 FROM generations WHERE generation_id=?
                AND cache_revision=? AND state='ready'""",
                (root["generation_id"], root["cache_revision"])).fetchone() is not None

    def can_revise_timeline(self, day, root, watermarks):
        current = {(v["source_id"], v["day"]): v["commit_seq"] for v in watermarks}
        if any(current.get((v["source_id"], v["day"]), -1) < v["commit_seq"] for v in root["raw_watermarks"]):
            return False
        if not self.at_head(day, root):
            return False
        # Compact by rebuilding when closed intervals outnumber two live copies.
        with self._read_connection(day) as db:
            closed, live = db.execute("""SELECT count(valid_to_revision),count(*)-count(valid_to_revision)
                FROM entities WHERE generation_id=? AND kind='timeline'""", (root["generation_id"],)).fetchone()
        return closed < 2*max(live, 1)

    def can_extend_protocol(self, day, root):
        self.validate_ref(day, root)
        with self._read_connection(day) as db:
            row = db.execute("SELECT cache_revision, capabilities_json, versions_json FROM generations WHERE generation_id=?",
                (root["generation_id"],)).fetchone()
        return (row is not None and row[0] == root["cache_revision"]
                and "timeline" not in json.loads(row[2]) and not json.loads(row[1])["timeline"]["enabled"])

    def extend_protocol(self, day, root, version, watermarks, batches, *, replace=False, expected_active=None):
        """Stage a complete timeline, preserving every older published revision."""
        self.validate_ref(day, root)
        active = self.get_generation(day)
        if replace:
            valid = active is not None and active["generation_id"] == root["generation_id"]
        else:
            valid = active == expected_active and (not active or active["generation_id"] != root["generation_id"])
        if not version or not valid:
            raise AppError("revision_conflict")
        prepared = (self._encode_batch(batch) for batch in batches)
        return self._publish(day, root["generation_id"], prepared, watermarks, root["cache_revision"],
            activate=False, timeline_version=version, replace=replace)

    def publish_revision(self, day, generation_id, *, entities, raw_watermarks, expected_revision=None, activate=True):
        return self._publish(day, generation_id, self._encode_batch(entities),
            raw_watermarks, expected_revision, activate)

    def _publish(self, day, generation_id, batches, raw_watermarks, expected_revision, activate, timeline_version=None, replace=False):
        vector = self._validate_vector(raw_watermarks)
        if not any(item["source_id"] == str(day.source_id) and item["day"] == day.day.isoformat() for item in vector):
            raise bad_parameter("raw_watermarks", "own_day_required")
        with opened(self._path(day)) as connection:
            entity_codec.schema(connection, upgrade=True)
        from ccwa.store.derived_io import revision_writer
        staged = batches if timeline_version is not None else None
        with opened(self._path(day)) as connection, revision_writer(connection, generation_id, expected_revision, staged):
            row = connection.execute("SELECT * FROM generations WHERE generation_id=?", (generation_id,)).fetchone()
            if row is None or row["state"] in ("failed", "retired"):
                raise AppError("source_unavailable", details={"reason": "generation_unavailable"})
            if expected_revision is not None and row["cache_revision"] != expected_revision:
                raise AppError("revision_conflict")
            previous = {(item["source_id"], item["day"]): item["commit_seq"] for item in json.loads(row["raw_watermark"])}
            current = {(item["source_id"], item["day"]): item["commit_seq"] for item in vector}
            if any(current.get(key, -1) < value for key, value in previous.items()):
                raise bad_parameter("raw_watermarks", "watermark_regression")
            revision = row["cache_revision"]+1
            from ccwa.store.content import publish_content_refs
            states = json.loads(row["capabilities_json"])
            if timeline_version is not None:
                versions = json.loads(row["versions_json"])
                if replace:
                    if not states["timeline"]["enabled"] or versions.get("timeline") != timeline_version:
                        raise AppError("revision_conflict")
                    from ccwa.store.derived_io import replace_timeline
                    replace_timeline(connection, generation_id, revision)
                elif states["timeline"]["enabled"] or "timeline" in versions:
                    raise AppError("revision_conflict")
                connection.execute("""INSERT INTO entities
                    SELECT ?, 'timeline', entity_id, ?, NULL, payload, codec, compact FROM initial_timeline""",
                    (generation_id, revision))
            else:
                prepared, payloads = batches
                publish_content_refs(connection, generation_id, revision, payloads)
                for kind, entity_id, payload, codec, compact in prepared:
                    connection.execute("UPDATE entities SET valid_to_revision=? WHERE generation_id=? AND kind=? AND entity_id=? AND valid_to_revision IS NULL",
                                       (revision, generation_id, kind, entity_id))
                    connection.execute("INSERT INTO entities VALUES(?,?,?,?,NULL,?,?,?)", (generation_id, kind, entity_id, revision, payload, codec, compact))
            connection.execute("INSERT INTO revisions VALUES(?,?,?,?)", (generation_id, revision, canonical(vector), self.clock_us()))
            if timeline_version is not None:
                missing = connection.execute("""SELECT entity_id FROM entities
                    WHERE generation_id=? AND kind IN ('protocol','timeline') AND valid_to_revision IS NULL
                    GROUP BY entity_id HAVING count(*) != 2 LIMIT 1""", (generation_id,)).fetchone()
                if missing:
                    raise AppError("integrity_failed", details={"reason": "incomplete_timeline"})
            if timeline_version is not None and not replace:
                versions["timeline"] = timeline_version
                states["timeline"].update(enabled=True, version=timeline_version, from_revision=revision)
                connection.execute("UPDATE generations SET versions_json=? WHERE generation_id=?",
                    (canonical(versions), generation_id))
            for value in states.values():
                if value["enabled"]:
                    value["state"] = "ready"
            connection.execute("UPDATE generations SET cache_revision=?,raw_watermark=?,state='ready',published_at=?,capabilities_json=? WHERE generation_id=?",
                               (revision, canonical(vector), self.clock_us(), canonical(states), generation_id))
        result = {"generation_id": generation_id, "cache_revision": revision, "raw_watermarks": vector}
        if activate:
            self.publish_roots([{"source_id": str(day.source_id), "day": day.day.isoformat(), "generation_ref": result}])
        return result

    def read_session(self):
        from ccwa.store.derived_io import read_session
        return read_session(self)

    def _read_connection(self, day):
        from ccwa.store.derived_io import read_connection
        return read_connection(self, day)

    def content_batch(self, day, generation_id):
        from ccwa.store.derived_io import content_batch
        return content_batch(self, day, generation_id)

    def validate_ref(self, day, generation_ref, *, fresh=False):
        session = getattr(self._io, "reader", None)
        key = (day, canonical(generation_ref))
        if session is not None:
            if fresh:
                session.validated.pop(key, None)
            elif key in session.validated:
                return generation_ref
        with self._read_connection(day) as connection:
            entity_codec.schema(connection)
            row = connection.execute("SELECT raw_watermarks_json FROM revisions WHERE generation_id=? AND cache_revision=?",
                                     (generation_ref["generation_id"], generation_ref["cache_revision"])).fetchone()
            if row is None or json.loads(row[0]) != generation_ref["raw_watermarks"]:
                raise AppError("source_unavailable", details={"reason": "derived_revision_missing"})
        if session is not None:
            session.validated[key] = None
        return generation_ref

    def publish_roots(self, refs, *, members=None):
        from ccwa.store.publications import publish_roots
        return publish_roots(self, refs, members)

    def publish_membership(self, generation_refs_by_day, members):
        return self.publish_roots(generation_refs_by_day, members=members)

    def get_generation(self, day, snapshot_id=None):
        if snapshot_id:
            snapshot = self.get_snapshot(snapshot_id)
            for item in snapshot["cache_generation"]:
                if item["source_id"] == str(day.source_id) and item["day"] == day.day.isoformat():
                    return self.validate_ref(day, item["generation_ref"])
            return None
        with opened(self.catalog.path, readonly=True) as connection:
            row = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? AND day=?",
                                     (str(day.source_id), day.day.isoformat())).fetchone()
        return self.validate_ref(day, json.loads(row[0])) if row else None

    def generation_info(self, day, generation_ref):
        self.validate_ref(day, generation_ref)
        with self._read_connection(day) as connection:
            row = connection.execute("SELECT * FROM generations WHERE generation_id=?", (generation_ref["generation_id"],)).fetchone()
        states = json.loads(row["capabilities_json"])
        versions = json.loads(row["versions_json"])
        if generation_ref["cache_revision"] < states.get("timeline", {}).pop("from_revision", 0):
            versions.pop("timeline", None)
            states["timeline"] = {"enabled": False, "version": None, "state": "not_enabled"}
        return {"generation_ref": generation_ref, "versions": versions,
                "capabilities": [name for name, value in states.items() if value["enabled"]],
                "capability_states": states, "state": row["state"]}

    def require_capability(self, day, capability, generation_ref=None):
        reference = generation_ref or self.get_generation(day)
        if reference is not None:
            session = getattr(self._io, "reader", None)
            key = (day, canonical(reference)) if session is not None else None
            enabled = session.validated.get(key) if session is not None else None
            if enabled is None:
                enabled = self.generation_info(day, reference)["capabilities"]
                if session is not None:
                    session.validated[key] = frozenset(enabled)
            if capability in enabled:
                return
        raise AppError("capability_unavailable", details={"capability": capability, "state": "not_enabled"})

    def read_entity(self, day, kind, entity_id, generation_ref):
        self.validate_ref(day, generation_ref)
        revision = generation_ref["cache_revision"]
        with self._read_connection(day) as connection:
            codec = "payload_codec" if entity_codec.schema(connection) == 2 else "'json'"
            row = connection.execute(f"""SELECT payload_json,{codec} FROM entities WHERE generation_id=? AND kind=? AND entity_id=?
              AND valid_from_revision<=? AND (valid_to_revision IS NULL OR valid_to_revision>?)""",
              (generation_ref["generation_id"], kind, entity_id, revision, revision)).fetchone()
        if row is None:
            raise AppError("not_found")
        return entity_codec.decode(row[0], row[1])

    def list_entities(self, day, kind, generation_ref, *, after_id=None, limit=100):
        self.validate_ref(day, generation_ref)
        revision = generation_ref["cache_revision"]
        with self._read_connection(day) as connection:
            codec = "payload_codec" if entity_codec.schema(connection) == 2 else "'json'"
            rows = connection.execute(f"""SELECT entity_id,payload_json,{codec} FROM entities WHERE generation_id=? AND kind=?
              AND entity_id>? AND valid_from_revision<=? AND (valid_to_revision IS NULL OR valid_to_revision>?)
              ORDER BY entity_id LIMIT ?""", (generation_ref["generation_id"], kind, after_id or "", revision, revision, limit)).fetchall()
        return [{"id": row[0], "data": entity_codec.decode(row[1], row[2])} for row in rows]

    def freeze(self, scope, operation, ordering, resolved_days, **options):
        from ccwa.store.snapshots import freeze
        return freeze(self, scope, operation, ordering, resolved_days, **options)

    def get_snapshot(self, snapshot_id):
        from ccwa.store.snapshots import get_snapshot
        return get_snapshot(self, snapshot_id)

    def narrow_snapshot(self, snapshot_id, scope):
        from ccwa.store.snapshots import narrow_snapshot
        return narrow_snapshot(self, snapshot_id, scope)

    def thread_is_descendant(self, context, child, parent):
        from ccwa.store.thread_index import is_descendant
        return is_descendant(self, context, child, parent)

    def thread_history(self, thread_id, context):
        from ccwa.store.thread_history import resolve
        return resolve(self, thread_id, context)

    def release_snapshot(self, snapshot_id):
        with opened(self.catalog.path) as connection, transaction(connection):
            connection.execute("DELETE FROM query_snapshots WHERE snapshot_id=?", (snapshot_id,))

    def list_members(self, session_id, snapshot_id, *, after_exchange=None, limit=100):
        from ccwa.store.publications import list_members
        return list_members(self, session_id, snapshot_id, after_exchange, limit)

    def put_content(self, day, generation_id, ref, chunks):
        from ccwa.store.content import put_content
        return put_content(self, day, generation_id, ref, chunks)

    def read_content(self, day, read_ref, generation_ref, offset_chars=0, length_chars=None):
        from ccwa.store.content import read_content
        return read_content(self, day, read_ref, generation_ref, offset_chars, length_chars)

    def retire_generation(self, day, generation_id, *, force=False, raw=None):
        from ccwa.store.snapshots import retire_generation
        with self.catalog.generation_lock:
            return retire_generation(self, day, generation_id, force=force, raw=raw)

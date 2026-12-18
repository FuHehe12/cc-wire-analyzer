# feature_ids: SEQ-01, SEQ-02, APP-04, REC-06
"""A catalog transaction is the only cross-day publication switch."""
from __future__ import annotations

import json
import hashlib
import sqlite3
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import DayRef, ExchangeKey
from ccwa.store.db import opened, transaction, canonical


def _stage_members(connection, keys, members):
    from ccwa.store.thread_index import thread_fields
    # This iterator can decode an entire day's timeline. Only the connection's
    # private file-backed temp table is written until the final catalog switch.
    connection.execute("PRAGMA temp_store=FILE")
    # Writing several lookup indexes together otherwise spills the same
    # catalog pages repeatedly. This limit applies to this connection only.
    connection.execute("PRAGMA main.cache_size=-16384")
    connection.execute("""CREATE TEMP TABLE staged_members(
        source TEXT,exchange TEXT,day TEXT,value TEXT,session_id TEXT,client TEXT,started INTEGER,
        generation TEXT,cache_revision INTEGER,thread TEXT,ancestors TEXT,
        PRIMARY KEY(source,exchange)) WITHOUT ROWID""")
    clients = threads = True
    with connection:
        for member in members:
            key = ExchangeKey(member["source_id"], member["exchange_id"])
            source, exchange = str(key.source_id), str(key.exchange_id)
            day = DayRef(key.source_id, member["day"]).day.isoformat()
            ref = keys.get((source, day))
            if ref is None:
                raise bad_parameter("members", "duplicate_or_unpublished_member")
            session = member.get("session_id")
            if (not session and not member.get("thread_id")) or (
                    session is not None and not isinstance(session, str)) or member["membership_state"] != "computed":
                raise bad_parameter("members", "invalid_membership")
            # Timeline spool can supply tuples. Validate the same canonical
            # JSON representation that is covered by the publication digest.
            value = canonical(member)
            member = json.loads(value)
            thread, ancestors = thread_fields(member)
            clients = clients and "client_session_id" in member
            threads = threads and thread is not None
            try:
                connection.execute("INSERT INTO staged_members VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (source, exchange, day, value, session or None, member.get("client_session_id"),
                     member["started_utc_us"] if session else None, ref["generation_id"], ref["cache_revision"],
                     thread, ancestors))
            except sqlite3.IntegrityError:
                raise bad_parameter("members", "duplicate_or_unpublished_member") from None
    digest = hashlib.sha256(b"[")
    for index, row in enumerate(connection.execute("SELECT value FROM staged_members ORDER BY source,exchange")):
        if index:
            digest.update(b",")
        digest.update(row[0].encode("utf-8"))
    digest.update(b"]")
    return digest.hexdigest(), clients, threads


def _publish_members(connection, keys, refs, revision, staged, continuing):
    from ccwa.store.thread_index import close_members
    digest, clients, threads = staged
    # Fact locations can change while the private table is being filled.
    if connection.execute("""SELECT 1 FROM staged_members s WHERE NOT EXISTS(
          SELECT 1 FROM exchange_locations e WHERE e.source_id=s.source
          AND e.exchange_id=s.exchange AND e.day=s.day) LIMIT 1""").fetchone():
        raise AppError("source_unavailable", details={"reason": "member_fact_missing"})
    close_members(connection, keys.keys() - continuing, revision)
    for source, day in keys:
        connection.execute("""UPDATE session_members AS m SET valid_to_catalog_revision=?
            WHERE m.source_id=? AND m.day=? AND m.valid_to_catalog_revision IS NULL AND NOT EXISTS(
              SELECT 1 FROM staged_members s JOIN client_session_members c
                ON c.source_id=m.source_id AND c.exchange_id=m.exchange_id AND c.revision=m.valid_from_catalog_revision
              WHERE s.source=m.source_id AND s.exchange=m.exchange_id AND s.session_id=m.session_id
                AND s.day=m.day AND s.generation=m.generation_id AND s.started=m.started_utc_us
                AND s.client IS c.client_session_id AND m.membership_state='computed')""", (revision, source, day))
        if (source, day) not in continuing:
            continue
        connection.execute("""UPDATE thread_members AS t SET valid_to_catalog_revision=?
            WHERE t.source_id=? AND t.day=? AND t.valid_to_catalog_revision IS NULL AND NOT EXISTS(
              SELECT 1 FROM staged_members s WHERE s.source=t.source_id AND s.exchange=t.exchange_id
                AND s.thread=t.thread_id AND s.day=t.day AND s.ancestors=t.ancestors_json)""", (revision, source, day))
    connection.execute("""INSERT INTO session_members
        SELECT session_id,source,exchange,?,NULL,day,generation,cache_revision,started,'computed'
        FROM staged_members s WHERE s.session_id IS NOT NULL AND NOT EXISTS(
            SELECT 1 FROM session_members m WHERE m.source_id=s.source AND m.exchange_id=s.exchange
              AND m.valid_to_catalog_revision IS NULL)""", (revision,))
    connection.execute("""INSERT INTO client_session_members
        SELECT s.source,s.exchange,?,s.client FROM staged_members s JOIN session_members m
          ON s.source=m.source_id AND s.exchange=m.exchange_id
          AND m.valid_from_catalog_revision=? AND m.valid_to_catalog_revision IS NULL
        WHERE s.session_id IS NOT NULL""", (revision, revision))
    connection.execute("""INSERT INTO thread_members
        SELECT thread,source,exchange,?,NULL,day,ancestors FROM staged_members s WHERE thread IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM thread_members t WHERE t.source_id=s.source AND t.exchange_id=s.exchange
              AND t.valid_to_catalog_revision IS NULL)""", (revision,))
    if clients:
        connection.execute("INSERT INTO client_session_publications VALUES(?)", (revision,))
    if threads:
        connection.execute("INSERT INTO thread_publications VALUES(?)", (revision,))
    sources = {key[0] for key in keys}
    connection.execute("INSERT INTO timeline_publications VALUES(?,?,?,?,?,'ready')",
        (str(uuid4()), revision, next(iter(sources)) if len(sources) == 1 else None, canonical(refs), digest))


def publish_roots(store, refs, members):
    keys = {(item["source_id"], item["day"]): item["generation_ref"] for item in refs}
    if len(keys) != len(refs) or not keys:
        raise bad_parameter("generation_refs", "duplicate_or_empty_day")
    if members is not None:
        for item in refs:
            store.require_capability(DayRef(item["source_id"], item["day"]), "timeline", item["generation_ref"])
    with opened(store.catalog.path) as connection:
        staged = _stage_members(connection, keys, members) if members is not None else None
        with store.catalog.generation_lock:
            # Validation cached earlier in a read session may precede a purge.
            for (source, day), ref in keys.items():
                store.validate_ref(DayRef(source, day), ref, fresh=True)
            with transaction(connection):
                continuing = set()
                for key, ref in keys.items():
                    row = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? AND day=?", key).fetchone()
                    if row:
                        previous = json.loads(row[0])
                        if previous["generation_id"] == ref["generation_id"]:
                            if previous["cache_revision"] > ref["cache_revision"]:
                                raise AppError("revision_conflict", details={"reason": "stale_generation_root"})
                            continuing.add(key)
                        else:
                            connection.execute("INSERT OR IGNORE INTO replaced_generations VALUES(?,?,?)",
                                               (*key, previous["generation_id"]))
                            connection.execute("DELETE FROM replaced_generations WHERE source_id=? AND day=? AND generation_id=?",
                                               (*key, ref["generation_id"]))
                revision = store.catalog.bump(connection)
                for key, ref in keys.items():
                    connection.execute("INSERT OR REPLACE INTO generation_roots VALUES(?,?,?,?)", (*key, canonical(ref), revision))
                from ccwa.store.cache_policy import published
                published(connection, keys, store.clock_us(), timeline=members is not None)
                if staged is not None:
                    _publish_members(connection, keys, refs, revision, staged, continuing)
    return revision


def list_members(store, session_id, snapshot_id, after_exchange, limit):
    context = store.get_snapshot(snapshot_id)
    revision = context["membership_catalog_revision"]
    if context["member_predicate"].get("session_id") not in (None, session_id):
        raise AppError("cursor_mismatch")
    days = {(row["source_id"], row["day"]) for row in context["resolved_days"]}
    # The interval stores the first revision with this membership. A frozen
    # query reads the revision it leased, including later unchanged appends.
    leased = {(r["source_id"], r["day"], r["generation_ref"]["generation_id"]): r["generation_ref"]["cache_revision"]
              for r in context["cache_generation"]}
    with opened(store.catalog.path, readonly=True) as connection:
        rows = connection.execute("""SELECT * FROM session_members WHERE session_id=? AND valid_from_catalog_revision<=?
          AND (valid_to_catalog_revision IS NULL OR valid_to_catalog_revision>?) AND source_id||':'||exchange_id>?
          ORDER BY source_id,exchange_id""", (session_id, revision, revision, after_exchange or ""))
        result = []
        for row in rows:
            if (row["source_id"], row["day"]) in days:
                member = {key: row[key] for key in row.keys() if not key.startswith("valid_")}
                key = row["source_id"], row["day"], row["generation_id"]
                member["cache_revision"] = leased.get(key, row["cache_revision"])
                result.append(member)
                if len(result) >= limit:
                    break
    return result

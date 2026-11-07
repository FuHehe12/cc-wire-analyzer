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


def publish_roots(store, refs, members):
    keys = {(item["source_id"], item["day"]): item["generation_ref"] for item in refs}
    if len(keys) != len(refs) or not keys:
        raise bad_parameter("generation_refs", "duplicate_or_empty_day")
    if members is not None:
        for item in refs:
            store.require_capability(DayRef(item["source_id"], item["day"]), "timeline", item["generation_ref"])
    with opened(store.catalog.path) as connection, transaction(connection):
        if members is not None:
            # A caller may supply a single-pass iterator. SQLite owns uniqueness
            # and canonical order; neither validation nor digest retains N rows.
            connection.execute("PRAGMA temp_store=FILE")
            connection.execute("CREATE TEMP TABLE staged_members(source TEXT,exchange TEXT,value TEXT,PRIMARY KEY(source,exchange))")
            for member in members:
                key = ExchangeKey(member["source_id"], member["exchange_id"])
                day = DayRef(key.source_id, member["day"])
                if (str(day.source_id), day.day.isoformat()) not in keys:
                    raise bad_parameter("members", "duplicate_or_unpublished_member")
                if (not member.get("session_id") and not member.get("thread_id")) or (
                        member.get("session_id") is not None and not isinstance(member["session_id"], str)) or member["membership_state"] != "computed":
                    raise bad_parameter("members", "invalid_membership")
                try:
                    connection.execute("INSERT INTO staged_members VALUES(?,?,?)", (str(key.source_id), str(key.exchange_id), canonical(member)))
                except sqlite3.IntegrityError:
                    raise bad_parameter("members", "duplicate_or_unpublished_member") from None
        for key, ref in keys.items():
            row = connection.execute("SELECT generation_ref_json FROM generation_roots WHERE source_id=? AND day=?", key).fetchone()
            if row:
                previous = json.loads(row[0])
                if previous["generation_id"] == ref["generation_id"] and previous["cache_revision"] > ref["cache_revision"]:
                    raise AppError("revision_conflict", details={"reason": "stale_generation_root"})
        revision = store.catalog.bump(connection)
        for key, ref in keys.items():
            connection.execute("INSERT OR REPLACE INTO generation_roots VALUES(?,?,?,?)", (*key, canonical(ref), revision))
        from ccwa.store.cache_policy import published
        published(connection, keys, store.clock_us(), timeline=members is not None)
        if members is not None:
            from ccwa.store.thread_index import close_members, publish_member
            close_members(connection, keys, revision)
            for source, day in keys:
                connection.execute("UPDATE session_members SET valid_to_catalog_revision=? WHERE source_id=? AND day=? AND valid_to_catalog_revision IS NULL",
                                   (revision, source, day))
            member_digest = hashlib.sha256(b"[")
            client_keys_complete = True
            thread_keys_complete = True
            for index, staged_member in enumerate(connection.execute("SELECT value FROM staged_members ORDER BY source,exchange")):
                if index:
                    member_digest.update(b",")
                member_digest.update(staged_member[0].encode("utf-8"))
                member = json.loads(staged_member[0])
                client_keys_complete = client_keys_complete and "client_session_id" in member
                ref = keys[(member["source_id"], member["day"])]
                row = connection.execute("SELECT day FROM exchange_locations WHERE source_id=? AND exchange_id=?",
                                         (member["source_id"], member["exchange_id"])).fetchone()
                if row is None or row[0] != member["day"]:
                    raise AppError("source_unavailable", details={"reason": "member_fact_missing"})
                if member["session_id"]:
                    connection.execute("INSERT INTO session_members VALUES(?,?,?,?,NULL,?,?,?,?,?)", (
                        member["session_id"], member["source_id"], member["exchange_id"], revision, member["day"],
                        ref["generation_id"], ref["cache_revision"], member["started_utc_us"], member["membership_state"]))
                    connection.execute("INSERT INTO client_session_members VALUES(?,?,?,?)",
                        (member["source_id"], member["exchange_id"], revision, member.get("client_session_id")))
                thread_keys_complete = publish_member(connection, member, revision) and thread_keys_complete
            if client_keys_complete:
                connection.execute("INSERT INTO client_session_publications VALUES(?)", (revision,))
            if thread_keys_complete:
                connection.execute("INSERT INTO thread_publications VALUES(?)", (revision,))
            sources = {key[0] for key in keys}
            member_digest.update(b"]")
            connection.execute("INSERT INTO timeline_publications VALUES(?,?,?,?,?,'ready')",
                               (str(uuid4()), revision, next(iter(sources)) if len(sources) == 1 else None,
                                canonical(refs), member_digest.hexdigest()))
    return revision


def list_members(store, session_id, snapshot_id, after_exchange, limit):
    context = store.get_snapshot(snapshot_id)
    revision = context["membership_catalog_revision"]
    if context["member_predicate"].get("session_id") not in (None, session_id):
        raise AppError("cursor_mismatch")
    days = {(row["source_id"], row["day"]) for row in context["resolved_days"]}
    with opened(store.catalog.path, readonly=True) as connection:
        rows = connection.execute("""SELECT * FROM session_members WHERE session_id=? AND valid_from_catalog_revision<=?
          AND (valid_to_catalog_revision IS NULL OR valid_to_catalog_revision>?) AND source_id||':'||exchange_id>?
          ORDER BY source_id,exchange_id""", (session_id, revision, revision, after_exchange or ""))
        result = []
        for row in rows:
            if (row["source_id"], row["day"]) in days:
                result.append({key: row[key] for key in row.keys() if not key.startswith("valid_")})
                if len(result) >= limit:
                    break
    return result

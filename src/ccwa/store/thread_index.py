# feature_ids: SEQ-01, APP-04, REC-06
"""Frozen thread membership is published with the timeline catalog revision."""
from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import decode_step_id
from ccwa.store.db import opened, canonical

SCHEMA = """
CREATE TABLE IF NOT EXISTS thread_lookup_meta(version INTEGER NOT NULL);
INSERT INTO thread_lookup_meta SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM thread_lookup_meta);
CREATE TABLE IF NOT EXISTS thread_members(thread_id TEXT NOT NULL,source_id TEXT,exchange_id TEXT,
 valid_from_catalog_revision INTEGER,valid_to_catalog_revision INTEGER,day TEXT NOT NULL,
 ancestors_json TEXT NOT NULL,PRIMARY KEY(source_id,exchange_id,valid_from_catalog_revision));
CREATE INDEX IF NOT EXISTS threads_identity_revision ON thread_members(thread_id,valid_from_catalog_revision,valid_to_catalog_revision);
CREATE TABLE IF NOT EXISTS thread_publications(revision INTEGER PRIMARY KEY);
"""


def start(connection):
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='thread_lookup_meta'").fetchone():
        if connection.execute("SELECT version FROM thread_lookup_meta").fetchone()[0] != 1:
            raise AppError("source_unavailable", details={"reason": "thread_lookup_schema"})
    connection.executescript(SCHEMA)


def close_members(connection, keys, revision):
    for source, day in keys:
        connection.execute("UPDATE thread_members SET valid_to_catalog_revision=? WHERE source_id=? AND day=? AND valid_to_catalog_revision IS NULL",
            (revision, source, day))


def publish_member(connection, member, revision):
    import re
    thread_id = member.get("thread_id")
    if thread_id is None:
        return False
    ancestors = member.get("ancestor_thread_ids", [])
    if not isinstance(thread_id, str) or re.fullmatch(r"thread_[0-9a-f]{32}", thread_id) is None or not isinstance(ancestors, list) or any(
            not isinstance(value, str) or re.fullmatch(r"thread_[0-9a-f]{32}", value) is None for value in ancestors):
        raise bad_parameter("members", "invalid_thread_membership")
    connection.execute("INSERT INTO thread_members VALUES(?,?,?,?,NULL,?,?)",
        (thread_id, member["source_id"], member["exchange_id"], revision, member["day"], canonical(sorted(set(ancestors)))))
    return True


def lookup_ready(connection):
    return all(connection.execute("SELECT 1 FROM thread_publications WHERE revision=?", (row[0],)).fetchone()
        for row in connection.execute("SELECT DISTINCT catalog_revision FROM generation_roots"))


def is_descendant(store, context, child, parent):
    if not context.get("thread_lookup_ready"):
        return False
    revision = context["membership_catalog_revision"]
    with opened(store.catalog.path, readonly=True) as connection:
        row = connection.execute("""SELECT 1 FROM thread_members m
          WHERE thread_id=? AND valid_from_catalog_revision<=?
          AND (valid_to_catalog_revision IS NULL OR valid_to_catalog_revision>?)
          AND EXISTS(SELECT 1 FROM json_each(m.ancestors_json) a WHERE a.value=?)
          AND EXISTS(SELECT 1 FROM json_each(?) d WHERE json_extract(d.value,'$.source_id')=m.source_id
            AND json_extract(d.value,'$.day')=m.day) LIMIT 1""",
            (child, revision, revision, parent, canonical(context["resolved_days"]))).fetchone()
    return row is not None


def for_steps(catalog, step_ids):
    """Return only identities attached to exported facts, never unrelated labels."""
    result = set()
    with opened(catalog.path, readonly=True) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='thread_members'").fetchone():
            return []
        for step_id in step_ids:
            key = decode_step_id(step_id)
            result.update(row[0] for row in connection.execute("""SELECT DISTINCT thread_id FROM thread_members
              WHERE source_id=? AND exchange_id=? AND valid_to_catalog_revision IS NULL""",
              (str(key.source_id), str(key.exchange_id))))
    return sorted(result)


def predicate_sql(thread_id, descendants, revision):
    """Include unpublished rows so missing membership remains visible in coverage."""
    return """ AND (EXISTS(SELECT 1 FROM thread_members m
      WHERE m.source_id=r.source_id AND m.exchange_id=r.exchange_id
      AND m.valid_from_catalog_revision<=? AND (m.valid_to_catalog_revision IS NULL OR m.valid_to_catalog_revision>?)
      AND (m.thread_id=? OR (? AND EXISTS(SELECT 1 FROM json_each(m.ancestors_json) a WHERE a.value=?))))
      OR NOT EXISTS(SELECT 1 FROM thread_members m WHERE m.source_id=r.source_id AND m.exchange_id=r.exchange_id
      AND m.valid_from_catalog_revision<=? AND (m.valid_to_catalog_revision IS NULL OR m.valid_to_catalog_revision>?)))""", [
        revision, revision, thread_id, int(descendants), thread_id, revision, revision]


def complete_for_steps(catalog, step_ids):
    with opened(catalog.path, readonly=True) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='thread_members'").fetchone():
            return not step_ids
        for step_id in step_ids:
            key = decode_step_id(step_id)
            if not connection.execute("SELECT 1 FROM thread_members WHERE source_id=? AND exchange_id=? AND valid_to_catalog_revision IS NULL",
                    (str(key.source_id), str(key.exchange_id))).fetchone():
                return False
    return True

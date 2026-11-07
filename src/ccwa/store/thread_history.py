# feature_ids: SEQ-01, REC-06, APP-04
"""Explain identity corrections using retained membership revisions."""
import re

from ccwa.core.errors import bad_parameter
from ccwa.store.db import opened, canonical


def resolve(store, thread_id, context):
    if not isinstance(thread_id, str) or re.fullmatch(r"thread_[0-9a-f]{32}", thread_id) is None:
        raise bad_parameter("thread_id", "invalid_thread_id")
    revision = context["membership_catalog_revision"]
    maximum = 10000
    with opened(store.catalog.path, readonly=True) as connection:
        rows = connection.execute("""SELECT DISTINCT h.source_id,h.exchange_id,
          (SELECT m.thread_id FROM thread_members m WHERE m.source_id=h.source_id AND m.exchange_id=h.exchange_id
            AND m.valid_from_catalog_revision<=? AND (m.valid_to_catalog_revision IS NULL OR m.valid_to_catalog_revision>?)
            ORDER BY m.valid_from_catalog_revision DESC LIMIT 1) AS current_id,
          EXISTS(SELECT 1 FROM exchange_locations e WHERE e.source_id=h.source_id AND e.exchange_id=h.exchange_id) AS available
          FROM thread_members h WHERE h.thread_id=? AND h.valid_from_catalog_revision<=?
          AND EXISTS(SELECT 1 FROM json_each(?) d WHERE json_extract(d.value,'$.source_id')=h.source_id
            AND json_extract(d.value,'$.day')=h.day)
          ORDER BY h.source_id,h.exchange_id LIMIT ?""",
            (revision, revision, thread_id, revision, canonical(context["resolved_days"]), maximum+1)).fetchall()
    truncated = len(rows) > maximum
    rows = rows[:maximum]
    missing = sum(not row["available"] or row["current_id"] is None for row in rows)
    candidates = sorted({row["current_id"] for row in rows if row["available"] and row["current_id"]})
    status = ("partial" if truncated or missing else "not_found" if not rows else
              "ambiguous" if len(candidates) > 1 else "unchanged" if candidates == [thread_id] else "superseded")
    return {"requested_thread_id": thread_id, "status": status, "candidate_thread_ids": candidates[:100],
        "candidate_count": len(candidates), "candidates_truncated": len(candidates) > 100,
        "examined_steps": len(rows), "missing_steps": missing, "history_truncated": truncated,
        "membership_revision": revision, "labels_moved": False}

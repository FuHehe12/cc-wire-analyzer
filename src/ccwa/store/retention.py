# feature_ids: REC-06, REC-08, NFR-07
"""Fixed deletion previews and read-only local retention planning."""
from __future__ import annotations

from datetime import timedelta
import json
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import DayRef
from ccwa.store.db import opened, transaction, canonical
from ccwa.store.day_versions import versions
from ccwa.store.deletion_impact import deletion_impact


class Retention:
    def __init__(self, bundles):
        self.bundles = bundles
        self.store = bundles.store
        self.catalog = self.store.catalog

    def _ensure(self):
        with opened(self.catalog.path) as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS delete_previews(preview_token TEXT PRIMARY KEY,
              payload_json TEXT NOT NULL,expires_at INTEGER NOT NULL,used_intent_id TEXT)""")

    def preview_delete(self, refs):
        self._ensure()
        refs = sorted(set(refs), key=lambda ref: (str(ref.source_id), ref.day))
        if not refs:
            raise bad_parameter("dates", "empty_selection")
        items = []
        for ref in refs:
            directory = self.catalog.path_for(ref).parent
            items.append(ref.to_dict() | {"bytes": sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())})
        token = str(uuid4())
        report = {"preview_id": token, "preview_token": token, "object_ids": [ref.to_dict() for ref in refs],
                  "source_id": str(refs[0].source_id) if len({ref.source_id for ref in refs}) == 1 else None,
                  "catalog_revision": self.catalog.revision, "count": len(refs), "bytes": sum(item["bytes"] for item in items),
                  "expires_at": self.bundles.clock_us()+60*1_000_000}
        with opened(self.catalog.path) as connection, transaction(connection):
            report["revisions"] = versions(self.catalog, connection, refs)
            for item in report["object_ids"]:
                source = connection.execute("SELECT display_name FROM sources WHERE source_id=?", (item["source_id"],)).fetchone()
                item["source_name"] = source[0] if source else item["source_id"]
                item["storage_class"] = report["revisions"][item["source_id"]+":"+item["day"]]["storage_class"]
            report["annotation_impact"], stamp = deletion_impact(self.bundles, connection, refs)
            payload = report | {"impact_stamp": stamp}
            connection.execute("INSERT INTO delete_previews VALUES(?,?,?,NULL)", (token, canonical(payload), report["expires_at"]))
        return report

    def confirm_delete(self, token, *, reservation=None, job_id=None, automatic=False):
        from ccwa.store.maintenance import Maintenance
        self._ensure()
        with opened(self.catalog.path, readonly=True) as connection:
            row = connection.execute("SELECT * FROM delete_previews WHERE preview_token=?", (token,)).fetchone()
        if row is None or row["used_intent_id"] or row["expires_at"] <= self.bundles.clock_us():
            raise AppError("revision_conflict", details={"reason": "delete_preview_expired_or_used"})
        report = json.loads(row["payload_json"])
        return Maintenance(self.bundles).delete([DayRef(item["source_id"], item["day"]) for item in report["object_ids"]],
            expected_catalog_revision=report["catalog_revision"], expected_day_versions=report.get("revisions"),
            expected_impact=report.get("impact_stamp"),
            reservation=reservation, job_id=job_id, preview_token=token, automatic=automatic)

    def expired_days(self, today, *, keep_days=30):
        if keep_days is None:
            return []
        if type(keep_days) is not int or keep_days < 1:
            raise bad_parameter("keep_days", "positive_days_or_null")
        cutoff = today-timedelta(days=keep_days-1)
        return [DayRef(item["source_id"], item["day"]) for item in self.catalog.days()
                if item["storage_class"] == "local" and item["state"] == "ready" and item["day"] < cutoff.isoformat()]

    def policy_preview(self, today, keep_days, settings_revision):
        refs = self.expired_days(today, keep_days=keep_days or None)
        stamp = self.bundles.clock_us()
        report = {"preview_token": str(uuid4()), "retention_days": keep_days,
            "settings_revision": settings_revision, "catalog_revision": self.catalog.revision,
            "count": len(refs), "bytes": 0, "first_day": None, "last_day": None,
            "expires_at": stamp+60*1_000_000}
        if refs:
            dates = sorted(ref.day.isoformat() for ref in refs)
            report.update(first_day=dates[0], last_day=dates[-1])
            report["bytes"] = sum(path.stat().st_size for ref in refs
                for path in self.catalog.path_for(ref).parent.rglob("*") if path.is_file())
        with opened(self.catalog.path) as connection, transaction(connection):
            connection.execute("CREATE TABLE IF NOT EXISTS retention_previews(token TEXT PRIMARY KEY,payload_json TEXT,expires_at INTEGER)")
            connection.execute("DELETE FROM retention_previews WHERE expires_at<=?", (stamp,))
            report["annotation_impact"], impact_stamp = deletion_impact(self.bundles, connection, refs)
            payload = report | {"impact_stamp": impact_stamp}
            connection.execute("INSERT INTO retention_previews VALUES(?,?,?)", (report["preview_token"], canonical(payload), report["expires_at"]))
        return report

    def validate_policy(self, token, keep_days, settings_revision, refs):
        with opened(self.catalog.path, readonly=True) as connection:
            connection.execute("BEGIN")
            exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retention_previews'").fetchone()
            row = connection.execute("SELECT payload_json,expires_at FROM retention_previews WHERE token=?", (token,)).fetchone() if exists else None
            if row is None or row[1] <= self.bundles.clock_us():
                raise AppError("revision_conflict", details={"reason": "retention_preview_expired"})
            report = json.loads(row[0])
            revision = connection.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
            if ((report["retention_days"], report["settings_revision"], report["catalog_revision"]) !=
                    (keep_days, settings_revision, revision) or
                    report.get("impact_stamp") != deletion_impact(self.bundles, connection, refs)[1]):
                raise AppError("revision_conflict", details={"reason": "retention_preview_changed"})

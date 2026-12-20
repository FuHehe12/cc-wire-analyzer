# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, REC-04
"""Explicit replay-batch hook. Caller serializes protocol/timeline publication.

refresh(staged_roots) accepts private completed protocol roots from replay_day.
Unchanged days are read from published roots. No SQL, worker thread or polling
is owned here. Run refresh in the replay scheduler after its parallel batch.
"""
from functools import lru_cache

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.timeline.types import RULE_VERSION
from ccwa.timeline.content import MissingContent
from ccwa.store.read_session import FactReadSession


def rebuild_search(derived, day, generation_ref, entities):
    """Rebuild the already-enabled search capability through its public store API."""
    if "search" not in derived.generation_info(day, generation_ref)["capabilities"]:
        return
    from ccwa.store.search import SearchIndex
    from ccwa.query.projections import search_occurrences
    index = SearchIndex(derived)
    index.publish_many(day, generation_ref, ((entity["id"], search_occurrences(entity["data"]["normalized"])) for entity in entities))


class TimelinePublisher:
    def __init__(self, raw, derived, *, checkpoint=None, rebuild_extra=None, before_publish=None):
        self.raw, self.derived = raw, derived
        self.checkpoint = checkpoint or (lambda: True)
        self.builtin_search = rebuild_extra is None
        self.rebuild_extra = rebuild_extra or (lambda day, ref, entities: rebuild_search(self.derived, day, ref, entities))
        self.before_publish = before_publish or (lambda: None)

    def check(self):
        if not self.checkpoint():
            raise AppError("busy", details={"reason": "timeline_cancelled"})

    def refresh(self, staged_roots=(), *, source_ids=None):
        created = []
        try:
            with FactReadSession(self.raw) as facts:
                return self._refresh(staged_roots, created, facts, source_ids)
        finally:
            # Active roots and leased snapshots refuse retirement. Only private
            # candidates left by cancellation/failure are reclaimed here.
            for day, generation in created:
                try:
                    self.derived.retire_generation(day, generation, raw=self.raw)
                except AppError as error:
                    if error.code not in {"busy", "day_busy"}:
                        raise

    def _refresh(self, staged_roots, created, facts, source_ids=None):
        from ccwa.query.timeline_build import stage, publish
        from ccwa.store.timeline_spool import timeline_spool
        from ccwa.timeline.codec import encode, decode
        from ccwa.timeline.indexed import rebuild
        staged = {(r["source_id"], r["day"]): r["generation_ref"] for r in staged_roots}
        initial, revisable = {}, set()
        roots, originals, versions, capabilities = {}, {}, {}, {}
        for item in self.raw.get_days():
            if item["state"] != "ready" or source_ids is not None and item["source_id"] not in source_ids:
                continue
            self.check()
            day = DayRef(item["source_id"], item["day"])
            old = self.derived.get_generation(day)
            root = staged.get((item["source_id"], item["day"]), old)
            if root is None:
                raise AppError("capability_unavailable", details={"state": "building", "required_capabilities": ["protocol"]})
            if old:
                own = lambda ref: next(v["commit_seq"] for v in ref["raw_watermarks"] if v["source_id"] == item["source_id"] and v["day"] == item["day"])
                if own(root) < own(old):
                    raise AppError("revision_conflict", details={"reason": "staged_watermark_regression"})
            roots[day], originals[day] = root, old
            info = self.derived.generation_info(day, root)
            # A forced replay has its own private protocol and search index,
            # even when another generation still serves the day's queries.
            private = old is None or old["generation_id"] != root["generation_id"]
            if (private and self.builtin_search and info["versions"].get("replay")
                    and set(info["capabilities"]) == {"protocol", "search"}
                    and self.derived.can_extend_protocol(day, root)):
                initial[day] = old
            elif (staged and self.builtin_search and old and old["generation_id"] == root["generation_id"]
                    and info["versions"].get("replay") and info["versions"].get("timeline") == RULE_VERSION
                    and set(info["capabilities"]) == {"protocol", "search", "timeline"}):
                revisable.add(day)
            versions[day] = info["versions"] | {"timeline": RULE_VERSION}
            capabilities[day] = sorted(set(info["capabilities"]) | {"timeline"})
        if not roots:
            return {"roots": [], "steps": 0, "publication": None}
        # Positional DTO fields are private to this checkpoint format.
        identity = {"work_format": 4, "rule_version": RULE_VERSION, "roots": [day.to_dict() | {"generation_ref": root} for day, root in roots.items()]}
        with timeline_spool(self.derived, encode, decode, self.check, identity) as work:
            with self.derived.read_session():
                count = work.phase("stage", lambda: stage(self, work, roots, facts))
                reader = self._reader(work, roots)
                rebuild(work, reader)
            published = publish(self, work, roots, versions, capabilities, created, reader, initial, revisable)
            self.check()
            if any(self.derived.get_generation(day) != old for day, old in originals.items()):
                raise AppError("revision_conflict", details={"reason": "timeline_input_changed"})
            self.before_publish()
            # JobContext has crossed its non-cancellable publication boundary.
            # Streaming membership rows must not re-enter the process phase.
            work.checkpoint = lambda: None
            publication = self.derived.publish_membership(published, work.values("members_output"))
            work.complete = True
            return {"roots": published, "steps": count, "publication": publication}

    def _reader(self, work, roots):
        days = {(str(day.source_id), day.day.isoformat()): day for day in roots}

        def fetch(content):
            day = days.get(work.get("locations", content.read_ref))
            if day is None:
                raise MissingContent(content.read_ref)
            return b"".join(self._chunks(day, roots[day], content.read_ref, content.unicode_chars))

        # One frozen input vector only. The full reference, never the digest
        # alone, distinguishes different occurrences and colliding values.
        @lru_cache(maxsize=1024)
        def recent(content):
            data = fetch(content)
            if len(data) != content.utf8_bytes:
                raise MissingContent(content.read_ref)
            return data

        def reader(content):
            self.check()
            try:
                # Same 2 MiB maximum, including common ASCII snippets.
                if content.unicode_chars is not None and 0 <= content.unicode_chars <= content.utf8_bytes <= 2048:
                    return recent(content)
                return fetch(content)
            except AppError as error:
                raise MissingContent(content.read_ref) from error

        return reader

    def _chunks(self, day, root, read_ref, total):
        offset = 0
        while total is None or offset < total:
            self.check()
            length = min(8192, total-offset) if total is not None else None
            result = self.derived.read_content(day, read_ref, root, offset, length)
            if total is not None and total != result["total_chars"]:
                raise AppError("integrity_failed", details={"reason": "content_length"})
            text = result["text"]
            total = result["total_chars"]
            if not text:
                break
            offset += len(text)
            yield text.encode("utf-8")

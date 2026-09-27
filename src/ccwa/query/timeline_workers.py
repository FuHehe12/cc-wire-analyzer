# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, REC-04
"""Explicit replay-batch hook. Caller serializes protocol/timeline publication.

refresh(staged_roots) accepts private completed protocol roots from replay_day.
Unchanged days are read from published roots. No SQL, worker thread or polling
is owned here. Run refresh in the replay scheduler after its parallel batch.
"""
from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.protocol.restore import restore
from ccwa.protocol.types import to_dict
from ccwa.query.projections import refs
from ccwa.query.timeline_projection import step_from_record, changes
from ccwa.timeline.service import rebuild
from ccwa.timeline.types import RULE_VERSION
from ccwa.timeline.content import MissingContent, user_parts
from collections import defaultdict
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
        self.rebuild_extra = rebuild_extra or (lambda day, ref, entities: rebuild_search(self.derived, day, ref, entities))
        self.before_publish = before_publish or (lambda: None)

    def check(self):
        if not self.checkpoint():
            raise AppError("busy", details={"reason": "timeline_cancelled"})

    def refresh(self, staged_roots=()):
        created = []
        try:
            with self.derived.read_session(), FactReadSession(self.raw) as facts:
                return self._refresh(staged_roots, created, facts)
        finally:
            # Active roots and leased snapshots refuse retirement. Only private
            # candidates left by cancellation/failure are reclaimed here.
            for day, generation in created:
                try:
                    self.derived.retire_generation(day, generation)
                except AppError as error:
                    if error.code not in {"busy", "day_busy"}:
                        raise

    def _refresh(self, staged_roots, created, facts):
        """Publish all days atomically; return roots and membership publication.

        staged_roots items = {source_id,day,generation_ref}. A changing source's
        whole available history is rebuilt so midnight never bounds identity.
        This full rebuild deliberately creates a fresh generation, eliminating
        removed/corrected relation entities while old snapshot leases survive.
        """
        staged = {(r["source_id"], r["day"]): r["generation_ref"] for r in staged_roots}
        roots, originals, steps, locations, versions, capabilities = {}, {}, [], {}, {}, {}
        for item in self.raw.get_days():
            if item["state"] != "ready":
                continue
            self.check()
            day = DayRef(item["source_id"], item["day"])
            old = self.derived.get_generation(day)
            originals[day] = old
            root = staged.get((item["source_id"], item["day"]), old)
            if root is None:
                raise AppError("capability_unavailable", details={"state": "building", "required_capabilities": ["protocol"]})
            roots[day] = root
            if old:
                own = lambda ref: next(v["commit_seq"] for v in ref["raw_watermarks"] if v["source_id"] == item["source_id"] and v["day"] == item["day"])
                if own(root) < own(old):
                    raise AppError("revision_conflict", details={"reason": "staged_watermark_regression"})
            info = self.derived.generation_info(day, root)
            versions[day] = info["versions"] | {"timeline": RULE_VERSION}
            capabilities[day] = sorted(set(info["capabilities"]) | {"timeline"})
            if set(capabilities[day]) - {"protocol", "timeline"} and self.rebuild_extra is None:
                raise AppError("capability_unavailable", details={"reason": "extra_generation_builder_required",
                    "required_capabilities": sorted(set(capabilities[day]) - {"protocol", "timeline"})})
            after = None
            while True:
                batch = self.derived.list_entities(day, "protocol", root, after_id=after, limit=100)
                if not batch:
                    break
                for entity in batch:
                    self.check()
                    value = entity["data"]
                    parsed = restore(value["normalized"])
                    record = facts.get_exchange(entity["id"], as_of_commit_seq=parsed.raw_watermark, include_arrivals=True)
                    step = step_from_record(record, parsed)
                    steps.append(step)
                    for content in refs(value):
                        locations[content["read_ref"]] = (day, root)
                after = batch[-1]["id"]
        if not roots:
            return {"roots": [], "steps": 0, "publication": None}
        def reader(content):
            self.check()
            try:
                day, root = locations[content.read_ref]
                return b"".join(self._chunks(day, root, to_dict(content)))
            except (KeyError, AppError) as error:
                raise MissingContent(content.read_ref) from error
        computed = rebuild(steps, content_reader=reader, checkpoint=self.checkpoint)
        result = computed.to_dict()
        by_id = {s.step_id: s for s in steps}
        turns = {sid: turn for turn in result["turns"] for sid in turn["step_ids"]}
        ordinals = {sid: index for turn in result["turns"] for index, sid in enumerate(turn["step_ids"])}
        nodes = {node["step_id"]: node for node in result["graph"]["nodes"]}
        lanes = {lane["lane_id"]: lane for lane in result["graph"]["lanes"]}
        edges, groups, calls, occurrences, history = (defaultdict(list) for _ in range(5))
        for edge in result["graph"]["edges"]:
            for object_id in {edge["from_ref"]["id"], edge["to_ref"]["id"]}:
                edges[object_id].append(edge)
        for group in result["graph"]["groups"]:
            for sid in group["step_ids"]:
                groups[sid].append(group | {"step_ids": [sid]})
        for values, index in ((result["pairing"]["calls"], calls), (result["pairing"]["results"], occurrences),
                              (result["pairing"]["history_only"], history)):
            for item in values:
                index[item["step_id"]].append(item)
        vector = {}
        for day, root in roots.items():
            own = next(v for v in root["raw_watermarks"] if v["source_id"] == str(day.source_id) and v["day"] == day.day.isoformat())
            vector[str(day.source_id), day.day.isoformat()] = own
        published, members = [], []
        for day, root in roots.items():
            self.check()
            generation = self.derived.create_generation(day, versions[day], capabilities[day])
            created.append((day, generation))
            entities = []
            copied = set()
            with self.derived.content_batch(day, generation) as batch:
                for step in (s for s in steps if s.source_id == str(day.source_id) and s.day == day.day.isoformat()):
                    sid = step.step_id
                    protocol = self.derived.read_entity(day, "protocol", sid, root)
                    for content in refs(protocol):
                        if content["read_ref"] not in copied:
                            batch.put(content, self._chunks(day, root, content))
                            copied.add(content["read_ref"])
                    entities.append({"kind": "protocol", "id": sid, "data": protocol})
                    context = result["contexts"][sid]
                    prior = by_id.get(context["predecessors"][0]) if len(context["predecessors"]) == 1 and context["reason"] is None else None
                    try:
                        changed = changes(step, prior, reader)
                    except MissingContent:
                        changed = changes(step, None, reader)
                    member, node = result["memberships"][sid], nodes[sid]
                    input_preview, input_refs = None, []
                    inputs = user_parts(step.parsed, context["new_input_part_ids"])
                    preview_basis = "new_input" if inputs else "last_visible_user_text"
                    if not inputs:
                        inputs = user_parts(step.parsed)[-1:]
                    for part in inputs:
                        content = part.payload.get("content")
                        if content and content.unicode_chars:
                            input_refs.append(to_dict(content))
                            source_day, source_root = locations[content.read_ref]
                            if input_preview is None:
                                input_preview = self.derived.read_content(source_day, content.read_ref, source_root,
                                    0, min(256, content.unicode_chars))["text"]
                    objects = {sid, member["session_id"], member["actor_id"]}
                    entities.append({"kind": "timeline", "id": sid, "data": {
                        "step_id": sid, "client": step.client, "membership": member, "input_preview": input_preview,
                        "preview_basis": preview_basis if input_preview is not None else "unavailable", "input_refs": input_refs,
                        "classification": result["classifications"][sid], "context": context,
                        "timing": result["timings"][sid], "changes": changed,
                        "turn": (turns[sid] | {"step_ids": [sid]}) if sid in turns else None,
                        "turn_ordinal": ordinals.get(sid),
                        "node": node, "lane": lanes[node["lane_id"]],
                        "edges": list({e["relation_id"]: e for object_id in objects for e in edges[object_id]}.values()),
                        "groups": groups[sid], "calls": calls[sid], "results": occurrences[sid], "history_only": history[sid]}})
                    if member["session_id"]:
                        members.append({"session_id": member["session_id"], "source_id": step.source_id,
                            "exchange_id": str(step.parsed.exchange_key.exchange_id), "day": step.day,
                            "started_utc_us": step.order_utc_us, "membership_state": "computed"})
            ref = self.derived.publish_revision(day, generation, entities=entities, raw_watermarks=list(vector.values()), activate=False)
            if self.rebuild_extra:
                self.rebuild_extra(day, ref, [entity for entity in entities if entity["kind"] == "protocol"])
            published.append(day.to_dict() | {"generation_ref": ref})
        self.check()
        # This detects an accidentally concurrent publisher. The application must
        # still hold its single publication scheduler through this final commit.
        if any(self.derived.get_generation(day) != old for day, old in originals.items()):
            raise AppError("revision_conflict", details={"reason": "timeline_input_changed"})
        self.before_publish()
        publication = self.derived.publish_membership(published, members)
        return {"roots": published, "steps": len(steps), "publication": publication}

    def _chunks(self, day, root, content):
        offset, total = 0, content["unicode_chars"]
        while total is None or offset < total:
            self.check()
            length = min(8192, total-offset) if total is not None else None
            result = self.derived.read_content(day, content["read_ref"], root, offset, length)
            text = result["text"]
            total = result["total_chars"]
            if not text:
                break
            offset += len(text)
            yield text.encode("utf-8")

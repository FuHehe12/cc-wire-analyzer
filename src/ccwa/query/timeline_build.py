# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, REC-06
"""Bounded adapters between frozen protocol roots and indexed timeline rules."""
import hashlib
from itertools import batched
from ccwa.core.errors import AppError
from ccwa.protocol.restore import restore
from ccwa.protocol.types import to_dict
from ccwa.core.ids import DayRef
from ccwa.query.projections import refs
from ccwa.query.timeline_projection import step_from_record, changes
from ccwa.timeline.content import MissingContent, user_parts
from ccwa.timeline.indexed import projection

BATCH_SIZE = 32


def stage(publisher, work, roots, facts):
    count = 0
    for day, root in roots.items():
        after = None
        while True:
            batch = publisher.derived.list_entities(day, "protocol", root, after_id=after, limit=BATCH_SIZE)
            if not batch:
                break
            for entity in batch:
                publisher.check()
                parsed = restore(entity["data"]["normalized"])
                record = facts.get_exchange(entity["id"], as_of_commit_seq=parsed.raw_watermark, include_arrivals=True)
                step = step_from_record(record, parsed)
                work.add_step(step)
                work.link("day_steps", (str(day.source_id), day.day.isoformat()), step.step_id, step.step_id, count)
                for content in refs(entity["data"]):
                    work.put("locations", content["read_ref"], (str(day.source_id), day.day.isoformat()))
                count += 1
            after = batch[-1]["id"]
    return count


def detail(publisher, work, roots, step, reader):
    result = projection(work, step)
    context = result["context"]
    prior = work.step(context["predecessors"][0]) if len(context["predecessors"]) == 1 and context["reason"] is None else None
    try:
        result["changes"] = changes(step, prior, reader)
    except MissingContent:
        result["changes"] = changes(step, None, reader)
    inputs = user_parts(step.parsed, context["new_input_part_ids"])
    basis = "new_input" if inputs else "last_visible_user_text"
    if not inputs:
        inputs = user_parts(step.parsed)[-1:]
    preview, input_refs = None, []
    for part in inputs:
        content = part.payload.get("content")
        if content and content.unicode_chars:
            input_refs.append(to_dict(content))
            day = DayRef(*work.get("locations", content.read_ref))
            if preview is None:
                preview = publisher.derived.read_content(day, content.read_ref, roots[day], 0, min(256, content.unicode_chars))["text"]
    return result | {"input_preview": preview, "preview_basis": basis if preview is not None else "unavailable", "input_refs": input_refs}


def timeline_entity(publisher, work, roots, step, reader):
    sid = step.step_id
    value = detail(publisher, work, roots, step, reader)
    member = value["membership"]
    if member["session_id"] or value.get("thread"):
        work.put("members_output", (step.source_id, str(step.parsed.exchange_key.exchange_id)), {
            "session_id": member["session_id"], "source_id": step.source_id,
            "exchange_id": str(step.parsed.exchange_key.exchange_id), "day": step.day,
            "started_utc_us": step.order_utc_us, "membership_state": "computed",
            "client_session_id": member["client_session_id"],
            "thread_id": value.get("thread", {}).get("thread_id"),
            "ancestor_thread_ids": value.get("thread", {}).get("ancestor_thread_ids", [])})
    return {"kind": "timeline", "id": sid, "data": value}


def initial_batches(publisher, work, roots, day, reader):
    for ids in batched(work.linked("day_steps", (str(day.source_id), day.day.isoformat())), BATCH_SIZE):
        entities = []
        for sid in ids:
            publisher.check()
            # Reusing the protocol must retain the validation done by a fresh copy.
            protocol = publisher.derived.read_entity(day, "protocol", sid, roots[day])
            for content in refs(protocol):
                digest, size = hashlib.sha256(), 0
                for chunk in publisher._chunks(day, roots[day], content):
                    digest.update(chunk)
                    size += len(chunk)
                if size != content["utf8_bytes"] or digest.hexdigest() != content["content_hash"]:
                    raise AppError("integrity_failed", details={"reason": "content_hash_or_length"})
            entities.append(timeline_entity(publisher, work, roots, work.step(sid), reader))
        yield entities


def publish(publisher, work, roots, versions, capabilities, created, reader, initial):
    vector = [next(v for v in root["raw_watermarks"] if v["source_id"] == str(day.source_id) and v["day"] == day.day.isoformat()) for day, root in roots.items()]
    published = []
    for day, root in roots.items():
        publisher.check()
        if day in initial:
            ref = publisher.derived.extend_protocol(day, root, versions[day]["timeline"], vector,
                initial_batches(publisher, work, roots, day, reader))
            published.append(day.to_dict() | {"generation_ref": ref})
            continue
        generation = publisher.derived.create_generation(day, versions[day], capabilities[day])
        created.append((day, generation))
        entities, ref = [], None
        def flush():
            publisher.check()
            value = publisher.derived.publish_revision(day, generation, entities=entities, raw_watermarks=vector, activate=False)
            if publisher.rebuild_extra:
                publisher.rebuild_extra(day, value, [item for item in entities if item["kind"] == "protocol"])
            entities.clear()
            return value
        for ids in batched(work.linked("day_steps", (str(day.source_id), day.day.isoformat())), BATCH_SIZE):
            with publisher.derived.content_batch(day, generation) as batch:
                for sid in ids:
                    publisher.check()
                    step = work.step(sid)
                    protocol = publisher.derived.read_entity(day, "protocol", sid, root)
                    for content in refs(protocol):
                        copied = (generation, content["read_ref"])
                        if not work.has("copied", copied):
                            batch.put(content, publisher._chunks(day, root, content))
                            work.put("copied", copied, True)
                    entities.append({"kind": "protocol", "id": sid, "data": protocol})
                    entities.append(timeline_entity(publisher, work, roots, step, reader))
            ref = flush()
        if entities or ref is None:
            ref = flush()
        published.append(day.to_dict() | {"generation_ref": ref})
    return published

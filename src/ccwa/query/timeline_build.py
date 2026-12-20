# feature_ids: SEQ-01, SEQ-02, SEQ-03, SEQ-04, REC-06
"""Bounded adapters between frozen protocol roots and indexed timeline rules."""
from itertools import batched
from ccwa.protocol.restore import restore
from ccwa.protocol.types import to_dict
from ccwa.core.ids import DayRef
from ccwa.query.projections import refs
from ccwa.query.timeline_projection import step_from_record, changes
from ccwa.timeline.content import MissingContent, user_parts
from ccwa.timeline.indexed import projection
from ccwa.timeline.kinds import input_text, is_sidecar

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
    raw_new = user_parts(step.parsed, context["new_input_part_ids"])
    visible_new = [part for part in raw_new if not is_sidecar(step, part, reader)]
    if visible_new:
        inputs, basis = visible_new, "new_input"
    else:
        visible_all = [part for part in user_parts(step.parsed) if not is_sidecar(step, part, reader)]
        if visible_all:
            inputs, basis = visible_all[-1:], "last_visible_user_text"
        else:
            inputs = raw_new or user_parts(step.parsed)[-1:]
            basis = "new_input" if raw_new else "last_visible_user_text"
    preview, input_refs = None, []
    is_claude = step.client in {"claude", "claude_code"} and bool(step.client_version)
    for part in inputs:
        content = part.payload.get("content")
        if content and content.unicode_chars:
            input_refs.append(to_dict(content))
            day = DayRef(*work.get("locations", content.read_ref))
            if preview is None:
                head = publisher.derived.read_content(day, content.read_ref, roots[day], 0, min(256, content.unicode_chars))["text"]
                if is_claude and ("<system-reminder>" in head or "<total_tokens>" in head):
                    try:
                        cleaned = input_text(step, part, reader)
                    except MissingContent:
                        cleaned = ""
                    preview = cleaned[:256] if cleaned else head
                else:
                    preview = head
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
    # Exhausting the staging generator releases its readers before the writer
    # commits, so SQLite can finish the WAL when that last writer closes.
    with publisher.derived.read_session():
        for ids in batched(work.linked("day_steps", (str(day.source_id), day.day.isoformat())), BATCH_SIZE):
            entities = []
            for sid in ids:
                publisher.check()
                # Reusing the protocol must retain the validation done by a fresh copy.
                protocol = publisher.derived.read_entity(day, "protocol", sid, roots[day])
                publisher.derived.verify_contents(day, roots[day], refs(protocol), publisher.check)
                entities.append(timeline_entity(publisher, work, roots, work.step(sid), reader))
            yield entities


def publish(publisher, work, roots, versions, capabilities, created, reader, initial, revisable):
    vector = [next(v for v in root["raw_watermarks"] if v["source_id"] == str(day.source_id) and v["day"] == day.day.isoformat()) for day, root in roots.items()]
    published = []
    for day, root in roots.items():
        publisher.check()
        replace = day in revisable and publisher.derived.can_revise_timeline(day, root, vector)
        if day in initial or replace:
            ref = publisher.derived.extend_protocol(day, root, versions[day]["timeline"], vector,
                initial_batches(publisher, work, roots, day, reader), replace=replace, expected_active=initial.get(day))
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
            with publisher.derived.content_batch(day, generation) as batch, publisher.derived.read_session():
                for sid in ids:
                    publisher.check()
                    step = work.step(sid)
                    protocol = publisher.derived.read_entity(day, "protocol", sid, root)
                    for content in refs(protocol):
                        copied = (generation, content["read_ref"])
                        if not work.has("copied", copied):
                            batch.put(content, publisher._chunks(day, root, content["read_ref"], content["unicode_chars"]))
                            work.put("copied", copied, True)
                    entities.append({"kind": "protocol", "id": sid, "data": protocol})
                    entities.append(timeline_entity(publisher, work, roots, step, reader))
            ref = flush()
        if entities or ref is None:
            ref = flush()
        published.append(day.to_dict() | {"generation_ref": ref})
    return published

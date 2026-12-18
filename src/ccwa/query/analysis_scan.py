# feature_ids: APP-04, TOOL-01, TOOL-04, TOOL-05, TOOL-07, NFR-11
"""Resumable keyset scan. Bounded record batches commit rows and their resume watermark together."""
import hashlib
import time
from urllib.parse import urlencode

from ccwa.analysis.search import streaming_matches, terms
from ccwa.analysis.normalization import Reader
from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.cursors import canonical
from ccwa.query.filtering import matches, coverage
from ccwa.query.projections import part_index, source_page
from ccwa.query.reads import restored_scope
from ccwa.store.read_session import read_records, FactReadSession
from ccwa.store.search import SearchIndex


class Checkpoint:
    def __init__(self, service, job, context, state, phase="scan"):
        self.service, self.job, self.context, self.state, self.phase = service, job, context, state, phase
        self.completed = state["coverage"]["scanned"]
        self.deadline = 0

    def __call__(self):
        if time.monotonic() >= self.deadline:
            self.service.derived.get_snapshot(self.context["snapshot_id"])
            self.job.checkpoint(self.phase, self.completed, unit="steps")
            self.deadline = time.monotonic()+.1
            time.sleep(0)


def add_coverage(stats, row):
    value = coverage([row])
    stats["selected"] += 1
    for name in ("parsed", "partial", "unavailable", "pending"):
        stats[name] += value[name]
    stats["complete"] = stats["complete"] and value["complete"]
    stats["reasons"] = sorted(set(stats["reasons"]+value["reasons"]))


def scan(service, job, run, context):
    from ccwa.query.analysis_aggregate import statistics, error_groups, unknown_groups
    operation, options, path = (run["options"][name] for name in ("operation", "options", "path"))
    state, run_id = run["state"], run["id"]
    if run["done"]:
        return
    scope = restored_scope(context["scope"])
    check = Checkpoint(service, job, context, state)
    search_index = SearchIndex(service.derived)
    check()
    with service.cache.writer(run_id) as writer, FactReadSession(service.raw) as facts:
        with service.derived.read_session(), service.artifacts.annotation_reader(context["annotation_revision"]) as annotations_at:
            while True:
                records = read_records(service.raw, context, limit=16, before_ingest_seq=state["before"], facts=facts)
                if not records:
                    break
                annotations = annotations_at([r["step_id"] for r in records])
                with writer.batch() as batch:
                    for record in records:
                        check()
                        compact = operation in {"stats.get", "errors.list", "unknowns.list", "search.list"}
                        row, predicate, normalized, root = service.reads.project(record, context, compact,
                            annotation=annotations[record["step_id"]])
                        state["coverage"]["scanned"] += 1
                        matched = matches(predicate, scope, str(service.raw.catalog.source_id))
                        # Missing parse/membership cannot prove that a content filter excluded a step.
                        uncertain = normalized is None and any((scope.protocol, scope.provider, scope.model, scope.kind, scope.tool))
                        from ccwa.query.discovery_facets import match_state
                        uncertain = uncertain or (bool(scope.thread_id) and
                            match_state(predicate, scope, str(service.raw.catalog.source_id), normalized) is None)
                        if matched:
                            add_coverage(state["coverage"], row)
                        elif uncertain:
                            state["coverage"]["pending"] += 1
                            state["coverage"]["complete"] = False
                            state["coverage"]["reasons"] = sorted(set(state["coverage"]["reasons"] + ["filter_unknown"]))
                        if matched:
                            if operation == "stats.get":
                                statistics(batch, state, row, options)
                            elif operation == "unknowns.list":
                                from ccwa.analysis.radar import observe_headers
                                from ccwa.store.analysis_raw import inspect_raw
                                record = record | {"analysis_raw_failures": inspect_raw(service.raw, record, context, check, facts=facts)}
                                if record["analysis_raw_failures"]:
                                    state["coverage"].update(complete=False)
                                    counted = coverage([row])
                                    for field in ("parsed", "partial", "unavailable", "pending"):
                                        state["coverage"][field] -= counted[field]
                                    state["coverage"]["unavailable"] += 1
                                    state["coverage"]["reasons"] = sorted(set(state["coverage"]["reasons"]+["raw_integrity_or_gap"]))
                                observe_headers(batch, state, record, normalized)
                                unknown_groups(batch, state, row, record, normalized, options, context)
                            elif operation == "errors.list":
                                day = DayRef(record["source_id"], record["day"])
                                error_groups(service, batch, state, row, record, normalized or {}, day, root, context, check)
                            elif normalized:
                                day = DayRef(record["source_id"], record["day"])
                                if operation == "search.list":
                                    search(service, batch, state, row, normalized, day, root, options, context, check, search_index)
                                elif operation == "tools.result":
                                    tool_result(service, batch, state, row, record, normalized, day, root, options, path, context, check)
                                elif operation == "instructions.list":
                                    from ccwa.query.instruction_sources import extract
                                    extract(service, batch, state, row, normalized, day, root, context, check)
                        state["before"] = record["ingest_seq"]
                        check.completed = state["coverage"]["scanned"]
                    batch.save(state)
        with writer.batch() as batch:
            if state["coverage"]["pending"]:
                state["coverage"]["selected"] = None
            if operation == "tools.result":
                call, result = batch.get("internal", "call"), batch.get("internal", "result")
                if not call or not result or result["occurrence_id"] not in call["result_occurrences"] or call["tool_call_id"] not in result["paired_tool_call_ids"]:
                    raise AppError("not_found", details={"reason": "occurrence_not_in_call_scope"})
                state["summary"].update(tool_call_id=call["tool_call_id"], occurrence_id=result["occurrence_id"],
                    step_id=result["step_id"], part_id=result["part_id"], pairing_state=result["pairing_state"])
            batch.save(state, done=True)
        job.checkpoint("scan", state["coverage"]["scanned"], unit="steps")


def search(service, batch, state, row, parsed, day, root, options, context, check, index):
    summary = state["summary"]
    summary.setdefault("indexed_parts", 0)
    summary["indexed_parts"] += index.indexed_parts(day, root, step_id=row["step_id"], zones=options["zone"])
    summary.setdefault("excluded_parts", {"media": 0, "encrypted": 0, "redacted": 0, "signature": 0})
    if "_search_excluded" in parsed:
        for reason, count in parsed["_search_excluded"].items():
            summary["excluded_parts"][reason] += count
    else:
        for part in parsed["parts"]:
            reason = "media" if part["kind"] == "media" else part.get("payload", {}).get("visibility")
            if reason in summary["excluded_parts"]:
                summary["excluded_parts"][reason] += 1
    by_ref, ordinals = None, None
    for candidate in index.candidates(day, root, terms(options["q"], options["match"]), step_id=row["step_id"], zones=options["zone"]):
        check()
        if by_ref is None:
            parsed = service.derived.read_entity(day, "protocol", row["step_id"], root)["normalized"]
            by_ref = {item["ref"]["read_ref"]: item for item in part_index(parsed)}
            ordinals = {ref: ordinal for ordinal, ref in enumerate(by_ref)}
        item = by_ref[candidate["read_ref"]]
        ref = item["ref"]
        reader = Reader(lambda offset, length: service.derived.read_content(day, ref["read_ref"], root,
            offset, length)["text"], ref["unicode_chars"], check)
        chunks = lambda: index.chunks(day, root, candidate["read_ref"])
        for start, end in streaming_matches(chunks, options["q"], options["match"], checkpoint=check):
            check()
            begin = max(0, start-80)
            length = min(ref["unicode_chars"], end+80)-begin
            snippet = reader.peek(begin, length)
            key = f"{(1 << 63)-row['ingest_seq']:020}/{ordinals[ref['read_ref']]:010}/{start:020}/{end:020}"
            batch.put("items", key, {"step_id": row["step_id"], "source_id": row["source_id"],
                "session_id": row["session_id"], "client_session_id": row["client_session_id"],
                "thread_id": row["thread_id"],
                "part_id": ref["part_id"], "field": ref["field"], "zone": candidate["zone"],
                "start_char": start, "end_char": end, "snippet": snippet, **source_page(item["part"]["source_refs"]),
                "match_kind": options["match"], "read_link": service.reads.timeline.part_link(row["step_id"], ref, context["snapshot_id"])})


def tool_result(service, batch, state, row, record, parsed, day, root, options, path, context, check):
    item = service.reads.timeline.entity(record, context)
    if not item:
        return
    for call in item["calls"]:
        if call["tool_call_id"] == path.get("id"):
            batch.put("internal", "call", call)
    for result in item["results"]:
        if result["occurrence_id"] != options["occurrence_id"]:
            continue
        batch.put("internal", "result", result)
        ref = result["content_ref"]
        original = next((p for p in parsed["parts"] if p["part_id"] == result["part_id"]), None)
        state["summary"]["content"] = {"part_id": ref["part_id"], "field": ref["field"], "content_hash": ref["content_hash"],
            "total_chars": ref["unicode_chars"], "source_refs": original["source_refs"] if original else [],
            "read_link": service.reads.timeline.part_link(row["step_id"], ref, context["snapshot_id"])}
        # Nested media is already identified by the protocol parser. Never infer
        # a file type or fetch/decode a URL/base64 body in a query projection.
        prefixes = [(source["direction"], source["json_pointer"]+"/") for source in (original or {}).get("source_refs", [])
                    if source.get("json_pointer") is not None]
        media = [part for part in parsed["parts"] if part["kind"] == "media" and any(
            source["direction"] == direction and (source.get("json_pointer") or "").startswith(prefix)
            for source in part["source_refs"] for direction, prefix in prefixes)]
        if media:
            for ordinal, part in enumerate(media):
                payload = part["payload"]
                direction = part["source_refs"][0]["direction"]
                batch.put("result_media", f"{ordinal:020}", {"part_id": part["part_id"],
                    "media_type": payload.get("media_type"), "declared_mime": payload.get("declared_mime"),
                    "declared_size": payload.get("declared_size"), "source_refs": part["source_refs"],
                    "read_link": service.reads.timeline.part_link(row["step_id"], payload["location"], context["snapshot_id"]),
                    "raw_link": "/api/steps/"+row["step_id"]+"/raw?"+urlencode({"direction": direction,
                                                                                 "snapshot_id": context["snapshot_id"]})})
            state["summary"]["content"]["kind"] = "binary_reference"
            continue
        offset = 0
        for text in SearchIndex(service.derived).chunks(day, root, ref["read_ref"]):
            check()
            batch.text("result", offset, text)
            offset += len(text)

# feature_ids: TOOL-03, APP-04, NFR-11
"""Linear, disk-backed comparison; original positions and every change survive paging."""
import codecs
import hashlib
from itertools import zip_longest

from ccwa.analysis.compare import compare, special_characters, NORMALIZATION_VERSION
from ccwa.analysis.normalization import Reader, normalized_chunks
from ccwa.core.errors import AppError
from ccwa.core.ids import decode_step_id, DayRef
from ccwa.query.cursors import canonical
from ccwa.query.filtering import matches, coverage
from ccwa.query.projections import descriptors, part_index
from ccwa.query.reads import restored_scope
from ccwa.query.analysis_scan import Checkpoint
from ccwa.store.search import SearchIndex


def selected_parts(service, reference, part, context):
    if reference.startswith("st_"):
        record = service.raw.project_at(decode_step_id(reference), context)
        row, predicate, parsed, root = service.reads.project(record, context)
        if not matches(predicate, restored_scope(context["scope"]), str(service.raw.catalog.source_id)):
            raise AppError("not_found")
        if parsed is None:
            raise AppError("capability_unavailable", details={"state": "building"})
        if parsed["coverage"]["state"] in {"unsupported", "malformed"} or parsed["coverage"]["reasons"] or record["capture_state"] == "partial":
            raise AppError("source_unavailable", details={"reason": "comparison_requires_complete_input"})
        indexed = {(item["ref"]["part_id"], item["ref"]["field"]): item for item in part_index(parsed)}
        day = DayRef(record["source_id"], record["day"])
        found = False
        for descriptor in descriptors(reference, parsed, context["snapshot_id"]):
            selected = descriptor["part_id"] == part or (
                part == "system_and_tools" and descriptor["group"] in {"instructions", "tools"}) or (
                part in {"request", "response"} and descriptor["direction"] == part) or (
                {"system": "instructions", "tools": "tools", "parameters": "parameters"}.get(part) == descriptor["group"])
            if not selected:
                continue
            item = indexed[descriptor["part_id"], descriptor["field"]]
            payload = item["part"].get("payload", {})
            if item["part"]["kind"] == "media" or payload.get("visibility") in {"encrypted", "redacted", "signature"}:
                raise AppError("bad_parameter", details={"field": "part", "reason": "not_readable_text"})
            ref = item["ref"]
            found = True
            yield {"kind": item["part"]["kind"], "field": ref["field"], "role": descriptor["role"],
                "length": ref["unicode_chars"], "source_refs": item["part"]["source_refs"],
                "read_link": descriptor["read_link"]}, SearchIndex(service.derived).chunks(day, root, ref["read_ref"]), coverage([row])
        if not found:
            yield None, (), coverage([row])
    else:
        if service.snapshots is None:
            raise AppError("capability_unavailable", details={"required_capabilities": ["snapshots"]})
        snapshot_id = reference.removeprefix("snapshot:")
        snapshot = service.snapshots.get(snapshot_id)
        for section in snapshot["sections"]:
            selected = part in {"request", "all", "system_and_tools"} or section["part_id"] == part or (
                part == "system" and section["kind"] != "tool_definition") or (
                part == "tools" and section["kind"] == "tool_definition")
            if selected:
                def chunks(section_id=section["section_id"]):
                    decoder = codecs.getincrementaldecoder("utf-8")()
                    for raw in service.snapshots.iter_content(snapshot_id, section_id):
                        yield decoder.decode(raw)
                    yield decoder.decode(b"", final=True)
                yield {"kind": section["kind"], "field": section["field"], "role": None,
                    "length": section["unicode_chars"], "source_refs": section["source_refs"],
                    "read_link": f"/api/snapshots/{snapshot_id}/parts/{section['section_id']}"}, chunks(), coverage([])


def materialize(service, run, context, state, side, reference, part, check, writer):
    if side in state.get("inputs", {}):
        return
    offset, count, shape, counted = 0, 0, hashlib.sha256(), False
    with writer.batch() as batch:
        batch.clear_text(side)
        batch.clear("sections_"+side)
        with service.derived.read_session():
            for section, chunks, stats in selected_parts(service, reference, part, context):
                if not counted:
                    for name in ("selected", "scanned", "parsed", "partial", "unavailable", "pending"):
                        state["coverage"][name] += stats[name]
                    state["coverage"]["complete"] &= stats["complete"]
                    state["coverage"]["reasons"] = sorted(set(state["coverage"]["reasons"]+stats["reasons"]))
                    counted = True
                if section is None:
                    continue
                begin = offset
                for text in chunks:
                    check()
                    # All chunks stay bounded even if a snapshot source uses larger reads.
                    for start in range(0, len(text), 4096):
                        piece = text[start:start+4096]
                        batch.text(side, offset, piece)
                        offset += len(piece)
                metadata = section | {"start_char": begin, "end_char": offset}
                batch.put("sections_"+side, f"{count:020}", metadata)
                # Chunk identity is not a value identity; sections preserve type/boundary.
                shape.update(canonical([section["kind"], section["field"], offset-begin]))
                count += 1
        if count == 0:
            # An empty known system/tools section is comparable; a missing named part is not.
            if part not in {"system", "tools", "parameters"}:
                raise AppError("not_found", details={"field": "part"})
        state.setdefault("inputs", {})[side] = {"length": offset, "section_count": count, "shape": shape.hexdigest()}
        batch.save(state)
    check.completed = state["coverage"]["scanned"]


def sections(service, run_id, side):
    after = ""
    while rows := service.cache.rows(run_id, "sections_"+side, after=after, limit=100):
        for row in rows:
            yield row["data"]
        after = rows[-1]["key"]


def normalized_equal(service, run, state, check, enabled):
    same_shape, equal = True, True
    for first, second in zip_longest(sections(service, run["id"], "a"), sections(service, run["id"], "b")):
        if first is None or second is None:
            same_shape, equal = False, False
            continue
        same_type = (first["kind"], first["field"], first["role"]) == (second["kind"], second["field"], second["role"])
        same_shape &= same_type and first["length"] == second["length"]
        equal &= same_type
        if enabled:
            readers = {}
            for side, section in (("a", first), ("b", second)):
                readers[side] = Reader(lambda start, size, side=side, section=section: service.cache.texts(run["id"], side,
                    offset=section["start_char"]+start, length=size), section["end_char"]-section["start_char"], check)
            for a, b in zip_longest(normalized_chunks(readers["a"]), normalized_chunks(readers["b"]), fillvalue=""):
                check()
                equal &= a == b
    return same_shape, equal if enabled else state["raw_equal"] and same_shape


def comparison(service, job, run, context):
    with service.cache.writer(run["id"]) as writer:
        _comparison(service, job, run, context, writer)


def _comparison(service, job, run, context, writer):
    if run["done"]:
        return
    state, options = run["state"], run["options"]["options"]
    check = Checkpoint(service, job, context, state, "compare")
    for side in ("a", "b"):
        materialize(service, run, context, state, side, options[side], options["part"], check, writer)
    length = max(state["inputs"][side]["length"] for side in ("a", "b"))
    offset = state.get("compare_offset", 0)
    state.setdefault("raw_equal", True)
    while offset < length:
        check()
        a = service.cache.texts(run["id"], "a", offset=offset, length=4096)
        b = service.cache.texts(run["id"], "b", offset=offset, length=4096)
        value = compare(a, b, normalize_variables=False)
        with writer.batch() as batch:
            for number, change in enumerate(value["changes"]):
                for name in ("a_start", "a_end", "b_start", "b_end"):
                    limit = state["inputs"][name[0]]["length"]
                    change[name] = min(limit, change[name]+offset)
                batch.put("items", f"change/{offset:020}/{number:04}", {"kind": "change", **change})
            for side, text in (("a", a), ("b", b)):
                for item in special_characters(text, side):
                    item["offset_chars"] += offset
                    batch.put("items", f"special/{side}/{item['offset_chars']:020}", {"kind": "special_character", **item})
            state["raw_equal"] &= value["raw_equal"]
            offset += 4096
            state["compare_offset"] = offset
            batch.save(state)
    same_shape, normalized = normalized_equal(service, run, state, check, options["normalize"])
    with writer.batch() as batch:
        if not same_shape and state["raw_equal"]:
            batch.put("items", "structure", {"kind": "structure", "reason": "section_boundaries_differ"})
        state["summary"] = {"a_ref": options["a"], "b_ref": options["b"], "part": options["part"],
            "raw_equal": state["raw_equal"] and same_shape,
            "normalized_equal": normalized,
            "normalization_version": NORMALIZATION_VERSION, "algorithm": "bounded_positional_v1",
            "offset_basis": "concatenated_selected_sections", "sections": {side: state["inputs"][side]["section_count"] for side in ("a", "b")}}
        batch.save(state, done=True)
    job.checkpoint("compare", state["coverage"]["scanned"], unit="steps")

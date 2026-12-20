# feature_ids: TOOL-03, APP-04, NFR-11
"""Linear, disk-backed comparison; original positions and every change survive paging."""
import codecs
import hashlib
from itertools import zip_longest

from ccwa.analysis.compare import special_characters, NORMALIZATION_VERSION
from ccwa.analysis.alignment import aligned, ALGORITHM, section_gaps
from ccwa.analysis.normalization import Reader, normalized_chunks
from ccwa.core.errors import AppError
from ccwa.core.ids import decode_step_id, DayRef
from ccwa.query.cursors import canonical
from ccwa.query.filtering import matches, coverage
from ccwa.query.projections import descriptors, part_index
from ccwa.query.reads import restored_scope
from ccwa.query.timeline_projection import TOOL_EVIDENCE_LOST
from ccwa.query.analysis_scan import Checkpoint
from ccwa.store.search import SearchIndex


DEFINITIONS = "system_and_definitions"
# A frozen Responses request parsed by these versions can silently omit an
# entire empty namespace. Even inspecting every stored child cannot rule it out.
INCOMPLETE_RESPONSE_GROUPS = {"0.5.2", "0.5.3", "0.5.4"}


def definition_parts(parsed):
    """Select each top-level JSON object once. Check the full flattened tool list."""
    tools = parsed["request"]["tools"]
    selected, groups, index = set(), {}, 0
    for part in parsed["parts"]:
        if part["kind"] != "tool_definition":
            continue
        value, origins = part["payload"], part["source_refs"]
        if not origins or not (value.get("content") or {}).get("read_ref"):
            return None
        path = origins[0].get("json_pointer") or ""
        if "namespace_size" in value:
            if not path or path in groups or not value.get("name"):
                return None
            groups[path] = (value["name"], value["namespace_size"], 0)
            selected.add(part["part_id"])
            continue
        if value.get("namespace_description"):
            if path.removesuffix("/description") not in groups:
                return None
            continue
        if (index >= len(tools) or value.get("definition_index") != index
                or tools[index]["source_ref"] not in origins):
            return None
        tool = tools[index]
        index += 1
        if tool.get("namespace") is None:
            selected.add(part["part_id"])
            continue
        parent, _, ordinal = path.rpartition("/tools/")
        if parent not in groups:
            return None
        name, size, seen = groups[parent]
        if name != tool["namespace"] or ordinal != str(seen):
            return None
        groups[parent] = (name, size, seen + 1)
    if index != len(tools) or any(size != seen for _, size, seen in groups.values()):
        return None
    return selected


def selected_parts(service, reference, part, context, projections=None):
    if reference.startswith("st_"):
        cached = projections.get(reference) if projections is not None else None
        if cached is None:
            record = service.raw.project_at(decode_step_id(reference), context)
            cached = record, service.reads.project(record, context)
            if projections is not None:
                projections[reference] = cached
        record, (row, predicate, parsed, root) = cached
        if not matches(predicate, restored_scope(context["scope"]), str(service.raw.catalog.source_id)):
            raise AppError("not_found")
        if parsed is None:
            raise AppError("capability_unavailable", details={"state": "building"})
        parsed_state = parsed["coverage"]
        request_only = part in {"request", "system_and_tools", DEFINITIONS, "system", "tools", "parameters"}
        uploaded = (request_only and record["capture_state"] == "partial" and record["transport_end"] != "normal"
                    and record["body"]["request"]["capture_state"] == "complete"
                    and not set(parsed_state["reasons"]) - {"stream_open", "protocol_terminal_missing"})
        incomplete = parsed_state["reasons"] or record["capture_state"] != "complete"
        missing_tools = part in {"tools", "system_and_tools", DEFINITIONS} and any(
            entry["source_ref"]["direction"] == "request" and entry["reason_code"] in TOOL_EVIDENCE_LOST
            for entry in parsed["unknowns"])
        if (parsed_state["state"] in {"unsupported", "malformed"} or (incomplete and not uploaded)
                or (request_only and not parsed["request"]["containers"]) or missing_tools):
            raise AppError("source_unavailable", details={"reason": "comparison_requires_complete_input"})
        if (part in {"tools", "system_and_tools", DEFINITIONS} and parsed["protocol"] == "responses"
                and parsed["parser_version"] in INCOMPLETE_RESPONSE_GROUPS):
            raise AppError("source_unavailable", details={"reason": "comparison_requires_whole_definitions"})
        definitions = definition_parts(parsed) if part == DEFINITIONS else None
        if part == DEFINITIONS and definitions is None:
            raise AppError("source_unavailable", details={"reason": "comparison_requires_whole_definitions"})
        indexed = {(item["ref"]["part_id"], item["ref"]["field"]): item for item in part_index(parsed)}
        day = DayRef(record["source_id"], record["day"])
        found = False
        parts = descriptors(reference, parsed, context["snapshot_id"])
        if part == DEFINITIONS:
            # Chat system messages may follow the definitions in parser order.
            parts.sort(key=lambda d: d["group"] == "tools")
        for descriptor in parts:
            # The original definition includes the description and schema.
            # Do not also compare their extracted copies in this selection.
            if part == DEFINITIONS and descriptor["group"] == "tools" and descriptor["part_id"] not in definitions:
                continue
            selected = descriptor["part_id"] == part or (
                part in {"system_and_tools", DEFINITIONS} and descriptor["group"] in {"instructions", "tools"}) or (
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
        if part == DEFINITIONS:
            raise AppError("bad_parameter", details={"field": "part", "reason": "requires_recorded_steps"})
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


def materialize(service, state, side, part, sections, check, writer):
    if side in state.get("inputs", {}):
        return
    offset, count, shape, counted = 0, 0, hashlib.sha256(), False
    digest = hashlib.sha256()
    with writer.batch() as batch:
        batch.clear_text(side)
        batch.clear("sections_"+side)
        with service.derived.read_session():
            for section, chunks, stats in sections:
                if not counted:
                    for name in ("selected", "scanned", "parsed", "partial", "unavailable", "pending"):
                        state["coverage"][name] += stats[name]
                    state["coverage"]["complete"] &= stats["complete"]
                    state["coverage"]["reasons"] = sorted(set(state["coverage"]["reasons"]+stats["reasons"]))
                    counted = True
                if section is None:
                    continue
                begin = offset
                section_digest = hashlib.sha256()
                for text in chunks:
                    check()
                    # All chunks stay bounded even if a snapshot source uses larger reads.
                    for start in range(0, len(text), 4096):
                        piece = text[start:start+4096]
                        batch.text(side, offset, piece)
                        digest.update(piece.encode())
                        section_digest.update(piece.encode())
                        offset += len(piece)
                metadata = section | {"start_char": begin, "end_char": offset, "digest": section_digest.hexdigest()}
                batch.put("sections_"+side, f"{count:020}", metadata)
                # Chunk identity is not a value identity; sections preserve type/boundary.
                shape.update(canonical([section["kind"], section["field"], offset-begin]))
                count += 1
        if count == 0:
            # An empty known system/tools section is comparable; a missing named part is not.
            if part not in {"system", "tools", "parameters", "system_and_tools", DEFINITIONS}:
                raise AppError("not_found", details={"field": "part"})
        state.setdefault("inputs", {})[side] = {"length": offset, "section_count": count, "shape": shape.hexdigest(), "digest": digest.hexdigest()}
        batch.save(state)
    check.completed = state["coverage"]["scanned"]


def sections(reader, side):
    after = ""
    while rows := reader.rows("sections_"+side, after=after, limit=100):
        for row in rows:
            yield row["data"]
        after = rows[-1]["key"]


def normalized_equal(reader, state, check, enabled):
    same_shape, equal = True, True
    for first, second in zip_longest(sections(reader, "a"), sections(reader, "b")):
        check()
        if first is None or second is None:
            same_shape, equal = False, False
            continue
        same_type = (first["kind"], first["field"], first["role"]) == (second["kind"], second["field"], second["role"])
        same_shape &= same_type and first["length"] == second["length"]
        equal &= same_type
        if enabled and equal and first["digest"] != second["digest"]:
            readers = {}
            for side, section in (("a", first), ("b", second)):
                readers[side] = Reader(lambda start, size, side=side, section=section: reader.texts(side,
                    offset=section["start_char"]+start, length=size), section["end_char"]-section["start_char"], check, block_size=65536)
            for a, b in zip_longest(normalized_chunks(readers["a"]), normalized_chunks(readers["b"]), fillvalue=""):
                check()
                if a != b:
                    equal = False
                    break
    return same_shape, equal if enabled else state["raw_equal"] and same_shape


def comparison(service, job, run, context, projections=None):
    with service.cache.writer(run["id"]) as writer:
        _comparison(service, job, run, context, writer, projections)


def _comparison(service, job, run, context, writer, projections):
    if run["done"]:
        return
    state, options = run["state"], run["options"]["options"]
    if state.get("comparison_algorithm") != ALGORITHM:
        state.update(inputs={}, coverage=coverage([]), comparison_algorithm=ALGORITHM, aligned_done=False)
        with writer.batch() as batch:
            batch.clear("items")
            batch.save(state)
    check = Checkpoint(service, job, context, state, "compare")
    for side in ("a", "b"):
        sections = selected_parts(service, options[side], options["part"], context, projections)
        materialize(service, state, side, options["part"], sections, check, writer)
    state['raw_equal'] = state['inputs']['a']['digest'] == state['inputs']['b']['digest']
    if not state.get('aligned_done'):
        with writer.batch() as batch:
            batch.clear('items')
            limits = set()
            if not state['raw_equal']:
                changes = section_changes(writer, state, check, limits, separate=options["part"] == DEFINITIONS)
                for number, change in enumerate(changes):
                    batch.put('items', f'change/{number:020}', {'kind':'change', **change})
            for side in ('a','b'):
                for offset in range(0,state['inputs'][side]['length'],65536):
                    check()
                    for item in special_characters(writer.texts(side, offset, min(65536, state['inputs'][side]['length']-offset)), side):
                        item['offset_chars'] += offset
                        batch.put('items',f"special/{side}/{item['offset_chars']:020}",{'kind':'special_character',**item})
            state['alignment_limits'] = sorted(limits)
            state['aligned_done'] = True
            batch.save(state)
    same_shape, normalized = normalized_equal(writer, state, check, options["normalize"])
    with writer.batch() as batch:
        if not same_shape and state["raw_equal"]:
            batch.put("items", "structure", {"kind": "structure", "reason": "section_boundaries_differ"})
        state["summary"] = {"a_ref": options["a"], "b_ref": options["b"], "part": options["part"],
            "raw_equal": state["raw_equal"] and same_shape,
            "normalized_equal": normalized,
            "normalization_version": NORMALIZATION_VERSION, "algorithm": ALGORITHM,
            "alignment_limits": state["alignment_limits"],
            "offset_basis": "concatenated_selected_sections", "sections": {side: state["inputs"][side]["section_count"] for side in ("a", "b")}}
        batch.save(state, done=True)
    job.checkpoint("compare", state["coverage"]["scanned"], unit="steps")


def comparison_gaps(left, right, check, limits, separate):
    if not separate:
        yield from section_gaps(left, right, check, limits)
        return
    # Do not align a missing system instruction against the first tool.
    def boundary(keys):
        return next((i for i, key in enumerate(keys) if key[0] == "tool_definition"), len(keys))

    a, b = boundary(left), boundary(right)
    yield from section_gaps(left[:a], right[:b], check, limits)
    for i, j, k, stop in section_gaps(left[a:], right[b:], check, limits):
        yield i+a, j+a, k+b, stop+b


def section_changes(reader, state, check, limits, *, separate=False):
    keys, bounds = {}, {}
    for side in ("a", "b"):
        keys[side], bounds[side] = [], []
        for index, row in enumerate(sections(reader, side)):
            if index % 128 == 0:
                check()
            keys[side].append((row["kind"], row["field"], row["role"], row["digest"]))
            bounds[side].append(row["start_char"])
        bounds[side].append(state["inputs"][side]["length"])
    for i, j, k, stop in comparison_gaps(keys["a"], keys["b"], check, limits, separate):
        for first, second in zip_longest(range(i, j), range(k, stop)):
            check()
            readers, starts = {}, {}
            for side, index, end in (("a", first, j), ("b", second, stop)):
                start = bounds[side][end if index is None else index]
                length = 0 if index is None else bounds[side][index+1]-start
                starts[side] = start
                readers[side] = Reader(lambda offset, n, side=side, start=start:
                    reader.texts(side, offset=start+offset, length=n),
                    length, check, block_size=65536)
            for change in aligned(readers['a'], readers['b'], limits=limits):
                for side in ('a','b'):
                    change[side+'_start'] += starts[side]
                    change[side+'_end'] += starts[side]
                yield change

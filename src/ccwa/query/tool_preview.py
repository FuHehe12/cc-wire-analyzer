# feature_ids: TOOL-01, APP-04, NFR-11
"""Bounded inline tool evidence; complete contents retain frozen read links."""
from ccwa.core.text_boundary import grapheme_end
from ccwa.core.ids import decode_step_id, DayRef
from ccwa.query.cursors import canonical


def preview(service, context, step_id, ref, *, budget):
    key = decode_step_id(step_id)
    day, _ = service.raw.catalog.locate(key)
    root = next(item["generation_ref"] for item in context["cache_generation"]
                if item["source_id"] == str(day.source_id) and item["day"] == day.day.isoformat())
    size = ref["unicode_chars"]
    length = min(size, max(0, budget)) if size is not None else 0
    # Every Unicode scalar takes at least one serialized byte. Read only that
    # bounded candidate, then account for UTF-8 and JSON escaping exactly.
    value = service.derived.read_content(DayRef(day.source_id, day.day), ref["read_ref"], root, 0, min(size, length+1) if size is not None else 0)
    text = value["text"]
    low, high = 0, min(length, len(text))
    while low < high:
        middle = (low+high+1)//2
        if len(canonical(text[:middle]))-2 <= budget:
            low = middle
        else:
            high = middle-1
    text = text[:grapheme_end(text, low, complete=len(text) == value["total_chars"])]
    return {"text": text, "total_chars": value["total_chars"],
            "is_last": len(text) == value["total_chars"],
            "content_hash": value["content_hash"],
            "read_link": service.part_link(step_id, ref, context["snapshot_id"], offset=len(text))}


def detail(service, context, call, selected, gap, budget=0):
    def inline(step_id, ref):
        nonlocal budget
        value = preview(service, context, step_id, ref, budget=budget)
        budget = max(0, budget-(len(canonical(value["text"]))-2))
        return value
    return {"call": call_page(call, selected), "input": inline(call["step_id"], call["input_ref"]),
        "results": [r | {"content": inline(r["step_id"], r["content_ref"])} for r in selected],
        "result_return_gaps": [gap(call, r) for r in selected], "observed_only": True}



def detail_page(project, selected, limit, envelope):
    """Measure a complete page before charging for redundant continuation links."""
    def pending(data):
        fields = [data["input"]] + [r["content"] for r in data["results"]]
        return [field["read_link"] for field in fields if not field["is_last"]]

    data = project(selected)
    parts = pending(data)
    empty = envelope(data, [])
    if not parts:
        return empty
    # A short result can cost less than its second link in next.parts. The
    # UTF-8 length is a lower bound because JSON can still need escaping.
    room = limit - len(canonical(empty))
    raw_bytes = data["call"]["input_ref"]["utf8_bytes"] + sum(r["content_ref"]["utf8_bytes"] for r in selected)
    if raw_bytes <= room:
        filled = project(selected, room)
        if not pending(filled):
            complete = envelope(filled, [])
            if len(canonical(complete)) <= limit:
                return complete

    output = envelope(data, parts)
    # A partial page must retain the links and room for offset digit growth.
    remaining = limit - len(canonical(output)) - 32 * (len(selected) + 1)
    if remaining <= 0:
        return output
    data = project(selected, remaining)
    return envelope(data, pending(data))


def call_page(call, occurrences):
    """Occurrence IDs/evidence describe this page; count retains the whole scope."""
    part_ids = {result["part_id"] for result in occurrences}
    return call | {"result_occurrences": [result["occurrence_id"] for result in occurrences],
        "pairing_evidence": [e for e in call["pairing_evidence"]
            if any(ref.get("type") == "part" and ref["id"] in part_ids for ref in e["compared_refs"])],
        "result_occurrences_complete": len(occurrences) == call["visible_result_count"]}


def distinct_results(results):
    seen, selected = set(), []
    for result in results:
        key = result["duplicate_of"] or result["occurrence_id"]
        if key not in seen:
            seen.add(key)
            selected.append(result)
    return selected

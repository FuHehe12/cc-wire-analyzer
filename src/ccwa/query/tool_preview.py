# feature_ids: TOOL-01, APP-04, NFR-11
"""Bounded inline tool evidence; complete contents retain frozen read links."""
from ccwa.core.ids import decode_step_id, DayRef


def preview(service, context, step_id, ref, *, budget=2048):
    key = decode_step_id(step_id)
    day, _ = service.raw.catalog.locate(key)
    root = next(item["generation_ref"] for item in context["cache_generation"]
                if item["source_id"] == str(day.source_id) and item["day"] == day.day.isoformat())
    size = ref["unicode_chars"]
    length = min(size, budget//4) if size is not None else 0
    # Four bytes per Unicode scalar guarantees an upper bound independent of
    # language. Large results use the same frozen part reader as all other UI.
    value = service.derived.read_content(DayRef(day.source_id, day.day), ref["read_ref"], root, 0, length)
    return {"text": value["text"], "total_chars": value["total_chars"],
            "is_last": len(value["text"]) == value["total_chars"],
            "content_hash": value["content_hash"],
            "read_link": service.part_link(step_id, ref, context["snapshot_id"])}

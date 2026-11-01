"""A thinking block's signature is opaque even when its sibling text is plain."""
import pytest
from ccwa.query.projections import descriptors, search_occurrences

pytestmark = pytest.mark.unit


def test_signature_is_not_a_readable_thinking_preview_or_search_hit():
    def reference(field, text):
        return {"read_ref": field, "part_id": "thinking", "field": field,
                "content_hash": "a" * 64, "utf8_bytes": len(text.encode()), "unicode_chars": len(text)}
    content, signature = reference("content", "readable summary"), reference("signature_ref", "opaque-signature")
    normalized = {"coverage": {"state": "complete"}, "request": {"containers": [], "instructions": [], "tools": [], "parameters": []},
        "response": {"candidates": [{"index": 0, "containers": [
            {"container_id": "assistant", "parent_id": None, "raw_type": "message", "role": "assistant"}]}]},
        "parts": [{"part_id": "thinking", "kind": "reasoning", "container_id": "assistant", "ordinal": 0,
            "source_refs": [{"direction": "response"}],
            "payload": {"visibility": "plain", "content": content, "signature_ref": signature}}]}
    previews = []
    rows = descriptors("step", normalized, "snapshot", preview_reader=lambda ref, _: previews.append(ref["field"]) or "visible")
    assert [(row["field"], row["visibility"], row["preview"]) for row in rows] == [
        ("content", "plain", "visible"), ("signature_ref", "signature", None)]
    assert previews == ["content"]
    assert [hit["ref"]["field"] for hit in search_occurrences(normalized)] == ["content"]

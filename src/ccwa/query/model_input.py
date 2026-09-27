# feature_ids: TOOL-02, TOOL-06, NFR-07
"""Read complete referenced text and verify the hash before external execution."""
import codecs
import hashlib

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.query.projections import part_index


class ModelInput:
    def __init__(self, reads, snapshots):
        self.reads, self.snapshots = reads, snapshots

    def text(self, reference):
        if "prompt_snapshot_id" in reference:
            snapshot = self.snapshots.get(reference["prompt_snapshot_id"])
            matching = [item for item in snapshot["sections"] if item["part_id"] == reference["part_id"]
                and ("field" not in reference or item["field"] == reference["field"])]
            if len(matching) != 1:
                raise AppError("bad_parameter", details={"reason": "ambiguous_or_missing_part", "field": "field"})
            part = matching[0]
            decoder = codecs.getincrementaldecoder("utf-8")()
            def blocks():
                for value in self.snapshots.iter_content(reference["prompt_snapshot_id"], part["section_id"]):
                    decoded = decoder.decode(value)
                    for start in range(0, len(decoded), 65536):
                        yield decoded[start:start+65536]
                yield decoder.decode(b"", final=True)
            yield from self.verify(reference, part, blocks())
            return
        reads = self.reads
        context, *_ = reads.context("steps.get", {"_context": {"path": {"id": reference["step_id"]}}})
        try:
            record = reads.raw.project_at(reference["step_id"], context)
            normalized, generation = reads.normalized(record, context)
            if normalized is None:
                raise AppError("busy", details={"reason": "parsing_pending"})
            if reference.get("parser_version") and reference["parser_version"] != normalized["parser_version"]:
                raise AppError("revision_conflict")
            matching = [item for item in part_index(normalized) if item["ref"]["part_id"] == reference["part_id"]
                and ("field" not in reference or item["ref"]["field"] == reference["field"])]
            if len(matching) != 1:
                raise AppError("bad_parameter", details={"reason": "ambiguous_or_missing_part", "field": "field"})
            part = matching[0]
            if part["part"]["kind"] == "media" or part["part"].get("payload", {}).get("visibility") in {"encrypted", "redacted", "signature"}:
                raise AppError("bad_parameter", details={"reason": "readable_text_required"})
            ref, day = part["ref"], DayRef(record["source_id"], record["day"])
            def blocks():
                for offset in range(0, ref["unicode_chars"], 16384):
                    reads.derived.get_snapshot(context["snapshot_id"])
                    yield reads.derived.read_content(day, ref["read_ref"], generation, offset,
                        min(16384, ref["unicode_chars"]-offset))["text"]
            yield from self.verify(reference, ref, blocks())
        finally:
            reads.derived.release_snapshot(context["snapshot_id"])

    @staticmethod
    def verify(reference, metadata, blocks):
        if reference["text_sha256"] != metadata["content_hash"]:
            raise AppError("revision_conflict", details={"reason": "part_hash_changed"})
        total = metadata["unicode_chars"]
        if total is None:
            raise AppError("bad_parameter", details={"reason": "readable_text_required"})
        start = reference.get("offset_chars", 0)
        end = start+reference.get("length_chars", total-start)
        if not 0 <= start < end <= total:
            raise AppError("range_invalid")
        position, digest = 0, hashlib.sha256()
        for block in blocks:
            digest.update(block.encode("utf-8"))
            left, right = max(0, start-position), min(len(block), end-position)
            if left < right:
                yield block[left:right]
            position += len(block)
        if position != total or digest.hexdigest() != metadata["content_hash"]:
            raise AppError("integrity_failed", details={"reason": "part_content_changed"})

# feature_ids: TOOL-04, REC-04
"""Explicit raw-integrity observations for the coverage radar, bounded wire reads."""
from ccwa.core.errors import AppError
from ccwa.store.read_session import FactReadSession
from contextlib import nullcontext


def inspect_raw(raw, record, context, checkpoint, *, facts=None):
    watermark = next(value["commit_seq"] for value in context["commit_seq"]
        if value["source_id"] == record["source_id"] and value["day"] == record["day"])
    failures = []
    with (nullcontext(facts) if facts is not None else FactReadSession(raw)) as facts:
        for direction in ("request", "response"):
            try:
                for _ in facts.iter_wire(record["step_id"], direction, watermark):
                    checkpoint()
            except AppError as error:
                if error.code not in {"integrity_failed", "raw_range_missing"}:
                    raise
                failures.append({"direction": direction, "code": error.code})
    return failures

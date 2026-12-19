# feature_ids: SEQ-01, SEQ-02
"""dsh explicit session, parent-session, and compaction headers."""
from dataclasses import replace
from ccwa.timeline.signals.common import headers


def extract(step, reader):
    out = list(headers(step, {
        "x-deepseek-harness-session-id": "session",
        "x-deepseek-harness-parent-session-id": "parent_session",
        "x-deepseek-harness-compact": "compact",
    }))
    if not step.client_version:
        return tuple(
            replace(s, confidence="unresolved") if s.type in {"parent_session", "compact"} else s
            for s in out
        )
    sessions = {s.value for s in out if s.type == "session"}
    parents = {s.value for s in out if s.type == "parent_session"}
    if len(sessions) != 1 or len(parents) > 1 or parents & sessions:
        out = [replace(s, confidence="unresolved") if s.type == "parent_session" else s for s in out]
    return tuple(out)

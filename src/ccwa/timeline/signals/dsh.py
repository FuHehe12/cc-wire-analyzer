# feature_ids: SEQ-01, SEQ-02
"""dsh reports sessions; no parent or executor is invented from that value."""
from ccwa.timeline.signals.common import headers

VERIFIED = frozenset({"0.1.5-rc.1"})


def extract(step, reader):
    return headers(step, {"x-deepseek-harness-session-id": "session"})

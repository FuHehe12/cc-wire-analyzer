# feature_ids: SEQ-01, SEQ-02
"""dsh reports sessions; no parent or executor is invented from that value."""
from ccwa.timeline.signals.common import headers

def extract(step, reader):
    # Explicit header identities are facts; verified wording templates and the
    # adapter's rc.2 wire version are registered only in kinds.CLIENT_TITLES.
    return headers(step, {"x-deepseek-harness-session-id": "session"})

# feature_ids: SEQ-01, SEQ-02
"""Explicit, versioned client adapters; no client-local log readers."""
from ccwa.timeline.signals.claude import extract as claude
from ccwa.timeline.signals.opencode import extract as opencode
from ccwa.timeline.signals.dsh import extract as dsh


def extract(step, reader):
    adapter = {"claude": claude, "claude_code": claude, "opencode": opencode, "dsh": dsh}.get(step.client)
    return adapter(step, reader) if adapter else ()

# feature_ids: SEQ-02
"""Retain duplicate header signals so contradictory identities remain visible."""
from ccwa.protocol.types import freeze
from ccwa.timeline.types import IdentitySignal


def headers(step, mapping):
    out = []
    for item in step.parsed.client_signals:
        name = item.get("name")
        value = item.get("value")
        if name in mapping and isinstance(value, str) and value:
            out.append(IdentitySignal(mapping[name], value, step.identity_scope,
                        freeze({"step_id": step.step_id, "header_index": item.get("header_index"), "name": name}),
                        step.client, step.client_version))
    return tuple(out)

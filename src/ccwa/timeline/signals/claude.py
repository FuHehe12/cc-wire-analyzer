# feature_ids: SEQ-01, SEQ-02
"""CC billing/header facts; verified template versions are explicitly listed."""
from dataclasses import replace
import re
from ccwa.timeline.content import system_texts, MissingContent
from ccwa.timeline.signals.common import headers
from ccwa.timeline.types import IdentitySignal

VERIFIED = frozenset({"2.1.220", "2.1.238", "2.1.251", "2.1.258", "2.1.260", "2.1.268", "2.1.280"})
# 261104 isolated 2.1.296 Explore runs: all three child actors carried this
# header on both requests; parent requests did not. This verifies only the
# header's subagent meaning, not billing, reminder or auxiliary templates.
AGENT_HEADER_SUBAGENT_VERSIONS = frozenset({"2.1.296"})


def extract(step, reader):
    out = list(headers(step, {"x-claude-code-session-id": "session", "x-claude-code-agent-id": "actor",
                             "x-claude-code-parent-agent-id": "parent_executor"}))
    if step.client_version in AGENT_HEADER_SUBAGENT_VERSIONS:
        out.extend(replace(signal, type="subagent", value="true")
                   for signal in tuple(out) if signal.type == "actor")
    try:
        texts = system_texts(step.parsed, reader)
    except MissingContent:
        texts = []  # Header identities remain facts even when text was evicted.
    if texts:
        text, refs = texts[0]
        if text.lower().startswith("x-anthropic-billing-header:"):
            values = dict(re.findall(r"\b(cc_[a-z_]+)=([^;\s]+)", text))
            for name, target in (("cc_is_subagent", "subagent"), ("cc_entrypoint", "entrypoint"), ("cc_version", "version")):
                if name in values:
                    out.append(IdentitySignal(target, values[name], step.identity_scope, refs[0] if refs else None,
                               step.client, step.client_version, confidence="reported" if step.client_version in VERIFIED else "unresolved"))
    return tuple(out)

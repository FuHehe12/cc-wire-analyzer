# feature_ids: SEQ-01, SEQ-02
"""Claude Code header and billing identity facts under the latest-client baseline."""
from dataclasses import replace
import re
from ccwa.timeline.content import system_texts, MissingContent
from ccwa.timeline.signals.common import headers
from ccwa.timeline.types import IdentitySignal


def extract(step, reader):
    out = list(headers(step, {"x-claude-code-session-id": "session", "x-claude-code-agent-id": "actor",
                             "x-claude-code-parent-agent-id": "parent_executor"}))
    known = step.client in {"claude", "claude_code"} and bool(step.client_version)
    if known:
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
                               step.client, step.client_version, confidence="reported" if known else "unresolved"))
    return tuple(out)

# feature_ids: CON-01, SEQ-01
"""Observed public user-agent identities; route hints are not identity evidence."""
import re


def wire_client(agent):
    for name, pattern in (("claude_code", r"^claude-cli/([A-Za-z0-9.+-]{1,80})(?:\s|$)"),
                          ("opencode", r"^opencode/(?:latest/)?([A-Za-z0-9.+-]{1,80})(?:/cli)?(?:\s|$)"),
                          ("dsh", r"^(?:dsh|deepseek-harness)/([A-Za-z0-9.+-]{1,80})(?:\s|$)")):
        match = re.match(pattern, agent, re.I)
        if match:
            return name, match[1]
    return "unknown", None


def wire_protocol(path):
    path = path.split("?", 1)[0].rstrip("/")
    return next((protocol for suffix, protocol in (("/messages", "messages"),
        ("/chat/completions", "chat"), ("/responses", "responses")) if path.endswith(suffix)), None)

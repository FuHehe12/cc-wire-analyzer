# feature_ids: PRO-02, PRO-04
"""Security projection only. Public RequestKind belongs to timeline."""
import json
import re

from ccwa.protocol.known import SECURITY_HINTS
from ccwa.protocol.origin import pointer
from ccwa.protocol.types import SpecialRequest, freeze


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(v.get("text", "") for v in value if isinstance(v, dict) and isinstance(v.get("text"), str))
    return ""


def _entries(text):
    entries = []
    for line in text.splitlines():
        token = None
        try:
            value = json.loads(line)
            if isinstance(value, dict) and len(value) == 1:
                token, argument = next(iter(value.items()))
                if not isinstance(argument, str):
                    argument = json.dumps(argument, ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
        if token is None:
            match = re.match(r"^(User|Assistant|System):\s*(.*)$|^((?:[A-Z][a-z0-9]+){1,4}|mcp__[A-Za-z0-9_-]+)\s+(\S.*)$", line)
            if match:
                token = match[1].lower() if match[1] else match[3]
                argument = match[2] if match[1] else match[4]
                if token in {"This", "That", "The", "If", "When", "You", "Your", "For", "Please", "Here", "There"}:
                    token = None
        if token is not None:
            entries.append([token, argument])
        elif entries:
            entries[-1][1] += "\n" + (line[2:] if line.startswith("  ") else line)
    return entries


def extract_special(b, request_doc):
    if request_doc is None or not isinstance(request_doc.value, dict):
        return None
    value = request_doc.value
    # A structurally located system instruction AND final user transcript are
    # required. Identical tags in normal conversation are not an approval record.
    system = _text(value.get("system", value.get("instructions")))
    system_path = "/system" if "system" in value else "/instructions"
    messages = value.get("messages", value.get("input", []))
    if not isinstance(messages, list):
        return None
    root = "/messages" if "messages" in value else "/input"
    if not any(hint in system[:2000].lower() for hint in SECURITY_HINTS):
        found = [(i, _text(m.get("content"))) for i, m in enumerate(messages)
                 if isinstance(m, dict) and m.get("role") in {"system", "developer"}]
        found = [(i, text) for i, text in found if any(hint in text[:2000].lower() for hint in SECURITY_HINTS)]
        if not found:
            return None
        i, system = found[0]
        system_path = pointer(root, i) + "/content"
    users = [(i, _text(m.get("content"))) for i, m in enumerate(messages)
             if isinstance(m, dict) and m.get("role") == "user"]
    if not users or not re.match(r"^\s*<transcript>", users[-1][1]):
        return None
    index, text = users[-1]
    inner = text.split("<transcript>", 1)[1].split("</transcript>", 1)[0]
    entries = _entries(inner)
    source = request_doc.ref(pointer(root, index) + "/content")
    pid = b.identity("request", "/special/security")
    action, arguments = entries[-1] if entries else (None, None)
    response_text, refs = [], [request_doc.ref(system_path), source]
    for state in b.parts.values():
        if state.kind == "text" and b.containers[state.container_id]["direction"] == "response":
            response_text.extend(state.text.get("content", []))
            refs.extend(state.refs)
    response_text = "".join(response_text)
    severity_match = re.search(r"<severity>\s*(\d{1,3})(?!\d)", response_text, re.I)
    severity = int(severity_match[1]) if severity_match and int(severity_match[1]) <= 100 else None
    block_match = re.search(r"<block>\s*(yes|no)\b", response_text, re.I)
    verdict = ("block" if block_match[1].lower() == "yes" else "allow") if block_match else None
    if verdict is None and severity is not None:
        verdict = "block" if severity >= 50 else "allow"
    reasons = []
    for field in ("reason", "category"):
        match = re.search(r"<" + field + r">\s*([^<]*)", response_text, re.I)
        if match:
            reasons.append(b.content(pid, field, match[1].strip()))
    materials = [freeze({"kind": "rules", "source_ref": request_doc.ref(system_path),
                         "unicode_chars": len(system), "utf8_bytes": len(system.encode())}),
                 freeze({"kind": "transcript", "source_ref": source,
                         "unicode_chars": len(inner), "utf8_bytes": len(inner.encode()),
                         "entry_count": len(entries)})]
    if len(users) > 1:
        first, context = users[0]
        materials.append(freeze({"kind": "submitted_context", "source_ref": request_doc.ref(pointer(root, first) + "/content"),
                                 "unicode_chars": len(context), "utf8_bytes": len(context.encode())}))
    return SpecialRequest("security", "2026-09-27.1", action,
                          b.content(pid, "arguments", arguments) if arguments is not None else None,
                          verdict, severity, tuple(reasons), tuple(materials), tuple(refs),
                          "complete" if verdict is not None else "missing_verdict")

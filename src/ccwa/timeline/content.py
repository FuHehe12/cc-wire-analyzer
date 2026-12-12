# feature_ids: SEQ-01, SEQ-02
"""Read normalized content through an injected reader, never from raw files."""
from collections.abc import Mapping
from decimal import Decimal
import hashlib
import json
import re

from ccwa.protocol.types import ContentRef, to_dict


class MissingContent(Exception):
    pass


def reader_for(steps, reader=None):
    if reader is not None:
        return reader
    chunks = {}
    for step in steps:
        chunks.update(step.parsed.content or {})

    def read(ref):
        if ref.read_ref not in chunks:
            raise MissingContent(ref.read_ref)
        return b"".join(chunks[ref.read_ref])
    return read


def read_text(ref, reader):
    if not isinstance(ref, ContentRef):
        return ""
    return reader(ref).decode("utf-8", "strict")


def parameters(parsed, reader):
    result = {}
    for param in parsed.request.parameters:
        value = param.value
        if hasattr(value, "get") and isinstance(value.get("content"), ContentRef):
            value = json.loads(read_text(value["content"], reader))
        result[param.path] = value
    return result


def parts_in(parsed, direction):
    boxes = parsed.request.containers if direction == "request" else tuple(
        box for candidate in parsed.response.candidates for box in candidate.containers)
    index = {p.part_id: p for p in parsed.parts}
    return [(box, index[pid]) for box in boxes for pid in box.part_ids if pid in index]


def system_texts(parsed, reader):
    wanted = set(parsed.request.instructions)
    return [(read_text(part.payload.get("content"), reader), part.source_refs)
            for box, part in parts_in(parsed, "request") if box.container_id in wanted and part.kind == "text"]


def user_parts(parsed, part_ids=None):
    return [part for box, part in parts_in(parsed, "request") if box.role == "user" and part.kind == "text"
            and (part_ids is None or part.part_id in part_ids)]


def call_identifier(part):
    value = part.payload.get("call_id")
    return value if isinstance(value, str) and value else None


def normalized_part(part, reader, *, content=True):
    result = {"kind": part.kind}
    for key in ("call_id", "name", "namespace", "execution", "visibility", "error_marker", "media_type"):
        if key in part.payload:
            result[key] = to_dict(part.payload[key]) if key == "call_id" and isinstance(part.payload[key], (tuple, Mapping)) else part.payload[key]
    for key in ("content", "arguments", "signature_ref", "location"):
        ref = part.payload.get(key)
        if isinstance(ref, ContentRef):
            if key == "arguments" and "parsed_arguments" in part.payload and part.payload.get("argument_error") is None:
                # JSON whitespace/key order differs between streamed tool output
                # and the client's next request. Preserve raw refs, compare meaning.
                canonical = json.dumps(json_numbers(to_dict(part.payload["parsed_arguments"])), ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":"))
                data = canonical.encode("utf-8")
                result[key] = canonical if content else (len(data), hashlib.sha256(data).hexdigest())
            elif content:
                result[key] = reader(ref).decode("utf-8")
            else:
                result[key] = (ref.utf8_bytes, ref.content_hash)
    return result


def json_numbers(value):
    """JSON has a number type, not separate integer/float semantics.

    Canonicalize only exactly integral finite floats. Booleans, strings and
    non-integral numbers retain their distinct JSON representation.
    """
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [json_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: json_numbers(item) for key, item in value.items()}
    return value


def js_echo(value):
    """Project only the outgoing argument to the integer a JS echo would carry."""
    if type(value) is int and abs(value) > 2**53:
        try:
            rounded = float(value)
        except OverflowError:
            return value
        # JSON.stringify uses ordinary decimal notation below 1e21. Larger
        # numbers return through our JSON float parser before json_numbers.
        return int(Decimal(repr(rounded))) if abs(rounded) < 1e21 else int(rounded)
    if isinstance(value, list):
        return [js_echo(item) for item in value]
    if isinstance(value, dict):
        return {key: js_echo(item) for key, item in value.items()}
    return value


def sequence(parsed, direction, reader, *, content=True, candidate=0):
    pairs = parts_in(parsed, direction)
    allowed = None
    if direction == "response":
        allowed = {c.container_id for c in parsed.response.candidates[candidate].containers} if len(parsed.response.candidates) > candidate else set()
    grouped = []
    previous = None
    for box, part in pairs:
        if box.parent_id is not None or box.role in {"system", "developer"}:
            continue
        if allowed is not None and box.container_id not in allowed:
            continue
        # Preserve containers, role, item type and part order; no ambiguous concat.
        if box.container_id != previous:
            grouped.append({"role": box.role, "raw_type": box.raw_type, "parts": []})
            previous = box.container_id
        if parsed.protocol == "chat" and empty_chat_scalar(part):
            continue
        value = normalized_part(part, reader, content=content)
        grouped[-1]["parts"].append((chat_order(part), value) if parsed.protocol == "chat" else value)
    if parsed.protocol == "chat":
        # content, reasoning_content and tool_calls are independent JSON fields.
        # Arrival order is retained in raw evidence, not treated as object order.
        for group in grouped:
            group["parts"] = [value for _, value in sorted(group["parts"], key=lambda pair: pair[0])]
    return grouped


def empty_chat_scalar(part):
    ref = part.payload.get("content")
    return (part.kind in {"text", "reasoning"} and isinstance(ref, ContentRef) and ref.unicode_chars == 0
        and any(re.search(r"/(?:content|reasoning_content|reasoning)$", source.json_pointer or "") for source in part.source_refs))


def chat_order(part):
    for source in part.source_refs:
        pointer = source.json_pointer or ""
        call = re.search(r"/tool_calls/(\d+)(?:/|$)", pointer)
        if call:
            return 2, int(call[1])
        if re.search(r"/(?:reasoning_content|reasoning)$", pointer):
            return 1, 0
    return 0, 0  # Preserve order within the content array, including media.


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

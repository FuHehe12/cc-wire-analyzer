# feature_ids: CON-03, NFR-05
"""Patch one JSON field without rewriting unrelated bytes or newline styles."""
import json
from dataclasses import dataclass

from ccwa.core.errors import AppError

MISSING = object()


@dataclass(frozen=True)
class Member:
    key: str
    start: int
    value_start: int
    end: int


def document(raw: bytes):
    try:
        text = raw.decode("utf-8-sig")
        def unique(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("Duplicate JSON member")
                result[key] = value
            return result
        value = json.loads(text, object_pairs_hook=unique)
        if not isinstance(value, dict):
            raise ValueError
        return text, value
    except (ValueError, UnicodeError, RecursionError):
        raise AppError("client_config_invalid") from None


def members(text: str, start: int = 0) -> tuple[list[Member], int]:
    decoder = json.JSONDecoder()
    position = start
    while text[position].isspace():
        position += 1
    if text[position] != "{":
        raise AppError("client_config_invalid")
    position += 1
    result = []
    while True:
        while text[position].isspace():
            position += 1
        if text[position] == "}":
            return result, position
        begin = position
        key, position = decoder.raw_decode(text, position)
        while text[position].isspace():
            position += 1
        if text[position] != ":":
            raise AppError("client_config_invalid")
        position += 1
        while text[position].isspace():
            position += 1
        value_start = position
        _, end = decoder.raw_decode(text, position)
        result.append(Member(key, begin, value_start, end))
        position = end
        while text[position].isspace():
            position += 1
        if text[position] == ",":
            position += 1
        elif text[position] != "}":
            raise AppError("client_config_invalid")


def field_value(raw: bytes, keys=("env", "ANTHROPIC_BASE_URL")):
    _, value = document(raw)
    for key in keys:
        if not isinstance(value, dict):
            raise AppError("client_config_invalid")
        if key not in value:
            return MISSING
        value = value[key]
    return value


def patch_field(raw: bytes, keys: tuple[str, ...], expected, replacement) -> bytes:
    text, value = document(raw)
    current = field_value(raw, keys)
    if current != expected:
        raise AppError("config_changed")
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""

    def encode(data):
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    def change(start, remaining):
        fields, close = members(text, start)
        match = next((item for item in fields if item.key == remaining[0]), None)
        if len(remaining) > 1 and match is not None:
            return change(match.value_start, remaining[1:])
        if match is None:
            if replacement is MISSING:
                return text
            addition = replacement
            for key in reversed(remaining[1:]):
                addition = {key: addition}
            content = encode(remaining[0]) + ": " + encode(addition)
            newline = "\r\n" if "\r\n" in text else "\n"
            if fields:
                previous = fields[-1]
                prefix = text[text.rfind("\n", start, previous.start)+1:previous.start]
                indent = prefix if prefix.isspace() else ""
                separator = "," + (newline + indent if "\n" in text[start:close] else " ")
                return text[:previous.end] + separator + content + text[previous.end:]
            return text[:close] + content + text[close:]
        if replacement is not MISSING:
            return text[:match.value_start] + encode(replacement) + text[match.end:]
        index = fields.index(match)
        if index + 1 < len(fields):
            return text[:match.start] + text[fields[index+1].start:]
        if index:
            return text[:fields[index-1].end] + text[match.end:]
        return text[:match.start] + text[match.end:]

    result = bom + change(0, keys).encode("utf-8")
    document(result)
    return result

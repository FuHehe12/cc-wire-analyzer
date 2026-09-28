# feature_ids: PRO-02, PRO-04
"""Token byte ranges and SSE data-line mappings, never character offsets."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from ccwa.protocol.types import OriginRef, ParseStop, PARSER_VERSION


def pointer(parent, key):
    return parent + "/" + str(key).replace("~", "~0").replace("/", "~1")


def merge_spans(spans):
    result = []
    for start, end in sorted(set(spans)):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return tuple(result)


@dataclass(frozen=True)
class SourceMap:
    segments: tuple
    # Local JSON bytes -> decoded body bytes, one entry per SSE data line.
    pieces: tuple[tuple[int, int, int], ...]
    event_index: int | None = None
    event_span: tuple[int, int] | None = None
    ready_arrival: int | None = None

    def ref(self, key, direction, span, path=None, operation="finalize"):
        decoded, raw, arrivals, mapping = [], [], [], "exact"
        mapped = 0
        for local_start, local_end, body_start in self.pieces:
            start, end = max(span[0], local_start), min(span[1], local_end)
            if start >= end:
                continue
            mapped += end - start
            first, last = body_start + start - local_start, body_start + end - local_start
            decoded.append((first, last))
            for segment in self.segments:
                lo, hi = max(first, segment.offset), min(last, segment.offset + len(segment.data))
                if lo >= hi:
                    continue
                arrivals.append(segment.arrival_seq)
                if segment.mapping == "exact":
                    base = segment.raw_spans[0][0]
                    raw.append((base + lo - segment.offset, base + hi - segment.offset))
                else:
                    mapping = "reconstructed" if segment.mapping == "reconstructed" or mapping == "reconstructed" else "dependency"
                    raw.extend(segment.raw_spans)
        if mapping == "exact" and mapped < span[1] - span[0]:
            mapping = "reconstructed"
        extent = (min(x[0] for x in decoded), max(x[1] for x in decoded)) if decoded else self.event_span
        arrival = self.ready_arrival if self.ready_arrival is not None else (None if None in arrivals else max(arrivals, default=None))
        return OriginRef(key, direction, PARSER_VERSION, path, self.event_index,
                         extent, merge_spans(raw), arrival, mapping, operation)


class Document:
    """JSON parser recording original token spans including escaped spellings."""
    def __init__(self, data: bytes, source: SourceMap, key, direction, limits):
        self.data, self.source, self.key, self.direction = data, source, key, direction
        self.spans, self.duplicates = {}, []
        self.limits, self.pos = limits, 0
        # Conservative bound includes decoded unicode, JSON containers, token map.
        self.estimated_memory = len(data) * 8
        if self.estimated_memory > limits.memory_bytes:
            raise ParseStop("memory_budget_exceeded")
        try:
            data.decode("utf-8", "strict")
            self.value = self._value("", 0)
            self._ws()
            if self.pos != len(data):
                raise ValueError("trailing_json")
        except (ValueError, UnicodeError, RecursionError):
            raise ParseStop("malformed_json") from None

    def ref(self, path="", operation="finalize"):
        actual = path
        while actual not in self.spans and actual:
            actual = actual.rsplit("/", 1)[0]
        ref = self.source.ref(self.key, self.direction, self.spans.get(actual, (0, len(self.data))),
                              path, operation)
        if actual != path:
            from dataclasses import replace
            ref = replace(ref, mapping="reconstructed")
        return ref

    def _ws(self):
        while self.pos < len(self.data) and self.data[self.pos] in b" \t\r\n":
            self.pos += 1

    def _string(self):
        start = self.pos
        self.pos += 1
        while self.pos < len(self.data):
            char = self.data[self.pos]
            self.pos += 1
            if char == 92:
                self.pos += 1
            elif char == 34:
                value = json.loads(self.data[start:self.pos])
                # JSON permits lone surrogates; they cannot form valid UTF-8 refs.
                value.encode("utf-8", "strict")
                return value
        raise ValueError("unterminated_string")

    def _value(self, path, depth):
        if depth > self.limits.json_depth:
            raise ParseStop("json_depth_exceeded")
        self._ws()
        start = self.pos
        if start >= len(self.data):
            raise ValueError("unexpected_eof")
        char = self.data[self.pos]
        if char == 34:
            value = self._string()
        elif char in (123, 91):
            is_object = char == 123
            end = 125 if is_object else 93
            value = {} if is_object else []
            self.pos += 1
            self._ws()
            if self.pos < len(self.data) and self.data[self.pos] != end:
                while True:
                    if is_object:
                        self._ws()
                        if self.data[self.pos:self.pos + 1] != b'"':
                            raise ValueError("object_key")
                        key = self._string()
                        self._ws()
                        if self.data[self.pos:self.pos + 1] != b":":
                            raise ValueError("colon")
                        self.pos += 1
                    else:
                        key = len(value)
                    child = pointer(path, key)
                    if is_object and key in value:
                        self.duplicates.append(child)
                    item = self._value(child, depth + 1)
                    if is_object:
                        value[key] = item
                    else:
                        value.append(item)
                    self._ws()
                    if self.data[self.pos:self.pos + 1] != b",":
                        break
                    self.pos += 1
            if self.data[self.pos:self.pos + 1] != bytes([end]):
                raise ValueError("unclosed_container")
            self.pos += 1
        else:
            match = re.match(rb'(?:true|false|null|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)',
                             self.data[self.pos:])
            if not match:
                raise ValueError("json_scalar")
            token = match.group()
            value = json.loads(token)
            if isinstance(value, float):
                import math
                if not math.isfinite(value):
                    raise ValueError("nonfinite_number")
            self.pos += len(token)
        self.estimated_memory += 256 + len(path) * 4
        if self.estimated_memory > self.limits.memory_bytes:
            raise ParseStop("memory_budget_exceeded")
        self.spans[path] = (start, self.pos)
        return value

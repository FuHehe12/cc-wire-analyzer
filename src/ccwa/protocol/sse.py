# feature_ids: PRO-01, PRO-04
"""Incremental WHATWG SSE framing, preserving incomplete tails separately."""
from __future__ import annotations

from dataclasses import dataclass
from ccwa.protocol.origin import SourceMap
from ccwa.protocol.types import ParseStop, ParserLimits


def latest_arrival(values):
    items = list(values)
    return None if None in items else max(items, default=None)


@dataclass(frozen=True)
class WireEvent:
    data: bytes
    name: str | None
    source: SourceMap
    complete: bool = True


class SSEDecoder:
    def __init__(self, limits: ParserLimits | None = None):
        self.limits = limits or ParserLimits()
        self.buffer = bytearray()
        self.offset = 0
        self.event_start = 0
        self.index = 0
        self.name = None
        self.data = []
        self.pieces = []
        self.data_size = 0
        self.segments = []
        self.first = True
        self.reasons = []
        self.scan = 0

    def feed(self, segment):
        if segment.offset != self.offset + len(self.buffer):
            raise ParseStop("decoded_gap")
        self.buffer.extend(segment.data)
        self.segments.append(segment)
        return self._lines(False)

    def finish(self):
        events = self._lines(True)
        if self.buffer or self.data or self.name is not None:
            self.reasons.append("sse_tail_incomplete")
            try:
                bytes(self.buffer).decode("utf-8", "strict")
            except UnicodeError:
                self.reasons.append("utf8_tail_incomplete")
            source = SourceMap(tuple(self.segments), tuple(self.pieces), self.index,
                               (self.event_start, self.offset + len(self.buffer)),
                               latest_arrival(s.arrival_seq for s in self.segments))
            events.append(WireEvent(b"\n".join(self.data) + bytes(self.buffer), self.name, source, False))
        return events

    def _lines(self, eof):
        result = []
        while self.buffer:
            pos = next((i for i in range(self.scan, len(self.buffer)) if self.buffer[i] in (10, 13)), None)
            if pos is None or (self.buffer[pos] == 13 and pos + 1 == len(self.buffer) and not eof):
                self.scan = len(self.buffer) if pos is None else pos
                if self.offset + len(self.buffer) - self.event_start > self.limits.event_bytes:
                    raise ParseStop("event_too_large")
                break
            width = 2 if self.buffer[pos:pos + 2] == b"\r\n" else 1
            line, start = bytes(self.buffer[:pos]), self.offset
            self.offset += pos + width
            del self.buffer[:pos + width]
            self.scan = 0
            if self.offset - self.event_start > self.limits.event_bytes:
                raise ParseStop("event_too_large")
            if self.first:
                self.first = False
                if line.startswith(b"\xef\xbb\xbf"):
                    line, start = line[3:], start + 3
            if not line:
                if self.data:
                    ready = latest_arrival(s.arrival_seq for s in self.segments if s.offset < self.offset)
                    source = SourceMap(tuple(self.segments), tuple(self.pieces), self.index,
                                       (self.event_start, self.offset), ready)
                    result.append(WireEvent(b"\n".join(self.data), self.name, source))
                    self.index += 1
                self.event_start = self.offset
                self.data, self.pieces, self.data_size, self.name = [], [], 0, None
                self.segments = [s for s in self.segments if s.offset + len(s.data) > self.offset]
                continue
            if line.startswith(b":"):
                continue
            name, separator, value = line.partition(b":")
            skip = len(name) + bool(separator)
            if value.startswith(b" "):
                value, skip = value[1:], skip + 1
            if name == b"data":
                if self.data:
                    self.data_size += 1  # inserted newline has no raw counterpart
                self.pieces.append((self.data_size, self.data_size + len(value), start + skip))
                self.data.append(value)
                self.data_size += len(value)
            elif name == b"event":
                try:
                    self.name = value.decode("utf-8", "strict")
                except UnicodeError:
                    raise ParseStop("invalid_utf8_event_name") from None
            # id/retry are reconnection instructions, not message data.
        return result

# feature_ids: PRO-01, PRO-04
"""Bounded content decoding, retaining conservative compressed dependencies."""
from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Iterable, Iterator
import re
import zlib

from ccwa.protocol.types import ParserLimits, ParseStop, WireChunk


def header(headers, name: str) -> str:
    pairs = headers.items() if hasattr(headers, "items") else headers
    return ",".join(v for k, v in pairs if k.lower() == name.lower())


@dataclass(frozen=True)
class DecodedSegment:
    data: bytes
    offset: int
    raw_spans: tuple[tuple[int, int], ...]
    arrival_seq: int | None
    mapping: str = "exact"


@dataclass
class ReplayState:
    raw_bytes: int = 0
    decoded_bytes: int = 0
    reasons: list[str] = field(default_factory=list)


def _raw(chunks: Iterable[WireChunk], limits, state):
    expected, last_seq = 0, -1
    for chunk in chunks:
        if not isinstance(chunk, WireChunk) or not isinstance(chunk.data, bytes):
            raise TypeError("raw reader must yield WireChunk(bytes, offset, arrival_seq)")
        if chunk.raw_offset != expected or (chunk.arrival_seq is not None and chunk.arrival_seq < last_seq):
            raise ParseStop("raw_gap_or_arrival_order")
        expected += len(chunk.data)
        if chunk.arrival_seq is not None:
            last_seq = chunk.arrival_seq
        for start in range(0, len(chunk.data), limits.read_chunk):
            data = chunk.data[start:start + limits.read_chunk]
            offset = chunk.raw_offset + start
            state.raw_bytes += len(data)
            yield DecodedSegment(data, offset, ((offset, offset + len(data)),), chunk.arrival_seq,
                "reconstructed" if chunk.arrival_seq is None else "exact")


class _Dependency:
    def __init__(self):
        self.start = None
        self.end = 0
        self.arrival = 0

    def add(self, segment):
        for start, end in segment.raw_spans:
            self.start = start if self.start is None else min(self.start, start)
            self.end = max(self.end, end)
        self.arrival = None if self.arrival is None or segment.arrival_seq is None else max(self.arrival, segment.arrival_seq)

    def emit(self, data, offset):
        return DecodedSegment(data, offset, ((self.start or 0, self.end),),
                              self.arrival, "reconstructed" if self.arrival is None else "dependency")


def _zlib_segments(segments, encoding, limits, state):
    decoder = zlib.decompressobj(31 if encoding == "gzip" else 15)
    dependency, offset, probe, started = _Dependency(), 0, bytearray(), False
    for segment in segments:
        dependency.add(segment)
        data = segment.data
        if not started and encoding == "deflate":
            probe.extend(data)
            if len(probe) < 2:
                continue
            # RFC zlib header; raw-deflate compatibility is explicit, not retry
            # after partially emitted output (which could duplicate evidence).
            if probe[0] & 15 != 8 or (probe[0] * 256 + probe[1]) % 31:
                decoder = zlib.decompressobj(-15)
                state.reasons.append("raw_deflate_compatibility")
            data, probe = bytes(probe), bytearray()
        started = True
        while data:
            if decoder.eof:
                if encoding != "gzip":
                    raise ParseStop("compressed_trailing_bytes")
                decoder = zlib.decompressobj(31)  # concatenated gzip members
            out = decoder.decompress(data, limits.read_chunk)
            data = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
            if out:
                yield dependency.emit(out, offset)
                offset += len(out)
                if offset > limits.decoded_bytes:
                    raise ParseStop("decoded_budget_exceeded")
    if not decoder.eof:
        state.reasons.append("compressed_stream_incomplete")


def _brotli_segments(segments, limits, state):
    import brotli
    decoder, dependency, offset = brotli.Decompressor(), _Dependency(), 0
    # 1.2 added the bounded output API. Older versions must fail closed.
    if not hasattr(decoder, "can_accept_more_data"):
        raise ParseStop("bounded_brotli_decoder_unavailable")
    for segment in segments:
        dependency.add(segment)
        data = segment.data
        while True:
            out = decoder.process(data, output_buffer_limit=limits.read_chunk)
            data = b""
            if out:
                yield dependency.emit(out, offset)
                offset += len(out)
                if offset > limits.decoded_bytes:
                    raise ParseStop("decoded_budget_exceeded")
            if decoder.is_finished() or (not out and decoder.can_accept_more_data()):
                break
    if not decoder.is_finished():
        state.reasons.append("compressed_stream_incomplete")


class _SegmentReader:
    def __init__(self, segments, dependency):
        self.segments = iter(segments)
        self.dependency = dependency
        self.pending = b""

    def read(self, size):
        if not self.pending:
            try:
                segment = next(self.segments)
            except StopIteration:
                return b""
            self.dependency.add(segment)
            self.pending = segment.data
        data, self.pending = self.pending[:size], self.pending[size:]
        return data


def _zstd_segments(segments, limits, state):
    import zstandard
    # decompressobj doesn't offer max_length. stream_reader bounds each read;
    # window limit bounds the native decoder independently of expansion output.
    dependency, offset = _Dependency(), 0
    source = _SegmentReader(segments, dependency)
    decoder = zstandard.ZstdDecompressor(max_window_size=max(1024, limits.memory_bytes))
    with decoder.stream_reader(source, read_size=limits.read_chunk,
                               read_across_frames=True, closefd=False) as reader:
        # read() fills the requested buffer, delaying short SSE events until EOF.
        # read1() exposes each available decoded prefix with its actual dependency.
        while out := reader.read1(limits.read_chunk):
            yield dependency.emit(out, offset)
            offset += len(out)
            if offset > limits.decoded_bytes:
                raise ParseStop("decoded_budget_exceeded")
    # zstd's stream_reader allows truncated EOF. A separate lightweight frame
    # completion validator is fed by replay's input wrapper below.


def _validate_zstd(segments, state):
    import zstandard
    # Frame header/body scanning, not a second decompression or buffering pass.
    from ccwa.protocol.zstd_frame import FrameTracker
    tracker = FrameTracker()
    for segment in segments:
        tracker.feed(segment.data)
        yield segment
    if not tracker.complete:
        state.reasons.append("compressed_stream_incomplete")


def replay(chunks: Iterable[WireChunk], headers=(), *, limits: ParserLimits | None = None,
           state: ReplayState | None = None) -> Iterator[DecodedSegment]:
    limits, state = limits or ParserLimits(), state or ReplayState()
    encodings = [x.strip().lower() for x in header(headers, "content-encoding").split(",") if x.strip()]
    stream = _raw(chunks, limits, state)
    for encoding in reversed(encodings):
        if encoding == "identity":
            continue
        if encoding in {"gzip", "deflate"}:
            stream = _zlib_segments(stream, encoding, limits, state)
        elif encoding == "br":
            stream = _brotli_segments(stream, limits, state)
        elif encoding == "zstd":
            stream = _zstd_segments(_validate_zstd(stream, state), limits, state)
        else:
            raise ParseStop("unknown_content_encoding:" + encoding)
    try:
        for segment in stream:
            if state.decoded_bytes + len(segment.data) > limits.decoded_bytes:
                raise ParseStop("decoded_budget_exceeded")
            state.decoded_bytes += len(segment.data)
            yield segment
    except ParseStop:
        raise
    except (ValueError, zlib.error) as exc:
        raise ParseStop("decompression_error:" + type(exc).__name__) from None
    except Exception as exc:
        if type(exc).__module__.split(".")[0] in {"brotli", "_brotli", "zstandard"}:
            raise ParseStop("decompression_error:" + type(exc).__name__) from None
        raise


def decode_error(data: bytes, headers=()) -> tuple[str, tuple[str, ...]]:
    match = re.search(r'charset\s*=\s*["\']?([^\s;"\']+)', header(headers, "content-type"), re.I)
    names = ([match.group(1)] if match else []) + ["utf-8", "gbk", "latin1"]
    trace, seen = [], set()
    for name in names:
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        try:
            result = data.decode(name, errors="strict")
            trace.append("decoded:" + name)
            return result, tuple(trace)
        except (UnicodeError, LookupError):
            trace.append("failed:" + name)
    raise AssertionError("latin1 always decodes")

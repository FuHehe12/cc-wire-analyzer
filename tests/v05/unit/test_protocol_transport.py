"""Byte-boundary transport cases; all payloads generated locally."""
from dataclasses import replace
import gzip
import zlib
import json
import pytest
import brotli
import zstandard

from ccwa.protocol.types import WireChunk, ParserLimits, ParseStop
from ccwa.protocol.transport import replay, ReplayState, DecodedSegment, decode_error
from ccwa.protocol.sse import SSEDecoder
from ccwa.protocol.service import parse_exchange
from test_protocol import exchange, read, response_parts

COMPRESS = {"gzip": gzip.compress, "deflate": zlib.compress, "br": brotli.compress,
            "zstd": zstandard.ZstdCompressor().compress, "identity": lambda x: x}


def chunks(data, cuts):
    starts = [0] + cuts
    ends = cuts + [len(data)]
    return tuple(WireChunk(data[a:b], a, i + 1) for i, (a, b) in enumerate(zip(starts, ends)))


@pytest.mark.parametrize("encoding", COMPRESS)
def test_every_compressed_split_and_dependency(encoding):
    ex = exchange()
    compressed = COMPRESS[encoding](ex.response[0].data)
    for cut in range(len(compressed) + 1):
        out = parse_exchange(replace(ex, response=chunks(compressed, [cut]), response_bytes=len(compressed),
                            response_headers=ex.response_headers + (("content-encoding", encoding),)))
        part = response_parts(out, "text")[0]
        assert read(out, part.payload["content"]) == "合成回复 😀"
        refs = [r for r in part.source_refs if r.json_pointer == "/content/0/text"]
        assert refs and refs[0].mapping == ("exact" if encoding == "identity" else "dependency")
        if encoding != "identity":
            assert refs[0].raw_spans[0][0] == 0
            assert refs[0].raw_spans[0][1] <= len(compressed)
        assert out.coverage.state == "complete", out.coverage


@pytest.mark.parametrize("outer", ["br", "zstd", "gzip"])
def test_layered_encoding_reversed_and_both_directions(outer):
    ex = exchange()
    req = COMPRESS[outer](gzip.compress(ex.request[0].data))
    resp = COMPRESS[outer](gzip.compress(ex.response[0].data))
    ex = replace(ex, request=chunks(req, list(range(1, len(req), 3))),
                 response=chunks(resp, list(range(1, len(resp), 7))),
                 request_headers=(("content-encoding", "gzip, " + outer),),
                 response_headers=ex.response_headers + (("Content-Encoding", "gzip, " + outer),))
    out = parse_exchange(ex)
    assert out.coverage.state == "complete", out.coverage
    assert out.request.model == "synthetic-model"


@pytest.mark.parametrize("encoding", ["gzip", "br", "zstd", "deflate"])
def test_unfinished_compression_is_explicit(encoding):
    ex = exchange()
    data = COMPRESS[encoding](ex.response[0].data)[:-3]
    result = parse_exchange(replace(ex, response=chunks(data, []),
                           response_headers=ex.response_headers + (("content-encoding", encoding),)))
    assert any("compressed_stream_incomplete" in r or "decompression_error" in r for r in result.coverage.reasons), result.coverage


@pytest.mark.parametrize("encoding", ["gzip", "br", "zstd", "deflate"])
def test_decompression_bomb_stops_before_full_expansion(encoding):
    data = COMPRESS[encoding](b"x" * (8 * 1024 * 1024))
    state = ReplayState()
    with pytest.raises(ParseStop, match="decoded_budget_exceeded"):
        list(replay(chunks(data, []), (("content-encoding", encoding),),
                    limits=ParserLimits(decoded_bytes=128 * 1024), state=state))
    assert state.decoded_bytes <= 128 * 1024


def test_raw_deflate_and_concatenated_gzip():
    raw = zlib.compressobj(wbits=-15)
    data = raw.compress(b"abc") + raw.flush()
    state = ReplayState()
    assert b"".join(s.data for s in replay(chunks(data, [1]), (("content-encoding", "deflate"),), state=state)) == b"abc"
    assert state.reasons == ["raw_deflate_compatibility"]
    data = gzip.compress(b"abc") + gzip.compress(b"def")
    assert b"".join(s.data for s in replay(chunks(data, [10]), (("content-encoding", "gzip"),))) == b"abcdef"


@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_sse_every_byte_boundary_bom_multiline_comment_and_ready(newline):
    data = b"\xef\xbb\xbf: comment" + newline + b"event: test" + newline + b"data: {\"a\":" + newline + 'data: "中😀"}'.encode() + newline + newline
    for cut in range(len(data) + 1):
        decoder = SSEDecoder()
        output = []
        for raw in chunks(data, [cut]):
            output += decoder.feed(DecodedSegment(raw.data, raw.raw_offset, ((raw.raw_offset, raw.raw_offset + len(raw.data)),), raw.arrival_seq))
        output += decoder.finish()
        assert len(output) == 1
        assert output[0].complete and output[0].name == "test"
        assert json.loads(output[0].data) == {"a": "中😀"}
        assert output[0].source.ready_arrival == (1 if cut == len(data) else 2)


def test_sse_tail_is_not_complete_event_and_partial_utf8_retained():
    decoder = SSEDecoder()
    data = b'data: {"text":"' + "中".encode()[:2]
    assert decoder.feed(DecodedSegment(data, 0, ((0, len(data)),), 5)) == []
    events = decoder.finish()
    assert len(events) == 1 and not events[0].complete
    assert {"sse_tail_incomplete", "utf8_tail_incomplete"} <= set(decoder.reasons)


def test_sse_byte_split_tool_unicode_same_semantics_and_accurate_arrival():
    ex = exchange("messages", stream=True)
    expected = parse_exchange(ex)
    data = ex.response[0].data
    for cut in range(len(data) + 1):
        out = parse_exchange(replace(ex, response=chunks(data, [cut])))
        assert [read(out, p.payload["content"]) for p in response_parts(out, "text")] == ["合成回复 😀"]
        assert [p.part_id for p in out.parts] == [p.part_id for p in expected.parts]
    out = parse_exchange(replace(ex, response=chunks(data, list(range(1, len(data))))))
    part = response_parts(out, "text")[0]
    ref = next(r for r in part.source_refs if r.json_pointer == "/delta/text")
    assert json.loads(data[slice(*ref.raw_spans[0])]) == "合成回复 😀"
    end_of_event = data.index(b"\n\n", data.index(b"text_delta")) + 2
    assert ref.ready_arrival_seq == end_of_event


def test_event_flood_and_single_large_event_limits():
    decoder = SSEDecoder(ParserLimits(event_bytes=16))
    with pytest.raises(ParseStop, match="event_too_large"):
        decoder.feed(DecodedSegment(b"data: " + b"x" * 20, 0, ((0, 26),), 1))
    ex = exchange("chat", stream=True, response=b"data: {}\n\n" * 100)
    calls = []
    out = parse_exchange(ex, checkpoint=lambda: calls.append(1) or len(calls) < 3)
    assert "cancelled" in out.coverage.reasons


@pytest.mark.parametrize("data,headers,text,last", [
    ("中文".encode(), (), "中文", "decoded:utf-8"),
    ("中文".encode("gbk"), (), "中文", "decoded:gbk"),
    (b"\xff", (), "ÿ", "decoded:latin1"),
    ("中文".encode("gbk"), (("content-type", 'text/plain; charset="gbk"'),), "中文", "decoded:gbk"),
    (b"ok", (("content-type", "text/plain; charset=no-such-codec"),), "ok", "decoded:utf-8"),
])
def test_error_charset_fallback(data, headers, text, last):
    decoded, trace = decode_error(data, headers)
    assert decoded == text and trace[-1] == last


def test_unknown_encoding_and_gap_are_visible():
    with pytest.raises(ParseStop, match="unknown_content_encoding"):
        list(replay((WireChunk(b"x"),), (("content-encoding", "future"),)))
    with pytest.raises(ParseStop, match="raw_gap"):
        list(replay((WireChunk(b"x", 3),)))


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br", "zstd"])
def test_compressed_stream_ready_arrival_not_delayed_until_eof(encoding):
    from support.protocol_samples import stream_frames
    frames = stream_frames("messages")
    if encoding in {"gzip", "deflate"}:
        compressor = zlib.compressobj(wbits=31 if encoding == "gzip" else 15)
        compress = lambda data, final: compressor.compress(data) + compressor.flush(zlib.Z_FINISH if final else zlib.Z_SYNC_FLUSH)
    elif encoding == "br":
        compressor = brotli.Compressor()
        compress = lambda data, final: compressor.process(data) + (compressor.finish() if final else compressor.flush())
    else:
        compressor = zstandard.ZstdCompressor().compressobj()
        compress = lambda data, final: compressor.compress(data) + compressor.flush(zstandard.COMPRESSOBJ_FLUSH_FINISH if final else zstandard.COMPRESSOBJ_FLUSH_BLOCK)
    wire, offset = [], 0
    for i, frame in enumerate(frames):
        raw = compress(frame, i == len(frames) - 1)
        wire.append(WireChunk(raw, offset, i + 10))
        offset += len(raw)
    ex = exchange("messages", stream=True)
    out = parse_exchange(replace(ex, response=tuple(wire), response_headers=ex.response_headers + (("content-encoding", encoding),)))
    part = response_parts(out, "text")[0]
    ref = next(r for r in part.source_refs if r.json_pointer == "/delta/text")
    assert ref.ready_arrival_seq == 12
    assert ref.mapping == "dependency"
    assert ref.raw_spans == ((0, wire[2].raw_offset + len(wire[2].data)),)


def test_http_error_body_uses_fallback_while_protocol_does_not():
    ex = exchange(response="故障".encode("gbk"), status_code=502)
    out = parse_exchange(ex)
    assert read(out, out.errors[0].message_ref) == "故障"
    assert "decoded:gbk" in out.coverage.reasons
    out = parse_exchange(replace(ex, status_code=200))
    assert "response:malformed_json" in out.coverage.reasons

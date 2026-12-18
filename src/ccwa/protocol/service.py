# feature_ids: PRO-01, PRO-02, PRO-03, PRO-04
"""Pure replay entry point. Content publication and scheduling belong to callers.

parse_exchange(ExchangeInput(...), content_sink=repository_transaction)
does not open files, discover configuration, access networks, or mutate raw facts.
checkpoint is an optional cooperative callback; False stops with cancelled.
"""
from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType
import time

from ccwa.protocol.builder import Builder
from ccwa.protocol.content import MemoryContentSink
from ccwa.protocol.detect import detect, response_stream
from ccwa.protocol.dialects import resolve, DIALECT_VERSION
from ccwa.protocol.known import KNOWN_SET_VERSION, CLIENT_HEADERS, BETA_FEATURES
from ccwa.protocol.origin import Document, SourceMap
from ccwa.protocol.parsers.chat import ChatParser
from ccwa.protocol.parsers.messages import MessagesParser
from ccwa.protocol.parsers.responses import ResponsesParser
from ccwa.protocol.request import parse_request
from ccwa.protocol.special import extract_special
from ccwa.protocol.sse import SSEDecoder
from ccwa.protocol.transport import replay, ReplayState, header, decode_error
from ccwa.protocol.types import (ExchangeInput, NormalizedExchange, ParserLimits, ParseStop,
    PARSER_VERSION, ParsedRequest, ParsedResponse, Candidate, ParseCoverage, Termination,
    ProtocolError, OriginRef, freeze)
from ccwa.protocol.usage import normalize_usage


def _body(segments, key, direction, limits):
    data, saved = bytearray(), []
    for segment in segments:
        if (len(data) + len(segment.data)) * 8 > limits.memory_bytes:
            raise ParseStop("memory_budget_exceeded")
        data.extend(segment.data)
        saved.append(segment)
    source = SourceMap(tuple(saved), ((0, len(data), 0),))
    return bytes(data), source


def parse_exchange(exchange: ExchangeInput, *, limits: ParserLimits | None = None,
                   content_sink=None, checkpoint=None) -> NormalizedExchange:
    """Replay one immutable raw watermark. Inputs are consumed once, in order."""
    if not isinstance(exchange, ExchangeInput):
        raise TypeError("parse_exchange requires ExchangeInput")
    limits = limits or ParserLimits()
    own_sink = content_sink is None
    sink = MemoryContentSink(limits.memory_bytes // 2) if own_sink else content_sink
    request_state, response_state = ReplayState(), ReplayState()
    reasons, request_doc, first_doc, events_seen, events_parsed = [], None, None, 0, 0
    last_checkpoint = time.monotonic()

    def check():
        nonlocal last_checkpoint
        now = time.monotonic()
        if checkpoint and (events_seen % limits.checkpoint_events == 0 or now - last_checkpoint >= .1):
            last_checkpoint = now
            if checkpoint() is False:
                raise ParseStop("cancelled")

    try:
        check()
        data, source = _body(replay(exchange.request, exchange.request_headers, limits=limits,
                                    state=request_state), exchange.exchange_key, "request", limits)
        if data:
            request_doc = Document(data, source, exchange.exchange_key, "request", limits)
    except ParseStop as exc:
        reasons.append("request:" + str(exc))
    response_limits = replace(limits, decoded_bytes=max(1, limits.decoded_bytes - request_state.decoded_bytes))
    stream = replay(exchange.response, exchange.response_headers, limits=response_limits, state=response_state)
    try:
        is_stream, stream = response_stream(exchange, request_doc.value if request_doc else None,
            header(exchange.response_headers, "content-type").lower(), stream, response_limits)
    except ParseStop as exc:
        reasons.append("response:" + str(exc))
        is_stream, stream = False, ()
    frames, decoder = None, None
    response_raw = b""
    response_source = SourceMap((), ())
    if is_stream:
        decoder = SSEDecoder(limits)

        def frame_iterator():
            for segment in stream:
                check()
                yield from decoder.feed(segment)
            yield from decoder.finish()
        frames = iter(frame_iterator())
        pending = []
        # Detection uses a bounded prefix. Unknown/keepalive events remain visible.
        try:
            size = 0
            for event in frames:
                pending.append(event)
                size += len(event.data)
                if event.complete and event.data != b"[DONE]":
                    try:
                        first_doc = Document(event.data, event.source, exchange.exchange_key, "response", limits)
                        if isinstance(first_doc.value, dict):
                            break
                    except ParseStop:
                        pass
                if size >= limits.detect_prefix:
                    break
        except ParseStop as exc:
            reasons.append("response:" + str(exc))
    else:
        try:
            response_raw, response_source = _body(stream, exchange.exchange_key, "response", limits)
            if response_raw:
                first_doc = Document(response_raw, response_source, exchange.exchange_key, "response", limits)
        except ParseStop as exc:
            if not exchange.status_code or exchange.status_code < 400 or str(exc) != "malformed_json":
                reasons.append("response:" + str(exc))
    selection = detect(exchange, request_doc.value if request_doc else None, first_doc.value if first_doc else None)
    b = Builder(exchange, limits, sink, resolve(selection))
    request, special = ParsedRequest(), None
    parser_type = {"messages": MessagesParser, "chat": ChatParser, "responses": ResponsesParser}.get(selection.protocol)
    parser = parser_type(b) if parser_type else None
    try:
        if request_doc and parser:
            try:
                request = parse_request(b, request_doc, selection.protocol)
            except ParseStop as exc:
                reasons.append("request:" + str(exc))
                raise
        if is_stream:
            import itertools
            for event in itertools.chain(pending, frames):
                check()
                events_seen += 1
                ref = event.source.ref(exchange.exchange_key, "response", (0, len(event.data)))
                b.last_ref = ref
                if not event.complete:
                    b.unknown_value(None, "", event.data.decode("utf-8", "replace"), ref=ref,
                                    kind="event", reason="sse_tail_incomplete")
                    continue
                if event.data == b"[DONE]":
                    if isinstance(parser, ChatParser):
                        parser.done(ref)
                        events_parsed += 1
                    else:
                        b.unknown_value(None, "", "[DONE]", ref=ref, reason="unexpected_done_marker")
                    continue
                try:
                    doc = Document(event.data, event.source, exchange.exchange_key, "response", limits)
                    if not isinstance(doc.value, dict):
                        raise ParseStop("event_not_object")
                except ParseStop as exc:
                    if str(exc) in {"malformed_json", "event_not_object"}:
                        b.unknown_value(None, "", event.data.decode("utf-8", "replace"), ref=ref,
                                        kind="event", reason=str(exc))
                        reasons.append(str(exc))
                        continue
                    raise
                if parser:
                    parser.feed(doc, event.name)
                    events_parsed += 1
                else:
                    b.unknown_value(doc, "", doc.value, kind="event", reason="unsupported_protocol")
        elif first_doc and isinstance(first_doc.value, dict) and parser:
            parser.full(first_doc)
        elif response_raw and (exchange.status_code or 0) >= 400:
            message, trace = decode_error(response_raw, exchange.response_headers)
            ref = response_source.ref(exchange.exchange_key, "response", (0, len(response_raw)))
            b.errors.append(ProtocolError("http_" + str(exchange.status_code), b.content(
                b.identity("response", "/http-error", "error"), "message", message), ref))
            b.reasons.extend(trace)
            b.terminate("error", ref)
        elif response_raw:
            b.unknown_value(None, "", response_raw.decode("utf-8", "replace"),
                            ref=response_source.ref(exchange.exchange_key, "response", (0, len(response_raw))),
                            reason="unsupported_response")
        if parser:
            parser.finish()
        special = extract_special(b, request_doc)
    except ParseStop as exc:
        reasons.append(str(exc))
    # Sink/budget failure must not publish dangling part references.
    parts = []
    try:
        parts = list(b.finish_parts())
    except ParseStop as exc:
        reasons.append(str(exc))
        for box in b.containers.values():
            box["parts"] = []
    request = replace(request, containers=b.containers_for("request"))
    candidates = sorted({c["candidate"] for c in b.containers.values() if c["direction"] == "response"})
    response = ParsedResponse(tuple(b.response_ids), tuple(Candidate(index, b.containers_for("response", index),
                               b.terminations.get(index, b.termination)) for index in candidates),
                               normalize_usage(b.samples, selection.protocol, b.profile), b.termination, tuple(b.errors))
    signals = []
    for index, (name, value) in enumerate(exchange.request_headers):
        if name.lower() in CLIENT_HEADERS:
            signals.append(freeze({"name": name.lower(), "value": value, "header_index": index,
                                   "source": "request_header", "reported": True}))
        if name.lower() == "anthropic-beta":
            for feature in value.split(","):
                if feature.strip() and feature.strip() not in BETA_FEATURES:
                    b.unknown_value(None, "/headers/anthropic-beta", feature.strip(),
                        ref=OriginRef(exchange.exchange_key, "request", json_pointer=None, mapping="reconstructed"),
                        kind="header_extension", reason="unknown_beta_feature")
    reasons.extend(request_state.reasons + response_state.reasons + b.reasons)
    if decoder:
        reasons.extend(decoder.reasons)
    if not exchange.request_complete or not exchange.response_complete:
        reasons.append("stream_open")
    if is_stream and parser and not parser.terminal:
        reasons.append("protocol_terminal_missing")
    reasons.extend(selection.conflicts)
    reasons = list(dict.fromkeys(reasons))
    state = "unsupported" if not parser else "partial" if reasons or b.unknowns else "complete"
    if any("malformed_json" in r for r in reasons) and not parts:
        state = "malformed"
    raw_size = (exchange.request_bytes if exchange.request_bytes is not None else request_state.raw_bytes) + (exchange.response_bytes if exchange.response_bytes is not None else response_state.raw_bytes)
    return NormalizedExchange(exchange.exchange_key, exchange.generation_id, exchange.raw_watermark,
        PARSER_VERSION, DIALECT_VERSION, KNOWN_SET_VERSION, selection.protocol, selection.provider,
        selection.evidence, selection.conflicts, request, response, tuple(parts),
        ParseCoverage(state, raw_size, request_state.decoded_bytes + response_state.decoded_bytes,
                      events_seen, events_parsed, len(b.unknowns), b.last_ref if reasons else None, tuple(reasons)),
        tuple(b.unknowns), tuple(b.errors), tuple(signals), special,
        MappingProxyType(dict(sink.chunks)) if own_sink else None)

"""Raw targets, duplicate headers and recording ownership invariants."""
import asyncio
from types import SimpleNamespace

import pytest

from ccwa.app.recording import Recording
from ccwa.app.runtime import Runtime
from ccwa.core.errors import AppError
from ccwa.proxy.guards import check_target
from ccwa.proxy.headers import recording_headers, transport_headers
from ccwa.proxy.routes import Routes, parse_line


def test_raw_path_does_not_repeat_base_or_normalize():
    line = parse_line({"upstream_url": "https://example.org/base%2f//v1?x=1&x=2", "provider_hint": "api"})
    root, target = line.target(line.prefix + "/base%2f//v1/a%2Fb?x=&q=+%20&x=3")
    assert root == "https://example.org"
    assert target == b"/base%2f//v1/a%2Fb?x=1&x=2&x=&q=+%20&x=3"
    with pytest.raises(AppError):
        line.target(line.prefix + "/different/v1")
    with pytest.raises(AppError):
        line.target(line.prefix + "extra/base%2f//v1")


def test_adapter_explicitly_preserves_base_query():
    line = parse_line({"upstream_url": "https://example.org/v1?a=1", "base_query_forwarded": True})
    assert line.target(line.prefix + "/v1/chat?a=1&x=2")[1] == b"/v1/chat?a=1&x=2"
    with pytest.raises(AppError):
        line.target(line.prefix + "/v1/chat?x=2")


@pytest.mark.parametrize("target", ["file:///tmp/a", "ftp://example.org", "http://user:pass@host/",
    "http://host/a#x", "http://host:0", "http://host:99999", "http://host/a%xx", "http://host/a\r\nx", "http://host\\path"])
def test_invalid_upstreams_are_rejected(target):
    with pytest.raises(AppError):
        parse_line({"upstream_url": target})


def test_self_listener_and_other_loopback():
    own = parse_line({"upstream_url": "http://127.0.0.1:5143"})
    with pytest.raises(AppError) as result:
        asyncio.run(check_target(own, [("localhost", 5143)]))
    assert result.value.code == "self_target"
    assert asyncio.run(check_target(own, [("localhost", 5144)])) == ("loopback_upstream",)


def test_duplicate_headers_connection_tokens_and_separate_auth_copy():
    original = [(b"X-Tag", b"one"), (b"X-Tag", b"two"), (b"Authorization", b"secret"),
                (b"Connection", b"X-Hop, keep-alive"), (b"X-Hop", b"discard"), (b"Host", b"proxy")]
    sent = transport_headers(original, request=True)
    assert sent == original[:3] + [(b"Accept-Encoding", b"identity")]
    recorded = recording_headers(original)
    assert recorded[2][1] == "[redacted]" and original[2][1] == b"secret"
    encoded = transport_headers([(b"Accept-Encoding", b"gzip, br")], request=True)
    assert encoded == [(b"Accept-Encoding", b"gzip, br")]


@pytest.mark.parametrize("name", [
    "ChatGPT-Account-Id", "OpenAI-Organization", "OpenAI-Project", "X-OpenCode-Org-Id",
    "X-Goog-Api-Key", "X-Amz-Security-Token", "X-Dashscope-Api-Key",
])
def test_private_provider_headers_stay_on_the_wire_only(name):
    from ccwa.store.types import safe_headers

    original = [(name.encode(), b"one"), (b"x-opencode-session", b"session"),
                (name.lower().encode(), b"two"), (b"x-parent-session-id", b"parent")]
    assert transport_headers(original, request=True) == original + [(b"Accept-Encoding", b"identity")]
    recorded = recording_headers(original)
    assert [value for _, value in recorded] == ["[redacted]", "session", "[redacted]", "parent"]
    for headers in (original, recorded):
        assert safe_headers(headers) == [
            (name, "[REDACTED]", 1), ("x-opencode-session", "session", 0),
            (name.lower(), "[REDACTED]", 1), ("x-parent-session-id", "parent", 0)]


def test_ownership_overlap_global_stop_and_detach_do_not_retire_lines():
    runtime = Runtime("instance", SimpleNamespace(version="test"), "serve", None)
    routes = Routes()
    lines = [routes.register(parse_line({"upstream_url": "https://example.org"})) for _ in range(3)]
    recording = Recording(runtime, routes)
    def start(ids, owner):
        return recording.start({"expected_runtime_revision": runtime.revision, "mode": "manual", "line_ids": ids}, owner)
    first = start([lines[0].line_id], "window-a")
    assert start([lines[0].line_id], "window-a") == first
    with pytest.raises(AppError) as conflict:
        start([lines[0].line_id, lines[1].line_id], "window-a")
    assert conflict.value.code == "recording_scope_conflict"
    with pytest.raises(AppError) as owned:
        start([lines[0].line_id, lines[1].line_id], "window-b")
    assert owned.value.code == "recording_owned"
    assert not routes.resolve(lines[1].line_id).capture_enabled
    start([lines[1].line_id], "agent-shared")
    frozen = routes.resolve(lines[0].line_id)
    recording.stop("window-a")
    assert frozen.capture_enabled
    assert not routes.resolve(lines[0].line_id).capture_enabled
    assert routes.resolve(lines[1].line_id).capture_enabled
    recording.stop()
    assert not recording.active()
    assert all(routes.resolve(line.line_id).state == "active" for line in lines)


def test_release_refuses_active_request_or_recording():
    routes = Routes()
    line = routes.register(parse_line({"upstream_url": "https://example.org"}))
    routes.connections[line.line_id] = 1
    with pytest.raises(AppError):
        routes.retire(line.line_id)
    routes.connections[line.line_id] = 0
    routes.capture([line.line_id], "owner", "session")
    with pytest.raises(AppError):
        routes.retire(line.line_id)


@pytest.mark.parametrize("host", ["::1", "::ffff:127.0.0.1", "::ffff:0.0.0.0"])
def test_ipv6_and_mapped_ipv4_reject_own_listener_but_allow_other_gateway(host):
    own = parse_line({"upstream_url":f"http://[{host}]:5143", "provider_hint":"ipv6"})
    with pytest.raises(AppError) as caught:
        asyncio.run(check_target(own, [("127.0.0.1",5143)]))
    assert caught.value.code == "self_target"
    assert asyncio.run(check_target(own, [("127.0.0.1",5144)])) == ("loopback_upstream",)


def test_dns_mapped_loopback_is_rejected_before_forwarding():
    async def scenario():
        from unittest.mock import patch
        loop = asyncio.get_running_loop()
        async def resolve(*args,**kwargs):
            return [(0,0,0,"",("::ffff:127.0.0.1",5143,0,0))]
        with patch.object(loop,"getaddrinfo",resolve):
            with pytest.raises(AppError) as caught:
                await check_target(parse_line({"upstream_url":"http://synthetic.invalid:5143"}),[("127.0.0.1",5143)])
            assert caught.value.code == "self_target"
    asyncio.run(scenario())


def test_ipv6_manual_line_without_optional_provider_hint_uses_safe_route_component():
    line = parse_line({"upstream_url":"http://[::1]:8123/v1"})
    assert line.host == "::1" and line.provider_hint == "ipv6"
    assert line.target(line.prefix+"/v1/messages") == ("http://[::1]:8123",b"/v1/messages")

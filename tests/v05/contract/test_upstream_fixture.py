"""A0-07: fixture shape/transport tests, not product recording acceptance."""
from concurrent.futures import ThreadPoolExecutor
import gzip
import json

import httpx
import pytest

from support.protocol_samples import PATHS, TEXT, encoded, request_body

pytestmark = pytest.mark.contract


@pytest.mark.parametrize("protocol", PATHS)
@pytest.mark.parametrize("stream", [False, True])
def test_six_protocol_shapes(fake_upstream, protocol, stream):
    body = request_body(protocol, stream=stream)
    with httpx.Client(trust_env=False) as client:
        response = client.post(fake_upstream.url + PATHS[protocol], json=body)
    assert response.status_code == 200
    assert TEXT in response.text
    received = fake_upstream.received.get(timeout=1)
    assert json.loads(received["body"]) == body
    if stream:
        chunks = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        terminal = {"messages": "message_stop", "chat": "[DONE]", "responses": "response.completed"}[protocol]
        assert terminal in chunks[-1]
        assert len(chunks) >= 4
        for chunk in chunks:
            if chunk != "[DONE]":
                assert isinstance(json.loads(chunk), dict)
    else:
        result = response.json()
        assert result["model"] == "synthetic-model"
        assert result["usage"].get("output_tokens", result["usage"].get("completion_tokens")) == 4


@pytest.mark.parametrize("stream", [False, True])
def test_gzip_and_raw_request_metadata(fake_upstream, stream):
    wire = gzip.compress(encoded(request_body("messages", stream=stream)), mtime=0)
    target = PATHS["messages"] + "?beta=a%2Fb&beta=%2520&empty="
    headers = [("Content-Encoding", "gzip"), ("X-Fixture-Encoding", "gzip"),
               ("X-Repeat", "alpha"), ("X-Repeat", "beta")]
    with httpx.Client(trust_env=False) as client:
        with client.stream("POST", fake_upstream.url + target, headers=headers, content=wire) as response:
            compressed = b"".join(response.iter_raw())
            assert response.headers.get_list("x-fixture-repeat") == ["one", "two"]
            assert response.headers["content-encoding"] == "gzip"
    assert TEXT.encode() in gzip.decompress(compressed)
    received = fake_upstream.received.get(timeout=1)
    assert received["target"] == target
    assert received["body"] == wire
    assert [v for k, v in received["headers"] if k.lower() == "x-repeat"] == ["alpha", "beta"]


def test_chunked_request_and_byte_fragmented_response(fake_upstream):
    data = encoded(request_body("responses", stream=True))
    with httpx.Client(trust_env=False) as client:
        response = client.post(fake_upstream.url + PATHS["responses"],
                               content=iter([data[:7], data[7:]]), headers={"X-Fixture-Mode": "fragment"})
    assert response.status_code == 200
    assert TEXT in response.text
    assert fake_upstream.received.get(timeout=1)["body"] == data


@pytest.mark.parametrize("mode", ["slow-first", "slow-text"])
def test_slow_response_is_controlled_by_explicit_gate(fake_upstream, mode):
    def fetch():
        with httpx.Client(trust_env=False, timeout=5) as client:
            return client.post(fake_upstream.url + PATHS["chat"], json=request_body("chat", stream=True),
                               headers={"X-Fixture-Mode": mode})
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(fetch)
        try:
            assert fake_upstream.headers_sent.wait(2)
            if mode == "slow-text":
                assert fake_upstream.first_sent.wait(2)
            else:
                assert not fake_upstream.first_sent.is_set()
            assert not future.done(), "Gate must hold the remaining response"
        finally:
            fake_upstream.release.set()
        assert TEXT in future.result(timeout=3).text


def test_http_and_stream_errors_are_distinct(fake_upstream):
    with httpx.Client(trust_env=False) as client:
        error = client.post(fake_upstream.url + PATHS["messages"], json=request_body("messages"),
                            headers={"X-Fixture-Mode": "http-error"})
        stream = client.post(fake_upstream.url + PATHS["messages"], json=request_body("messages", stream=True),
                             headers={"X-Fixture-Mode": "stream-error"})
    assert error.status_code == 429
    assert error.json()["error"]["message"] == "synthetic throttling"
    assert stream.status_code == 200 and "event: error" in stream.text
    assert "message_stop" not in stream.text


def test_premature_disconnect_is_an_incomplete_http_body(fake_upstream):
    with httpx.Client(trust_env=False) as client:
        with pytest.raises(httpx.RemoteProtocolError):
            client.post(fake_upstream.url + PATHS["responses"], json=request_body("responses"),
                        headers={"X-Fixture-Mode": "disconnect"})


def test_infinite_stream_notices_client_disconnect(fake_upstream):
    with httpx.Client(trust_env=False) as client:
        with client.stream("POST", fake_upstream.url + PATHS["chat"], json=request_body("chat", stream=True),
                           headers={"X-Fixture-Mode": "infinite"}) as response:
            assert next(response.iter_raw())
    assert fake_upstream.cancelled.wait(3), "Cancellation must reach the owned fake connection"

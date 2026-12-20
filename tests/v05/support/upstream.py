"""Owned loopback fake server with byte-level observations and fault gates."""
from __future__ import annotations

import gzip
import json
import queue
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .environment import reserve_port
from .protocol_samples import PATHS, complete_body, encoded, stream_error, stream_frames


class FakeUpstream:
    def __init__(self, host="127.0.0.1"):
        assert host in {"127.0.0.1", "::1"}
        self.host = host
        self.received = queue.Queue()
        self.headers_sent = threading.Event()
        self.upload_first = threading.Event()
        self.first_sent = threading.Event()
        self.release = threading.Event()
        self.cancelled = threading.Event()
        self.stopping = threading.Event()
        # Explicit synthetic reply keys let concurrent protocol/session fixtures
        # share this server without patching a process-global response function.
        self.replies = {}

    def __enter__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass  # HTTP bodies, query values and credentials never enter test logs.

            def _body(self):
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    chunks = []
                    while True:
                        size = int(self.rfile.readline().split(b";", 1)[0], 16)
                        if not size:
                            self.rfile.readline()
                            return b"".join(chunks)
                        chunks.append(self.rfile.read(size))
                        owner.upload_first.set()
                        assert self.rfile.read(2) == b"\r\n"
                return self.rfile.read(int(self.headers.get("Content-Length", "0")))

            def do_HEAD(self):
                owner.received.put({"method": self.command, "target": self.path,
                                    "headers": list(self.headers.raw_items()), "body": self._body()})
                self.send_response(200 if urlsplit(self.path).path == "/api/hello" else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                raw = self._body()
                owner.received.put({"target": self.path, "headers": list(self.headers.raw_items()), "body": raw})
                protocol = next((name for name, path in PATHS.items() if path == urlsplit(self.path).path), None)
                if protocol is None:
                    self.send_error(404)
                    return
                request = gzip.decompress(raw) if self.headers.get("Content-Encoding") == "gzip" else raw
                stream = bool(json.loads(request).get("stream"))
                mode = self.headers.get("X-Fixture-Mode", "normal")
                frames = stream_frames(protocol) if stream else [encoded(complete_body(protocol))]
                reply_key = self.headers.get("X-Fixture-Reply")
                if reply_key is not None:
                    assert not stream, "Named fixture replies are complete JSON responses"
                    frames = [encoded(owner.replies[reply_key])]
                status = 200
                if mode == "http-error":
                    status, frames = 429, [encoded({"error": {"message": "synthetic throttling"}})]
                elif mode == "stream-error":
                    frames = [frames[0], stream_error(protocol)]
                elif mode == "no-terminal" and stream:
                    frames = frames[:-1]
                if self.headers.get("X-Fixture-Encoding") == "gzip":
                    frames = [gzip.compress(b"".join(frames), mtime=0)]
                    encoding = "gzip"
                else:
                    encoding = None
                body = b"".join(frames)
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
                self.send_header("X-Fixture-Repeat", "one")
                self.send_header("X-Fixture-Repeat", "two")
                self.send_header("Connection", "close")
                if mode != "infinite":
                    self.send_header("Content-Length", str(len(body)))
                if encoding:
                    self.send_header("Content-Encoding", encoding)
                self.end_headers()
                owner.headers_sent.set()
                try:
                    if mode == "slow-first":
                        if not owner.release.wait(4):
                            return
                    if mode == "disconnect":
                        self.wfile.write(body[: max(1, len(body) // 2)])
                        self.wfile.flush()
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return
                    for index, frame in enumerate(frames):
                        if mode == "slow-text" and index == 1:
                            if not owner.release.wait(4):
                                return
                        pieces = (bytes([byte]) for byte in frame) if mode == "fragment" else (frame,)
                        for piece in pieces:
                            self.wfile.write(piece)
                            self.wfile.flush()
                        owner.first_sent.set()
                    if mode == "infinite":
                        while not owner.stopping.wait(0.02):
                            self.wfile.write(b": fixture keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    owner.cancelled.set()
                finally:
                    self.close_connection = True

        if self.host == "::1":
            sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            try:
                sock.bind((self.host, 0))
                sock.listen()
            except BaseException:
                sock.close()
                raise
        else:
            sock = reserve_port()
        self.server = ThreadingHTTPServer(sock.getsockname(), Handler, bind_and_activate=False)
        self.server.socket.close()
        self.server.socket = sock
        self.server.server_address = sock.getsockname()
        self.server.server_activate()
        self.port = sock.getsockname()[1]
        self.url = f"http://[{self.host}]:{self.port}" if ":" in self.host else f"http://{self.host}:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stopping.set()
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        assert not self.thread.is_alive(), "Fake upstream did not stop"

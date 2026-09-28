# feature_ids: CON-02, REC-05, NFR-06
"""Immutable route snapshots; URL bytes are never decoded and re-encoded."""
from dataclasses import dataclass, replace
import re
from urllib.parse import urlsplit
from uuid import uuid4

from ccwa.core.errors import AppError, bad_parameter


@dataclass(frozen=True)
class Line:
    line_id: str
    revision: int
    upstream_scheme: str
    upstream_authority: str
    base_path_bytes: bytes
    base_query_bytes: bytes
    host: str
    port: int
    provider_hint: str
    origin_kind: str
    forwarding_lease_id: str
    client: str | None = None
    client_version: str | None = None
    launch_id: str | None = None
    base_query_forwarded: bool = False
    capture_enabled: bool = False
    recording_session_id: str | None = None
    control_session_id: str | None = None
    state: str = "active"

    @property
    def prefix(self) -> str:
        return f"/r/{self.line_id}/{self.provider_hint}"

    def target(self, raw_path: str) -> tuple[str, bytes]:
        try:
            raw = raw_path.encode("ascii")
        except UnicodeEncodeError:
            raise bad_parameter("path", "encoded_ascii_required") from None
        prefix = self.prefix.encode("ascii")
        if not raw.startswith(prefix) or raw[len(prefix):len(prefix)+1] not in (b"", b"/", b"?"):
            raise AppError("not_found")
        suffix = raw[len(prefix):]
        path, separator, query = suffix.partition(b"?")
        path = path or b"/"
        base = self.base_path_bytes.rstrip(b"/")
        if base and path != base and not path.startswith(base + b"/"):
            raise bad_parameter("path", "outside_registered_base_path")
        if self.base_query_bytes:
            if self.base_query_forwarded:
                if query != self.base_query_bytes and not query.startswith(self.base_query_bytes + b"&"):
                    raise bad_parameter("path", "base_query_not_forwarded")
            else:
                query = self.base_query_bytes + (b"&" + query if separator else b"")
            separator = b"?"
        return f"{self.upstream_scheme}://{self.upstream_authority}", path + (b"?" + query if separator else b"")

    def summary(self, listen_port: int) -> dict:
        address = f"http://127.0.0.1:{listen_port}{self.prefix}{self.base_path_bytes.decode('ascii')}"
        return {"line_id": self.line_id, "revision": self.revision,
                "upstream": f"{self.upstream_scheme}://{self.upstream_authority}{self.base_path_bytes.decode('ascii')}",
                "proxy_url": address, "provider_hint": self.provider_hint,
                "origin_kind": self.origin_kind, "client": self.client,
                "client_version": self.client_version, "state": self.state,
                "capture_enabled": self.capture_enabled,
                "recording_session_id": self.recording_session_id,
                "control_session_id": self.control_session_id,
                "forwarding_lease_id": self.forwarding_lease_id}


def parse_line(spec: dict, *, line_id: str | None = None) -> Line:
    address = spec.get("upstream_url")
    if not isinstance(address, str) or not address.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in address):
        raise bad_parameter("upstream_url", "encoded_http_url_required")
    try:
        url = urlsplit(address)
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.password is not None or "#" in address:
            raise ValueError
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        if not 1 <= port <= 65535 or "\\" in address or re.search(r"%(?![0-9a-fA-F]{2})", url.path + url.query):
            raise ValueError
    except ValueError:
        raise bad_parameter("upstream_url", "invalid_http_target") from None
    hint = spec.get("provider_hint") or ("ipv6" if ":" in url.hostname else url.hostname)
    if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", hint) is None:
        raise bad_parameter("provider_hint", "invalid_path_component")
    origin = spec.get("origin_kind", "manual")
    if origin not in ("manual", "launch", "takeover"):
        raise bad_parameter("origin_kind", "unknown_origin")
    return Line(line_id or str(uuid4()), 1, url.scheme, url.netloc,
                (url.path or "").encode("ascii"), url.query.encode("ascii"),
                url.hostname, port, hint, origin, str(uuid4()),
                spec.get("client"), spec.get("client_version"), spec.get("launch_id"),
                spec.get("base_query_forwarded", False))


class Routes:
    def __init__(self):
        self.lines: dict[str, Line] = {}
        self.connections: dict[str, int] = {}

    def register(self, line: Line) -> Line:
        if line.line_id in self.lines:
            return self.lines[line.line_id]
        if sum(item.state == "active" for item in self.lines.values()) >= 64:
            raise AppError("busy", details={"reason": "active_line_limit", "maximum": 64})
        self.lines[line.line_id] = line
        self.connections[line.line_id] = 0
        return line

    def resolve(self, line_id: str) -> Line:
        line = self.lines.get(line_id)
        if line is None or line.state != "active":
            raise AppError("not_found")
        return line

    def capture(self, ids: list[str], owner: str | None, session: str | None) -> None:
        for line_id in ids:
            line = self.resolve(line_id)
            self.lines[line_id] = replace(line, revision=line.revision + 1,
                                          capture_enabled=session is not None,
                                          control_session_id=owner, recording_session_id=session)

    def retire(self, line_id: str) -> None:
        line = self.resolve(line_id)
        if self.connections.get(line_id) or line.capture_enabled:
            raise AppError("busy")
        self.lines[line_id] = replace(line, state="released", revision=line.revision + 1)

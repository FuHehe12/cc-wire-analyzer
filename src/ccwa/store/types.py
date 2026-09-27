# feature_ids: REC-01, REC-04, REC-09
"""Recorder messages and immutable raw read results."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

from ccwa.core.ids import ExchangeKey, encode_step_id, parse_uuid
from ccwa.core.errors import bad_parameter


@dataclass(frozen=True)
class ExchangeStart:
    line_id: str
    method: str
    request_target_safe: str
    upstream_safe: str
    headers: tuple = ()
    exchange_id: UUID | None = None
    started_utc_us: int | None = None
    started_mono_ns: int | None = None
    launch_id: str | None = None
    recording_session_id: str | None = None
    control_session_id: str | None = None
    client_hint: str | None = None
    provider_hint: str | None = None

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        data = dict(value)
        for old, new in (("path", "request_target_safe"), ("request_headers", "headers")):
            if old in data:
                data[new] = data.pop(old)
        if "started_at" in data:
            dt = datetime.fromisoformat(data.pop("started_at").replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise bad_parameter("started_at", "timezone_required")
            data["started_utc_us"] = int(dt.timestamp() * 1_000_000)
        return cls(**data)


@dataclass
class CaptureHandle:
    key: ExchangeKey
    day: str
    seen: dict = field(default_factory=lambda: {"request": 0, "response": 0})
    queued_bytes: int = 0
    queued_segments: int = 0
    abandoned: str | None = None
    finished: bool = False
    failed: bool = False

    @property
    def step_id(self) -> str:
        return encode_step_id(self.key)


@dataclass(frozen=True)
class RawRead:
    start: int
    end: int
    available_end: int
    observed_end: int | None
    fidelity: str
    capture_state: str
    bytes: bytes
    integrity: str
    as_of_commit_seq: int


@dataclass(frozen=True)
class RecorderLimits:
    total_bytes: int = 64 * 1024 * 1024
    exchange_bytes: int = 8 * 1024 * 1024
    total_segments: int = 4096
    exchange_segments: int = 512
    active_exchanges: int = 256
    control_bytes: int = 1024 * 1024
    control_events: int = 4096
    flush_seconds: float = .1
    batch_bytes: int = 1024 * 1024

    def __post_init__(self):
        if any(type(value) not in (int, float) or value <= 0 for value in vars(self).values()):
            raise ValueError("Recorder budgets must be positive")
        if self.control_events <= self.active_exchanges or self.control_bytes < self.active_exchanges*2048:
            raise ValueError("Control budget must reserve one terminal per active exchange")


def safe_headers(headers):
    """Redact even if caller already did; duplicates and order remain facts."""
    sensitive = {"authorization", "proxy-authorization", "x-api-key", "api-key",
                 "cookie", "set-cookie", "x-auth-token", "x-goog-api-key", "x-amz-security-token",
                 "x-dashscope-api-key"}
    result = []
    for item in headers:
        name, value = item[:2]
        name = name.decode("latin-1") if isinstance(name, bytes) else str(name)
        value = value.decode("latin-1") if isinstance(value, bytes) else str(value)
        redacted = name.lower() in sensitive or (len(item) > 2 and bool(item[2]))
        result.append((name, "[REDACTED]" if redacted else value, int(redacted)))
    return result

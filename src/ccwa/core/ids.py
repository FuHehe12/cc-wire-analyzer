# feature_ids: APP-04, REC-04, NFR-07
"""Canonical identities. Dates are locations, never embedded into step IDs."""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from ccwa.core.errors import bad_parameter


def parse_uuid(value: object, field: str = "source_id") -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value
    ) is None:
        raise bad_parameter(field, "expected_uuid")
    return UUID(value)


def parse_day(value: object) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise bad_parameter("day", "expected_calendar_date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise bad_parameter("day", "invalid_calendar_date") from None


@dataclass(frozen=True)
class ExchangeKey:
    source_id: UUID
    exchange_id: UUID

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_id", parse_uuid(self.source_id, "source_id"))
        object.__setattr__(self, "exchange_id", parse_uuid(self.exchange_id, "exchange_id"))

    def to_dict(self) -> dict[str, str]:
        return {"source_id": str(self.source_id), "exchange_id": str(self.exchange_id)}


@dataclass(frozen=True)
class DayRef:
    source_id: UUID
    day: date

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_id", parse_uuid(self.source_id))
        object.__setattr__(self, "day", parse_day(self.day))

    def to_dict(self) -> dict[str, str]:
        return {"source_id": str(self.source_id), "day": self.day.isoformat()}


def encode_step_id(key: ExchangeKey) -> str:
    if not isinstance(key, ExchangeKey):
        raise TypeError("encode_step_id requires ExchangeKey")
    token = base64.urlsafe_b64encode(key.source_id.bytes + key.exchange_id.bytes)
    return "st_" + token.decode("ascii").rstrip("=")


def decode_step_id(value: object) -> ExchangeKey:
    if not isinstance(value, str) or re.fullmatch(r"st_[A-Za-z0-9_-]{43}", value) is None:
        raise bad_parameter("step_id", "invalid_step_id")
    try:
        payload = base64.b64decode(value[3:] + "=", altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise bad_parameter("step_id", "invalid_step_id") from None
    if len(payload) != 32:
        raise bad_parameter("step_id", "invalid_step_id")
    key = ExchangeKey(UUID(bytes=payload[:16]), UUID(bytes=payload[16:]))
    if encode_step_id(key) != value:
        raise bad_parameter("step_id", "noncanonical_step_id")
    return key

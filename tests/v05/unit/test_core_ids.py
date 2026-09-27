# feature_ids: APP-04, REC-04, NFR-07
"""Identity tests use deterministic synthetic UUIDs, never recording files."""
from datetime import date, datetime
from uuid import UUID

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef, ExchangeKey, decode_step_id, encode_step_id, parse_uuid

pytestmark = pytest.mark.unit


def test_step_id_roundtrip_preserves_both_full_uuid_values():
    values = (0, 1, 2**64 - 1, 2**64, 2**127, 2**128 - 1)
    encoded = set()
    for source in values:
        for exchange in values:
            key = ExchangeKey(UUID(int=source), UUID(int=exchange))
            step_id = encode_step_id(key)
            assert len(step_id) == 46
            assert "=" not in step_id
            assert decode_step_id(step_id) == key
            encoded.add(step_id)
    assert len(encoded) == len(values) ** 2


@pytest.mark.parametrize("value", [None, 42, "", "../2026-09-27", "st_" + "A" * 42,
                                        "st_" + "A" * 44, "st_" + "A" * 43 + "=",
                                        "st_" + "/" * 43, "st_" + "A" * 42 + "B"])
def test_step_id_rejects_path_padding_and_noncanonical_pad_bits(value):
    with pytest.raises(AppError) as caught:
        decode_step_id(value)
    assert caught.value.code == "bad_parameter"
    assert caught.value.details["field"] == "step_id"


def test_uuid_normalizes_hex_case_but_rejects_non_uuid_syntax():
    assert str(parse_uuid("AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA")) == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    for value in ("a" * 32, "{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}", "../../", False):
        with pytest.raises(AppError):
            parse_uuid(value)


def test_dayref_is_a_calendar_location_not_a_path_or_identity():
    source = UUID(int=7)
    ref = DayRef(source, "2024-02-29")
    assert ref.day == date(2024, 2, 29)
    assert ref.to_dict() == {"source_id": str(source), "day": "2024-02-29"}
    for invalid in ("2023-02-29", "2026-09-31", "2026-9-27", "../2026-09-27",
                    "2026-09-27T00:00:00Z", datetime(2026, 9, 27), None):
        with pytest.raises(AppError):
            DayRef(source, invalid)


def test_exchange_key_explicit_serialization_and_invalid_component():
    key = ExchangeKey(str(UUID(int=1)), str(UUID(int=2)))
    assert key.to_dict() == {"source_id": str(UUID(int=1)), "exchange_id": str(UUID(int=2))}
    with pytest.raises(AppError):
        ExchangeKey(UUID(int=1), "2026-09-27")

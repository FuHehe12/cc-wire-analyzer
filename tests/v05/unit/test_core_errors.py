# feature_ids: APP-04, NFR-07, NFR-08
"""Complete catalog and safe, bounded action contracts."""
import pytest
from jsonschema import ValidationError

from ccwa.core.errors import (ACTION_LABELS, ACTION_PARAMETERS, ERROR_CATALOG,
                              AppError, ErrorAction, action_catalog)
from ccwa.core.schema import dumps, public_definitions, validate_json

pytestmark = pytest.mark.unit


def test_every_error_serializes_against_schema_with_expected_http_and_three_languages():
    definitions = public_definitions()
    assert len(ERROR_CATALOG) == 34
    for code, entry in ERROR_CATALOG.items():
        error = AppError(code)
        assert error.http_status == entry.http_status
        envelope = error.to_dict("rq_synthetic")
        assert envelope["error"]["code"] == code
        assert envelope["request_id"] == "rq_synthetic"
        assert set(entry.to_dict()["messages"]) == {"zh", "en", "ja"}
        assert all(entry.to_dict()["messages"].values())
        validate_json({"$ref": "#/$defs/AppError", "$defs": definitions}, envelope["error"])
    assert "invalid_filter" not in ERROR_CATALOG
    assert "unsupported_filter" not in ERROR_CATALOG


@pytest.mark.parametrize("code,status,exit_code", [
    ("bad_parameter", 400, 2), ("raw_range_missing", 409, 4),
    ("integrity_failed", 409, 4), ("capability_required", 403, 4),
    ("internal", 500, 1), ("storage_unavailable", 503, 1),
])
def test_known_public_status_and_cli_mappings(code, status, exit_code):
    error = AppError(code)
    assert (error.http_status, error.cli_exit_code) == (status, exit_code)


def test_unknown_error_and_action_cannot_leak_as_ad_hoc_contract():
    with pytest.raises(ValueError):
        AppError("exception-name-from-upstream")
    with pytest.raises(ValueError):
        ErrorAction("run_command")
    for kind, params in (("none", {"url": "https://bad.test"}),
                         ("open_settings", {"panel": "javascript:alert(1)"}),
                         ("open_settings", {"panel": None}),
                         ("retry_later", {"retry_after_ms": -1}),
                         ("retry_later", {"retry_after_ms": True}),
                         ("adjust_range", {"available_ranges": [[10, 2]]}),
                         ("review_outcome", {"object_ref": "https://bad.test"})):
        with pytest.raises(ValueError):
            ErrorAction(kind, params)


def test_action_catalog_and_input_snapshots_are_independent_of_caller_mutation():
    assert set(ACTION_LABELS) == set(ACTION_PARAMETERS)
    assert len(action_catalog()) == 11
    params = {"retry_after_ms": 200}
    action = ErrorAction("retry_later", params)
    params["retry_after_ms"] = 999
    assert action.to_dict()["params"]["retry_after_ms"] == 200
    exported = action_catalog()
    exported[0]["labels"]["zh"] = "modified"
    assert action_catalog()[0]["labels"]["zh"] != "modified"
    ranged = ErrorAction("adjust_range", {"available_ranges": [[0, 10]]})
    with pytest.raises(TypeError):
        ranged.params["available_ranges"][0][1] = 99


def test_serialization_rejects_objects_non_finite_numbers_and_non_string_keys():
    class Secret:
        password = "never serialize __dict__"
    for invalid in (Secret(), float("nan"), float("inf"), {1: "x"}, "bad\ud800"):
        with pytest.raises(TypeError):
            dumps(invalid)
    with pytest.raises(ValidationError):
        validate_json(public_definitions()["PageRequest"], {"limit": True})


def test_exported_action_schema_rejects_wrong_parameter_types_and_extra_keys():
    defs = public_definitions()
    schema = {"$ref": "#/$defs/ErrorAction", "$defs": defs}
    for payload in ({"kind": "retry_later", "params": {"retry_after_ms": "now"}},
                    {"kind": "open_settings", "params": {"panel": "javascript:x"}},
                    {"kind": "none", "params": {"url": "https://bad.test"}}):
        with pytest.raises(ValidationError):
            validate_json(schema, payload)

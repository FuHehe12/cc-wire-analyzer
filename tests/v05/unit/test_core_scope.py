# feature_ids: APP-04, REC-04, NFR-07, NFR-10
"""Pure parameter boundaries; no catalog dates are guessed or read."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from ccwa.core.errors import AppError
from ccwa.core.ids import DayRef
from ccwa.core.schema import public_definitions, validate_json
from ccwa.core.scope import ResolvedScope, parse_scope_page, resolve_scope

pytestmark = pytest.mark.unit
NOW = datetime(2026, 9, 27, 0, 30, tzinfo=timezone.utc)


def parse(params=(), **kwargs):
    return parse_scope_page(params, now=NOW, **kwargs)


def test_default_time_and_explicit_page_defaults_cross_utc_day():
    scope, page = parse()
    assert scope.source == "local"
    assert scope.since == NOW - timedelta(days=1)
    assert scope.until == NOW
    assert page.to_dict() == {"limit": 50, "max_bytes": 65536, "view": "summary",
                              "format": "json", "cursor": None, "snapshot_id": None}


def test_repeated_filters_are_and_groups_or_values_and_canonicalized():
    scope, page = parse([("model", "z-new-model"), ("model", "a"), ("model", "a"),
                         ("client", "unrecognized-client"), ("star", "false"), ("limit", "300")])
    assert scope.model == ("a", "z-new-model")
    assert scope.client == ("unrecognized-client",)
    assert scope.star is False
    assert page.limit == 300


def test_time_offsets_normalize_without_losing_half_open_boundary():
    scope, _ = parse({"since": "2026-09-27T00:00:00+08:00", "until": "2026-09-27T02:00:00+08:00"})
    assert scope.to_dict()["since"] == "2026-09-26T16:00:00Z"
    assert scope.to_dict()["until"] == "2026-09-26T18:00:00Z"


@pytest.mark.parametrize("params,field", [
    ({"bogus": "secret-input"}, "bogus"), ({"model": []}, "model"),
    ({"session": "x", "exclude_session": "y"}, "exclude_session"),
    ({"session": "../../x"}, "session"), ({"source": "../local"}, "source_id"),
    ({"limit": True}, "limit"), ({"limit": 0}, "limit"), ({"limit": "1.0"}, "limit"),
    ({"limit": "501"}, "limit"), ({"max_bytes": 1048577}, "max_bytes"),
    ({"view": "raw"}, "view"), ({"format": "yaml"}, "format"),
    ({"status": "success"}, "status"), ({"kind": "made-up"}, "kind"),
    ({"star": 1}, "star"), ({"star": "yes"}, "star"),
    ({"cursor": "../cursor"}, "cursor"), ({"snapshot_id": "x/y"}, "snapshot_id"),
    ({"since": "2026-09-27"}, "since"), ({"since": "2026-09-27T00:00:00"}, "since"),
    ({"since": "2026-09-27T00:00:00+01:60"}, "since"),
    ({"since": "2026-09-27T00:00:00.1234567Z"}, "since"),
    ({"since": "2026-09-27T00:00:00Z", "until": "2026-09-27T00:00:00Z"}, "until"),
    ([ ("limit", "1"), ("limit", "2") ], "limit"),
    ({"model": "surrogate\ud800"}, "model"),
])
def test_invalid_inputs_report_public_parameter_errors_without_echoing_values(params, field):
    with pytest.raises(AppError) as caught:
        parse(params)
    error = caught.value
    assert error.code == "bad_parameter"
    assert error.http_status == 400
    assert error.details["field"] == field
    assert "secret-input" not in str(error.to_dict("rq_test"))


def test_unsupported_valid_filter_is_not_silently_ignored():
    with pytest.raises(AppError) as caught:
        parse({"star": "true"}, supported_filters=("source",))
    assert caught.value.details == {"field": "star", "reason": "unsupported_parameter"}


def test_session_client_session_and_sessions_default_do_not_guess_days():
    session_scope, _ = parse({"session": "ses_v1_sample"})
    assert session_scope.time_mode == "session"
    assert session_scope.since is session_scope.until is None
    client_scope, _ = parse({"client_session_id": "客户端原号"})
    assert client_scope.time_mode == "all"
    all_scope, page = parse(default_range="all", default_limit=20)
    assert all_scope.since is all_scope.until is None
    assert page.limit == 20
    with pytest.raises(AppError) as caught:
        resolve_scope(session_scope)
    assert caught.value.code == "capability_unavailable"
    assert caught.value.details["required_capabilities"] == ["catalog"]


def test_resolution_is_only_by_injected_catalog_resolver():
    scope, _ = parse({"source": "all"})
    class Resolver:
        def resolve(self, received):
            assert received is scope
            return ResolvedScope(received, (str(UUID(int=1)),), (DayRef(UUID(int=1), "2026-09-26"),), 9)
    resolved = resolve_scope(scope, Resolver())
    assert resolved.catalog_revision == 9
    assert resolved.days[0].to_dict()["day"] == "2026-09-26"


def test_explicit_serializations_validate_against_exported_schemas():
    scope, page = parse({"source": str(UUID(int=1)), "kind": ["main", "security"]})
    defs = public_definitions()
    for name, value in (("Scope", scope.to_dict()), ("PageRequest", page.to_dict())):
        validate_json({"$ref": "#/$defs/" + name, "$defs": defs}, value)


def test_clock_must_be_injected_and_aware():
    with pytest.raises(ValueError):
        parse_scope_page({}, now=datetime(2026, 9, 27))

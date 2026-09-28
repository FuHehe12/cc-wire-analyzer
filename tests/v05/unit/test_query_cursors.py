"""A cursor cannot change operation, filter, budget or survive its boot/expiry."""
import pytest

from ccwa.core.errors import AppError
from ccwa.query.cursors import Cursors
from ccwa.query.filtering import matches
from ccwa.core.scope import Scope


def test_cursor_integrity_expiry_and_bindings():
    now = [100]
    cursors = Cursors(clock=lambda: now[0], secret=b"fixture")
    token = cursors.encode("steps.list", "qs_fixture", 12, params={"model": ["m"]}, expires_at=110, budget=8192)
    value = cursors.decode(token, "steps.list")
    cursors.verify(value, {"model": ["m"]}, 8192)
    for args in (({"model": ["other"]}, 8192), ({"model": ["m"]}, 4096)):
        with pytest.raises(AppError) as conflict:
            cursors.verify(value, *args)
        assert conflict.value.code == "cursor_mismatch"
    with pytest.raises(AppError):
        cursors.decode(token, "sessions.list")
    with pytest.raises(AppError):
        Cursors(clock=lambda: 100).decode(token, "steps.list")
    with pytest.raises(AppError) as invalid:
        cursors.decode(token[:-6] + "abcdef", "steps.list")
    assert invalid.value.code == "bad_parameter" and invalid.value.details["reason"] == "invalid_cursor"
    assert invalid.value.action.kind == "restart_query"
    now[0] = 110
    with pytest.raises(AppError) as expired:
        cursors.decode(token, "steps.list")
    assert expired.value.code == "cursor_expired"


def test_one_scope_predicate_handles_group_or_field_and_exclusion():
    row = {"source_id": "s", "started_utc_us": 1_000_000, "client": "claude", "model": "m2",
           "protocol": "messages", "kind": "main", "status": "ok", "session_id": "a",
           "tool_names": ["read"], "annotation": {"star": True}}
    scope = Scope(client=("claude", "dsh"), model=("m1", "m2"), tool="read", star=True)
    assert matches(row, scope, "s")
    assert not matches(row, Scope(exclude_session="a"), "s")
    assert not matches(row, Scope(client=("opencode",)), "s")
    assert matches(row, Scope(model=("other",)), "s", without="model")

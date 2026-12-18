# feature_ids: APP-04
"""The installed entry and HTTP share a bounded, fault-tolerant guide."""
import json

import pytest

from ccwa import entry
from ccwa.core.schema import dumps
from ccwa.query.registry import Registry

pytestmark = pytest.mark.unit


def test_top_level_help_is_the_shared_bounded_guide(capsys):
    try:
        result = entry.main(["--help"])
    except SystemExit as error:
        result = error.code
    output = capsys.readouterr().out
    expected = entry._registry().render(entry._registry().help(), "markdown")
    assert result == 0
    assert output.strip() == expected.strip()
    assert "query <operation_id>" in output
    assert len(output.encode()) <= 8192


def test_guide_markdown_fits_first_call_budget():
    registry = entry._registry()
    assert len(registry.render(registry.help(), "markdown").encode()) <= 8192


@pytest.mark.parametrize("format_name", ["markdown", "html"])
def test_wrapped_http_guide_shares_cli_metadata_and_stays_within_budget(format_name):
    from ccwa.app.runtime import envelope
    registry = entry._registry()
    guide = registry.help()
    text = registry.render(envelope(guide), format_name)
    assert len(text.encode()) <= 8192
    from html import unescape
    visible = unescape(text) if format_name == "html" else text
    for row in guide["operations"]:
        assert row["operation_id"] in visible and row["summary"] in visible
        assert all(question in visible for question in row["question_ids"])
    if format_name == "markdown":
        assert text == registry.render(guide, "markdown")
    else:
        assert "<script>alert(" not in registry.render(envelope(guide | {"usage": "<script>alert(1)</script>"}), "html")


def test_complete_index_keeps_question_ids_and_summaries_inside_budget():
    data = entry._registry().help()
    assert "fallback" not in data["usage"]
    assert all(row.get("summary") and "question_ids" in row for row in data["operations"])
    assert len(dumps(data).encode()) <= 7500
    assert "max_bytes" in data["usage"] and "16384" in data["usage"]


def test_guide_separates_session_identifiers_and_tool_aggregates():
    registry = entry._registry()
    data = registry.help()
    rows = {row["operation_id"]: row for row in data["operations"]}
    assert "client_session_id" in rows["sessions.list"]["summary"]
    assert "thread candidates" in rows["threads.resolve"]["summary"]
    assert "group_by=tool" in rows["tools.list"]["summary"]
    assert "Q-16" in rows["tools.list"]["question_ids"]
    assert "distinct" in rows["tools.get"]["summary"]
    assert "tools.list" in rows["stats.get"]["summary"]
    assert "exclude_session" in data["usage"] and "client_session_id" in data["usage"]
    for name in ("tools.list", "steps.list", "sessions.list", "search.list"):
        operation, = registry.help(name)["operations"]
        params = operation["params_schema"]["properties"]
        assert "CCWA" in params["session"]["description"] and "CCWA" in params["exclude_session"]["description"]
        assert "native" in params["client_session_id"]["description"]
    for name in ("tools.list", "sessions.list", "tools.get", "steps.list", "stats.get", "threads.resolve"):
        assert rows[name]["summary"] == registry.get(name).summary
    assert registry.validate_params("tools.list", {"session": "s", "group_by": "tool"})["group_by"] == "tool"
    assert "tool" not in registry.help("stats.get")["operations"][0]["params_schema"]["properties"]["group_by"]["items"]["enum"]


def test_step_and_tool_filters_show_the_product_session_parameter_in_both_help_levels():
    registry = entry._registry()
    data = registry.help()
    rows = {row["operation_id"]: row for row in data["operations"]}
    assert "exclude_session=session_..." in data["usage"]
    for name in ("steps.list", "tools.list"):
        assert "session=session_..." in rows[name]["summary"]
        topic, = registry.help(name)["operations"]
        props = topic["params_schema"]["properties"]
        assert "session=session_..." in props["session"]["description"]
        assert "session_id" in props["client_session_id"]["description"]
        # A client can choose the same prefix. The parameter determines the namespace.
        value = "session_" + "2" * 24
        for parameter in ("session", "exclude_session", "client_session_id"):
            assert registry.validate_params(name, {parameter: value})[parameter] == value


def test_metadata_failure_falls_back_to_registered_routes(monkeypatch):
    registry = entry._registry()
    def broken():
        raise ValueError("broken derived metadata")
    monkeypatch.setattr(registry, "specs", broken)
    data = registry.help()
    assert data["operations"]
    assert "runtime.get" in {row["operation_id"] for row in data["operations"]}
    assert "fallback" in data["usage"]


def test_empty_registry_still_has_actionable_help():
    data = Registry().help()
    assert data["operations"]
    assert "fallback" in data["usage"]


def test_cli_registry_failure_still_returns_static_guide(monkeypatch, capsys):
    def broken():
        raise ValueError("broken registry")
    monkeypatch.setattr(entry, "_registry", broken)
    assert entry.main(["help", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["operations"] and "fallback" in data["usage"]

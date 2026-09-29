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

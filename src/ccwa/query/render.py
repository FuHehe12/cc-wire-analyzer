# feature_ids: APP-04, APP-05, NFR-08
"""Read-only formats of the same already-serialized DTO."""
from __future__ import annotations

from typing import Any

from ccwa.core.errors import bad_parameter
from ccwa.core.schema import dumps


def render(data: Any, format_name: str = "json", *, html_context=None) -> str:
    if format_name == "json":
        return dumps(data)
    plain = dumps(data, pretty=True)
    if format_name == "markdown":
        if isinstance(data, dict) and set(data) == {"schema_version", "operations", "errors", "actions", "usage"} and not data["errors"] and not data["actions"]:
            from ccwa.query.guide import markdown
            return markdown(data)
        # Indented code cannot be closed by text that happens to contain ```.
        return "\n".join("    " + line for line in plain.splitlines()) + "\n"
    if format_name == "html":
        from ccwa.query.html_views import document
        return document(data, html_context)
    raise bad_parameter("format", "unsupported_format")

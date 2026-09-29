# feature_ids: APP-04, APP-05, NFR-08
"""Read-only formats of the same already-serialized DTO."""
from __future__ import annotations

from typing import Any

from ccwa.core.errors import bad_parameter
from ccwa.core.schema import dumps


def render(data: Any, format_name: str = "json", *, html_context=None) -> str:
    if format_name == "json":
        return dumps(data)
    from ccwa.query.guide import index_data, markdown
    index = index_data(data)
    if index is not None and format_name in {"markdown", "html"}:
        text = markdown(index)
        if format_name == "markdown":
            return text
        from html import escape
        from ccwa.query.html_shell import shell, HtmlContext
        # The index contains no recorded result or coverage to hide. Reuse the
        # exact CLI text once rather than expanding it plus a second JSON copy.
        return shell('<pre class="text">'+escape(text)+'</pre>', html_context or HtmlContext())
    plain = dumps(data, pretty=True)
    if format_name == "markdown":
        # Indented code cannot be closed by text that happens to contain ```.
        return "\n".join("    " + line for line in plain.splitlines()) + "\n"
    if format_name == "html":
        from ccwa.query.html_views import document
        return document(data, html_context)
    raise bad_parameter("format", "unsupported_format")

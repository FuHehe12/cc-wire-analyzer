# feature_ids: APP-04, APP-05, NFR-08
"""Read-only formats of the same already-serialized DTO."""
from __future__ import annotations

import html
from typing import Any

from ccwa.core.errors import bad_parameter
from ccwa.core.schema import dumps


def render(data: Any, format_name: str = "json") -> str:
    if format_name == "json":
        return dumps(data)
    plain = dumps(data, pretty=True)
    if format_name == "markdown":
        # Indented code cannot be closed by text that happens to contain ```.
        return "\n".join("    " + line for line in plain.splitlines()) + "\n"
    if format_name == "html":
        return ('<!doctype html><html lang="en"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>CCWA API</title><body><pre>' + html.escape(plain, quote=True)
                + '</pre></body></html>')
    raise bad_parameter("format", "unsupported_format")

# feature_ids: APP-04, REC-04, NFR-07, NFR-10
"""Pure query validation; catalog resolution is an explicit later dependency."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.ids import DayRef, parse_uuid

REQUEST_KINDS = ("main", "subagent", "title", "compact", "security", "count_tokens",
                 "quota_probe", "hook_eval", "notify_eval", "self_prompt", "other")
STATUS_VALUES = ("ok", "upstream_error", "network_error", "cancelled", "interrupted", "pending", "unknown")
REPEATED_FIELDS = frozenset({"client", "protocol", "provider", "model", "kind", "status"})
SCOPE_FIELDS = REPEATED_FIELDS | frozenset({"source", "since", "until", "session",
    "exclude_session", "client_session_id", "thread_id", "include_descendants", "launch_id", "line_id", "tool", "star"})
PAGE_FIELDS = frozenset({"limit", "max_bytes", "view", "format", "cursor", "snapshot_id"})
QueryInput = Mapping[str, Any] | Iterable[tuple[str, Any]]


def query_values(params: QueryInput) -> dict[str, list[Any]]:
    """Preserve repeats from HTTP pairs; never let a dict silently discard them."""
    items = params.items() if isinstance(params, Mapping) else params
    result: dict[str, list[Any]] = {}
    try:
        for key, value in items:
            if not isinstance(key, str):
                raise bad_parameter("parameters", "invalid_parameter_name")
            values = list(value) if isinstance(value, (tuple, list)) else [value]
            if not values:
                raise bad_parameter(key, "empty_values")
            result.setdefault(key, []).extend(values)
            if len(result[key]) > 100 or len(result) > 100:
                raise bad_parameter(key, "too_many_values")
    except (TypeError, ValueError):
        raise bad_parameter("parameters", "expected_query_pairs") from None
    return result


def _text(value: Any, field: str, maximum: int = 1024) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise bad_parameter(field, "expected_nonempty_text")
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise bad_parameter(field, "invalid_character")
    return value


def _opaque(value: Any, field: str, maximum: int = 256) -> str:
    value = _text(value, field, maximum)
    if re.fullmatch(r"[A-Za-z0-9_-]+", value) is None:
        raise bad_parameter(field, "invalid_identifier")
    return value


def parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", value
    ) is None:
        raise bad_parameter(field, "expected_rfc3339_timestamp")
    # datetime accepts offset minutes >=60 by normalizing; RFC3339 does not.
    if value[-1] != "Z" and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
        raise bad_parameter(field, "invalid_offset")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise bad_parameter(field, "invalid_timestamp") from None


def utc_text(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _positive(value: Any, field: str, maximum: int) -> int:
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= maximum:
        raise bad_parameter(field, "integer_out_of_range")
    return value


@dataclass(frozen=True)
class Scope:
    source: str = "local"
    since: datetime | None = None
    until: datetime | None = None
    session: str | None = None
    exclude_session: str | None = None
    client_session_id: str | None = None
    thread_id: str | None = None
    include_descendants: bool = False
    launch_id: str | None = None
    line_id: str | None = None
    client: tuple[str, ...] = ()
    protocol: tuple[str, ...] = ()
    provider: tuple[str, ...] = ()
    model: tuple[str, ...] = ()
    kind: tuple[str, ...] = ()
    status: tuple[str, ...] = ()
    tool: str | None = None
    star: bool | None = None
    time_mode: str = "recent"

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "since": utc_text(self.since), "until": utc_text(self.until),
                "session": self.session, "exclude_session": self.exclude_session,
                "client_session_id": self.client_session_id, "client": list(self.client),
                "thread_id": self.thread_id, "include_descendants": self.include_descendants,
                "launch_id": self.launch_id, "line_id": self.line_id,
                "protocol": list(self.protocol), "provider": list(self.provider),
                "model": list(self.model), "kind": list(self.kind), "status": list(self.status),
                "tool": self.tool, "star": self.star, "time_mode": self.time_mode}


@dataclass(frozen=True)
class PageRequest:
    limit: int = 50
    max_bytes: int = 65536
    view: str = "summary"
    format: str = "json"
    cursor: str | None = None
    snapshot_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"limit": self.limit, "max_bytes": self.max_bytes, "view": self.view,
                "format": self.format, "cursor": self.cursor, "snapshot_id": self.snapshot_id}


def parse_scope_page(params: QueryInput, *, now: datetime,
                     default_range: str = "recent", default_limit: int = 50,
                     default_view: str = "summary", supported_filters: Iterable[str] = SCOPE_FIELDS,
                     formats: tuple[str, ...] = ("json", "markdown", "html")) -> tuple[Scope, PageRequest]:
    """Normalize pure syntax. Session/all/date membership needs resolve_scope()."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be an explicitly injected aware datetime")
    if default_range not in ("recent", "all", "object"):
        raise ValueError("Invalid operation default range")
    values = query_values(params)
    supported = frozenset(supported_filters)
    if supported - SCOPE_FIELDS:
        raise ValueError("Invalid supported filter declaration")
    for name, raw in values.items():
        if name not in supported | PAGE_FIELDS:
            raise bad_parameter(name, "unsupported_parameter")
        if name not in REPEATED_FIELDS and len(raw) != 1:
            raise bad_parameter(name, "duplicate_parameter")
    single = {name: raw[0] for name, raw in values.items() if name not in REPEATED_FIELDS}
    source = single.get("source", "all" if "thread_id" in single else "local")
    if source not in ("local", "all"):
        source = str(parse_uuid(source))
    session = _opaque(single["session"], "session") if "session" in single else None
    excluded = _opaque(single["exclude_session"], "exclude_session") if "exclude_session" in single else None
    if session is not None and excluded is not None:
        raise bad_parameter("exclude_session", "mutually_exclusive_with_session")
    client_session = _text(single["client_session_id"], "client_session_id") if "client_session_id" in single else None
    thread_id = _opaque(single["thread_id"], "thread_id") if "thread_id" in single else None
    descendants = single.get("include_descendants", False)
    if descendants in ("true", "false"):
        descendants = descendants == "true"
    if type(descendants) is not bool:
        raise bad_parameter("include_descendants", "expected_boolean")
    if descendants and thread_id is None:
        raise bad_parameter("include_descendants", "thread_id_required")
    launch_id = str(parse_uuid(single["launch_id"], "launch_id")) if "launch_id" in single else None
    line_id = str(parse_uuid(single["line_id"], "line_id")) if "line_id" in single else None
    since = parse_timestamp(single["since"], "since") if "since" in single else None
    until = parse_timestamp(single["until"], "until") if "until" in single else None
    current = now.astimezone(timezone.utc)
    if since is not None or until is not None:
        since = since if since is not None else current - timedelta(days=1)
        until = until if until is not None else current
        time_mode = "explicit"
    elif session is not None:
        time_mode = "session"
    elif any((client_session, thread_id, launch_id, line_id)) or default_range == "all":
        time_mode = "all"
    elif default_range == "object":
        time_mode = "object"
    else:
        since, until, time_mode = current - timedelta(days=1), current, "recent"
    if since is not None and until is not None and until <= since:
        raise bad_parameter("until", "must_be_after_since")
    repeated: dict[str, tuple[str, ...]] = {}
    for name in REPEATED_FIELDS:
        entries = tuple(sorted(set(_text(v, name) for v in values.get(name, []))))
        allowed = REQUEST_KINDS if name == "kind" else STATUS_VALUES if name == "status" else None
        if allowed is not None and any(v not in allowed for v in entries):
            raise bad_parameter(name, "unknown_enum_value")
        repeated[name] = entries
    star = single.get("star")
    if "star" in single:
        if star in ("true", "false"):
            star = star == "true"
        elif type(star) is not bool:
            raise bad_parameter("star", "expected_boolean")
    scope = Scope(source=source, since=since, until=until, session=session,
                  exclude_session=excluded, client_session_id=client_session, **repeated,
                  thread_id=thread_id, include_descendants=descendants, launch_id=launch_id, line_id=line_id,
                  tool=_text(single["tool"], "tool") if "tool" in single else None,
                  star=star, time_mode=time_mode)
    view, format_name = single.get("view", default_view), single.get("format", "json")
    if view not in ("summary", "outline", "full"):
        raise bad_parameter("view", "unknown_enum_value")
    if format_name not in formats:
        raise bad_parameter("format", "unsupported_format")
    cursor = single.get("cursor")
    if cursor is not None:
        cursor = _text(cursor, "cursor", 8192)
        if re.fullmatch(r"[A-Za-z0-9_.-]+", cursor) is None:
            raise bad_parameter("cursor", "invalid_cursor")
    snapshot = _opaque(single["snapshot_id"], "snapshot_id") if "snapshot_id" in single else None
    page = PageRequest(_positive(single.get("limit", default_limit), "limit", 500),
                       _positive(single.get("max_bytes", 65536), "max_bytes", 1048576),
                       view, format_name, cursor, snapshot)
    return scope, page


@dataclass(frozen=True)
class ResolvedScope:
    scope: Scope
    source_ids: tuple[str, ...]
    days: tuple[DayRef, ...]
    catalog_revision: int


class ScopeResolver(Protocol):
    def resolve(self, scope: Scope) -> ResolvedScope: ...


def resolve_scope(scope: Scope, resolver: ScopeResolver | None = None) -> ResolvedScope:
    if resolver is None:
        raise AppError("capability_unavailable", details={"required_capabilities": ["catalog"],
                                                         "enabled_capabilities": [], "state": "not_enabled"})
    return resolver.resolve(scope)

# feature_ids: CON-01, NFR-05, NFR-07
"""Small immutable adapter values and strict user argument validation."""
from dataclasses import dataclass
import json
import re
from typing import Mapping

from ccwa.core.errors import AppError, bad_parameter
from ccwa.core.schema import freeze_json, json_value


@dataclass(frozen=True)
class Target:
    key: str
    upstream_url: str
    protocol: str
    provider: str


@dataclass(frozen=True)
class Overlay:
    argv: tuple[str, ...]
    environment: Mapping[str, str]
    files: Mapping[str, bytes]
    warnings: tuple[str, ...] = ()


def mapping(value):
    if not isinstance(value, Mapping):
        raise AppError("client_config_invalid")
    return json_value(value)


def text(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(ord(c) < 32 for c in value):
        raise AppError("client_config_invalid")
    return value


def merge(base, override):
    result = mapping(base)
    for key, value in mapping(override).items():
        result[key] = merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def encoded(value):
    return json.dumps(json_value(value), ensure_ascii=False, separators=(",", ":"))


def arguments(values, *, switches=(), options=()):
    """Only interactive non-routing options; no positionals or command strings."""
    if not isinstance(values, (list, tuple)) or len(values) > 32:
        raise bad_parameter("argv", "argument_list_required")
    result, index, seen = [], 0, set()
    while index < len(values):
        key = values[index]
        if not isinstance(key, str) or key in seen or key not in (*switches, *options):
            raise bad_parameter("argv", "unsupported_or_duplicate_option")
        seen.add(key)
        result.append(key)
        index += 1
        if key in options:
            if index == len(values):
                raise bad_parameter("argv", "option_value_required")
            value = values[index]
            if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_./:@-]{1,256}", value) is None or value.startswith("-"):
                raise bad_parameter("argv", "invalid_option_value")
            result.append(value)
            index += 1
    return tuple(result)


def check_route_keys(targets, routes):
    if not targets or len({target.key for target in targets}) != len(targets) or set(routes) != {target.key for target in targets}:
        raise AppError("client_config_invalid")
    for value in routes.values():
        text(value)


def immutable_environment(value):
    result = mapping(value)
    if any(not isinstance(key, str) or "=" in key or "\x00" in key or not isinstance(item, str) or "\x00" in item for key, item in result.items()):
        raise AppError("client_config_invalid")
    return freeze_json(result)

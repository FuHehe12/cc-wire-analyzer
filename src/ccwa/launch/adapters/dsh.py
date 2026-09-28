# feature_ids: CON-01, NFR-05
"""DSH effective Cordis rows plus settings snapshot; preserve whole row config."""
import re

from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import Target, Overlay, mapping, text, arguments, encoded, merge, check_route_keys
from ccwa.launch.adapters.pi_defaults import resolve_defaults

PLUGINS = {"@deepseek-ai/dsh-llm-deepseek": "llm-deepseek", "@deepseek-ai/dsh-llm-pi-ai": "llm-pi-ai",
           "@deepseek-ai/dsh-web-search-deepseek": "web-search-deepseek"}
PROTOCOLS = {"openai-completions": "chat", "openai-responses": "responses", "anthropic-messages": "messages"}


def rows(config):
    value = mapping(config)
    entries = value.get("entries")
    if not isinstance(entries, list) or any(not isinstance(row, dict) for row in entries):
        raise AppError("client_config_invalid")
    active = [row for row in entries if row.get("disabled") is not True]
    ids = [row.get("id") for row in active]
    if any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
        raise AppError("client_config_invalid")
    return value, active


def inspect(config, environment):
    value, entries = rows(config)
    settings = mapping(value.get("settings", {}))
    targets = []
    for row in entries:
        namespace = PLUGINS.get(row.get("name"))
        if namespace is None:
            continue
        effective = merge(row.get("config", {}), settings.get(namespace, {}))
        if namespace == "llm-pi-ai":
            effective = resolve_defaults(effective, mapping(value.get("pi_catalog", {})))
            for provider, route in mapping(effective.get("providers", {})).items():
                route = mapping(route)
                if route.get("api") not in PROTOCOLS:
                    raise AppError("client_config_invalid", details={"reason": "unresolved_pi_ai_protocol"})
                targets.append(Target(f"{row['id']}:{provider}", text(route.get("baseURL")), PROTOCOLS[route["api"]], text(provider)))
        else:
            search = namespace == "web-search-deepseek"
            variable = "DEEPSEEK_SEARCH_BASE_URL" if search else "DEEPSEEK_BASE_URL"
            default = "https://api.deepseek.com/anthropic/v1" if search else "https://api.deepseek.com"
            targets.append(Target(row["id"], text(effective.get("baseURL") or environment.get(variable) or default), "messages" if search else "chat", "deepseek-official"))
    if not targets:
        raise AppError("client_config_invalid", details={"reason": "no_resolved_provider_routes"})
    return tuple(targets)


def build(config, environment, routes, argv, directory, profile_id=None):
    targets = inspect(config, environment)
    check_route_keys(targets, routes)
    value, entries = rows(config)
    selected = profile_id or value.get("profile")
    if not isinstance(selected, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", selected) is None or selected.lower() == "desktop":
        raise AppError("client_config_invalid", details={"reason": "registered_cli_profile_required"})
    extra = arguments(argv, options=("--resume",))
    settings = mapping(value.get("settings", {}))
    patches = []
    settings_rows = [row for row in entries if row.get("name") == "@deepseek-ai/dsh-settings-file"]
    if len(settings_rows) != 1:
        raise AppError("client_config_invalid", details={"reason": "settings_provider_must_be_resolved"})
    for row in entries:
        namespace = PLUGINS.get(row.get("name"))
        if namespace is None:
            continue
        effective = merge(row.get("config", {}), settings.get(namespace, {}))
        if namespace == "llm-pi-ai":
            effective = resolve_defaults(effective, mapping(value.get("pi_catalog", {})))
            for provider, route in effective.get("providers", {}).items():
                route["baseURL"] = routes[f"{row['id']}:{provider}"]
        else:
            effective["baseURL"] = routes[row["id"]]
        # PatchOptions replaces this entire config. Include all existing fields.
        patches.append({"id": row["id"], "config": effective})
        settings[namespace] = effective
    settings_row = settings_rows[0]
    private_settings = dict(settings_row.get("config", {}), path=str(directory / "settings.json"))
    patches.append({"id": settings_row["id"], "config": private_settings})
    files = {"overlay.json": encoded(patches).encode("utf-8"), "settings.json": encoded(settings).encode("utf-8")}
    return Overlay(("--profile", selected, "--patch", str(directory / "overlay.json"), *extra), {}, files,
                   ("settings_changes_are_private_to_this_launch", "provider_url_compatibility_is_version_scoped"))

# feature_ids: CON-01, NFR-05
"""Read only the installed OpenCode catalog and names of connected providers."""
import json
from pathlib import Path

from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import mapping


def _read(path, discovery, limit):
    if not discovery.allowed(path):
        raise AppError("client_config_invalid", details={"reason": "catalog_outside_isolated_home"})
    try:
        if path.stat().st_size > limit:
            raise AppError("input_too_large")
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnicodeError):
        raise AppError("client_config_invalid", details={"reason": "provider_catalog_unavailable"}) from None
    return mapping(value)


def resolve_defaults(config, discovery):
    value = mapping(config)
    environment, home = discovery.environment, discovery.user_home
    cache = Path(environment.get("XDG_CACHE_HOME") or home / ".cache") / "opencode/models.json"
    data = Path(environment.get("XDG_DATA_HOME") or home / ".local/share") / "opencode/auth.json"
    catalog = _read(cache, discovery, 16 * 1024 * 1024)
    # Keys establish availability; never copy credentials into the overlay.
    connected = set(_read(data, discovery, 1024 * 1024))
    providers = value.get("provider", {})
    if providers == []:  # OpenCode's legacy empty-map serialization.
        providers = {}
    providers = mapping(providers)
    candidates = set(providers) | connected
    for name in ("model", "small_model"):
        model = value.get(name)
        if isinstance(model, str) and "/" in model:
            candidates.add(model.split("/", 1)[0])
    for name, record in catalog.items():
        if isinstance(record, dict) and any(environment.get(key) for key in record.get("env", []) if isinstance(key, str)):
            candidates.add(name)
    for name in ("enabled_providers", "disabled_providers"):
        if name in value and (not isinstance(value[name], list) or any(not isinstance(item, str) for item in value[name])):
            raise AppError("client_config_invalid")
    enabled = set(value["enabled_providers"]) if "enabled_providers" in value else candidates
    disabled = set(value.get("disabled_providers", []))
    selected = candidates & enabled - disabled
    resolved = {}
    for name in sorted(selected):
        provider = mapping(providers.get(name, {}))
        default = mapping(catalog.get(name, {}))
        options = mapping(provider.get("options", {}))
        if "npm" not in provider and default.get("npm"):
            provider["npm"] = default["npm"]
        if "baseURL" not in options and default.get("api"):
            options["baseURL"] = default["api"]
        provider["options"] = options
        resolved[name] = provider
    value["provider"] = resolved
    return value

# feature_ids: CON-01, NFR-05
"""Read only the installed OpenCode catalog and names of connected providers."""
import json
from pathlib import Path

from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import mapping, merge
from ccwa.launch.adapters.opencode import META, effective_providers


def load_sources(path, cwd, discovery, environment):
    """v2.1.4 file order; managed sources cannot be overridden by content."""
    from ccwa.app.client_inputs import read_config, config_document, environment_refs
    home = discovery.user_home
    default_dir = Path(environment.get("XDG_CONFIG_HOME") or home / ".config") / "opencode"
    global_dir = Path(environment.get("OPENCODE_CONFIG_DIR") or default_dir)
    platform = getattr(discovery, "platform", "win32")
    system = Path(environment.get("ProgramData") or "C:/ProgramData") / "opencode" if platform == "win32" else Path("/Library/Application Support/opencode" if platform == "darwin" else "/etc/opencode")
    if discovery.allowed(system) and system.exists():
        raise AppError("client_config_invalid", details={"reason": "managed_opencode_config_unsupported"})
    if platform == "darwin" and Path("/Library/Managed Preferences").exists():
        raise AppError("client_config_invalid", details={"reason": "managed_opencode_config_unsupported"})
    # Resolve a CCWA-selected nonstandard config through the same explicit-file
    # channel the child uses. Standard global files keep their native priority.
    explicit = environment.get("OPENCODE_CONFIG")
    if not explicit and path.resolve() not in {(folder / name).resolve() for folder in (default_dir, global_dir) for name in ("opencode.json", "opencode.jsonc")}:
        explicit = str(path)
        environment["OPENCODE_CONFIG"] = explicit
    files = [global_dir / name for name in ("opencode.json", "opencode.jsonc")]
    if explicit:
        selected = Path(explicit)
        files.append(selected if selected.is_absolute() else cwd / selected)
    parents = []
    disable_project = environment.get("OPENCODE_CONFIG_PROJECT_DISABLE", environment.get("OPENCODE_DISABLE_PROJECT_CONFIG", "")).lower() in ("1", "true")
    if not disable_project and cwd.resolve() != global_dir.resolve():
        for parent in (cwd, *cwd.parents):
            if discovery.allowed(parent):
                parents.append(parent)
    parents.reverse()
    files.extend(parent / name for parent in parents for name in ("opencode.json", "opencode.jsonc")
        if parent.resolve() not in (global_dir.resolve(), system.resolve()))
    files.extend(parent / ".opencode" / name for parent in parents for name in ("opencode.json", "opencode.jsonc")
        if (parent / ".opencode").resolve() not in (global_dir.resolve(), system.resolve()))
    sources, value = [], {}
    for source in files:
        if not discovery.allowed(source):
            raise AppError("client_config_invalid", details={"reason": "config_outside_isolated_home"})
        loaded = environment_refs(read_config(source, jsonc=True), environment)
        if META in loaded:
            raise AppError("client_config_invalid")
        if loaded:
            sources.append(loaded)
            value = merge(value, loaded)
    inline = environment_refs(config_document(environment.get("OPENCODE_CONFIG_CONTENT", "{}").encode(), jsonc=True), environment)
    if META in inline:
        raise AppError("client_config_invalid")
    sources.append(inline)
    value = merge(value, inline)
    value[META] = {"sources": sources, "inline": inline}
    return value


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
    providers = effective_providers(value) if META in value else value.get("provider", {})
    if providers == []:  # OpenCode's legacy empty-map serialization.
        providers = {}
    providers = mapping(providers)
    candidates = set(providers) | connected
    for name in ("model", "small_model"):
        model = value.get(name)
        if isinstance(model, str) and "/" in model:
            candidates.add(model.split("/", 1)[0])
        elif isinstance(model, dict) and isinstance(model.get("providerID"), str):
            candidates.add(model["providerID"])
    for name, record in catalog.items():
        if isinstance(record, dict) and any(environment.get(key) for key in record.get("env", []) if isinstance(key, str)):
            candidates.add(name)
    for name in ("enabled_providers", "disabled_providers"):
        if name in value and (not isinstance(value[name], list) or any(not isinstance(item, str) for item in value[name])):
            raise AppError("client_config_invalid")
    enabled = set(value["enabled_providers"]) if "enabled_providers" in value else candidates
    disabled = set(value.get("disabled_providers", []))
    selected = candidates & enabled - disabled
    if META in value:
        defaults = {}
        for name in sorted(selected):
            record = mapping(catalog.get(name, {}))
            defaults[name] = {}
            if record.get("npm"):
                defaults[name]["package"] = record["npm"]
            if record.get("api"):
                defaults[name]["settings"] = {"baseURL": record["api"]}
        value[META].update(defaults=defaults, selected=sorted(selected))
        return value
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

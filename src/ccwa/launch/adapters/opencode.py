# feature_ids: CON-01, NFR-05
"""OpenCode routing overlay; V2 precedence checked against upstream v2.1.4.

Only routing is folded here. Original files remain client-owned and the original
inline document is retained, so native/legacy migration of tools and credentials
continues to be performed by OpenCode itself.
"""
from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import Target, Overlay, mapping, text, arguments, encoded, check_route_keys, merge

META = "__ccwa_opencode_inputs"
PROTOCOLS = {"@ai-sdk/openai-compatible": "chat", "@ai-sdk/openai": "responses", "@ai-sdk/anthropic": "messages",
    "@opencode/ai/providers/openai-compatible": "chat", "@opencode/ai/providers/openai": "responses", "@opencode/ai/providers/anthropic": "messages"}


def _package(value):
    return value.removeprefix("aisdk:") if isinstance(value, str) else value


def _legacy(provider):
    """Extract routing fields using ConfigMigrateV1 precedence, not its payload."""
    provider = mapping(provider)
    result = {"models": {}}
    if "npm" in provider:
        result["package"] = provider["npm"]
    if "options" in provider:
        result["settings"] = mapping(provider["options"])
    if provider.get("api"):
        result.setdefault("settings", {})["baseURL"] = provider["api"]
    for name, raw in mapping(provider.get("models", {})).items():
        model = mapping(raw)
        item = {"settings": mapping(model.get("options", {})), "variants": {}}
        override = mapping(model.get("provider", {}))
        if "npm" in override:
            item["package"] = override["npm"]
        if override.get("api"):
            item["settings"]["baseURL"] = override["api"]
        for variant_id, options in mapping(model.get("variants", {})).items():
            item["variants"][variant_id] = {"settings": mapping(options)}
        result["models"][name] = item
    return result


def _native(provider):
    provider = mapping(provider)
    if "canonical" in provider:
        # Aliases can inherit endpoints/packages from another provider/catalog.
        raise AppError("client_config_invalid", details={"reason": "provider_alias_requires_effective_config"})
    result = {key: provider[key] for key in ("package", "settings") if key in provider}
    result["models"] = {}
    for name, raw in mapping(provider.get("models", {})).items():
        model = mapping(raw)
        item = {key: model[key] for key in ("package", "settings") if key in model}
        item["variants"] = {}
        variants = model.get("variants", [])
        if not isinstance(variants, list):
            raise AppError("client_config_invalid")
        for raw_variant in variants:
            variant = mapping(raw_variant)
            variant_id = text(variant.get("id"))
            item["variants"][variant_id] = {"settings": mapping(variant.get("settings", {}))}
        result["models"][name] = item
    return result


def effective_providers(config):
    value = mapping(config)
    meta = value.get(META, {})
    sources = meta.get("sources", [value])
    result = mapping(meta.get("defaults", {}))
    for source in sources:
        legacy = source.get("provider", {})
        legacy = {} if legacy == [] else mapping(legacy)
        native = mapping(source.get("providers", {}))
        # Native replaces the entire same-name legacy entry within one document;
        # separately loaded documents overlay each other in source order.
        current = {key: _legacy(item) for key, item in legacy.items() if key not in native}
        current.update({key: _native(item) for key, item in native.items()})
        result = merge(result, current)
    if "selected" in meta:
        result = {key: item for key, item in result.items() if key in meta["selected"]}
    return result


def _route(package, settings, fallback=None):
    package = _package(package)
    if package not in PROTOCOLS:
        raise AppError("client_config_invalid", details={"reason": "provider_requires_effective_protocol"})
    return text(mapping(settings).get("baseURL", fallback)), PROTOCOLS[package]


def routing(config):
    targets, bindings = [], {}
    for provider_id, provider in effective_providers(config).items():
        upstream, protocol = _route(provider.get("package"), provider.get("settings", {}))
        target = Target(text(provider_id), upstream, protocol, provider_id)
        targets.append(target)
        bindings[(provider_id,)] = target
        for model_id, model in mapping(provider.get("models", {})).items():
            package = model.get("package", provider.get("package"))
            model_url, model_protocol = _route(package, model.get("settings", {}), upstream)
            model_target = target
            if (model_url, model_protocol) != (upstream, protocol):
                model_target = Target("model:" + encoded([provider_id, model_id]), model_url, model_protocol, provider_id)
                targets.append(model_target)
            bindings[(provider_id, model_id)] = model_target
            for variant_id, variant in mapping(model.get("variants", {})).items():
                variant_url, variant_protocol = _route(package, variant.get("settings", {}), model_url)
                variant_target = model_target
                if (variant_url, variant_protocol) != (model_url, model_protocol):
                    variant_target = Target("variant:" + encoded([provider_id, model_id, variant_id]), variant_url, variant_protocol, provider_id)
                    targets.append(variant_target)
                bindings[(provider_id, model_id, variant_id)] = variant_target
    if not targets:
        raise AppError("client_config_invalid", details={"reason": "no_resolved_provider_routes"})
    if len({target.key for target in targets}) != len(targets):
        raise AppError("client_config_invalid", details={"reason": "ambiguous_provider_route_keys"})
    return tuple(targets), bindings


def inspect(config, environment):
    return routing(config)[0]


def _patch(item, target, routes, native, *, model=False):
    item.setdefault("settings" if native else "options", {})["baseURL"] = routes[target.key]
    if target.protocol == "responses":
        item["settings" if native else "options"]["transport"] = "http"
    if not native:
        if not model and "api" in item:
            item["api"] = routes[target.key]
        if model and "api" in item.get("provider", {}):
            item["provider"]["api"] = routes[target.key]


def build(config, environment, routes, argv, directory, profile_id=None):
    targets, bindings = routing(config)
    check_route_keys(targets, routes)
    extra = arguments(argv, switches=("--continue",), options=("--session",))
    original = mapping(config)
    value = mapping(original[META]["inline"]) if META in original else original
    if value.get("provider") == []:
        value["provider"] = {}
    for provider_id, effective in effective_providers(config).items():
        native = provider_id in value.get("providers", {}) or provider_id not in value.get("provider", {})
        provider = value.setdefault("providers" if native else "provider", {}).setdefault(provider_id, {})
        _patch(provider, bindings[(provider_id,)], routes, native)
        for model_id, model in mapping(effective.get("models", {})).items():
            patched = provider.setdefault("models", {}).setdefault(model_id, {})
            _patch(patched, bindings[(provider_id, model_id)], routes, native, model=True)
            for variant_id in model.get("variants", {}):
                if native:
                    variants = patched.setdefault("variants", [])
                    variant = next((v for v in variants if v["id"] == variant_id), None)
                    if variant is None:
                        variant = {"id": variant_id}
                        variants.append(variant)
                    _patch(variant, bindings[(provider_id, model_id, variant_id)], routes, True)
                else:
                    options = patched.setdefault("variants", {}).setdefault(variant_id, {})
                    target = bindings[(provider_id, model_id, variant_id)]
                    options["baseURL"] = routes[target.key]
                    if target.protocol == "responses":
                        options["transport"] = "http"
    return Overlay(("--standalone", *extra), {"OPENCODE_CONFIG_CONTENT": encoded(value)}, {}, ("provider_url_compatibility_is_version_scoped",))

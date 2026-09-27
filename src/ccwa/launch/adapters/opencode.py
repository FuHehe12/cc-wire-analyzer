# feature_ids: CON-01, NFR-05
"""opencode 2.0.15 legacy config shape; preserve provider/model identity."""
from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import Target, Overlay, mapping, text, arguments, encoded, check_route_keys

PROTOCOLS = {"@ai-sdk/openai-compatible": "chat", "@ai-sdk/openai": "responses", "@ai-sdk/anthropic": "messages"}


def inspect(config, environment):
    value = mapping(config)
    providers = mapping(value.get("provider", {}))
    targets = []
    for provider_id, provider in providers.items():
        provider = mapping(provider)
        npm = provider.get("npm")
        if npm not in PROTOCOLS:
            raise AppError("client_config_invalid", details={"reason": "provider_requires_effective_protocol"})
        options = mapping(provider.get("options", {}))
        # Discovery must resolve catalog defaults before producing this effective
        # configuration; never guess a provider's actual authenticated endpoint.
        targets.append(Target(text(provider_id), text(options.get("baseURL")), PROTOCOLS[npm], provider_id))
    if not targets:
        raise AppError("client_config_invalid", details={"reason": "no_resolved_provider_routes"})
    return tuple(targets)


def build(config, environment, routes, argv, directory, profile_id=None):
    targets = inspect(config, environment)
    check_route_keys(targets, routes)
    extra = arguments(argv, switches=("--continue",), options=("--session",))
    value = mapping(config)
    for target in targets:
        provider = value["provider"][target.key]
        provider.setdefault("options", {})["baseURL"] = routes[target.key]
        if target.protocol == "responses":
            # Core owns transport rather than passing it through to model body.
            provider["options"]["transport"] = "http"
            mapping(provider.get("models", {}))
            for model in provider.get("models", {}).values():
                model.setdefault("options", {})["transport"] = "http"
    return Overlay(("--standalone", *extra), {"OPENCODE_CONFIG_CONTENT": encoded(value)}, {}, ("provider_url_compatibility_is_version_scoped",))

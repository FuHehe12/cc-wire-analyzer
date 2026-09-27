# feature_ids: CON-01, NFR-05
"""Claude 2.1.280: --settings outranks conflicting user BASE_URL settings."""
from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import Target, Overlay, mapping, text, arguments, encoded, check_route_keys


def inspect(config, environment):
    settings = mapping(config)
    env = mapping(settings.get("env", {}))
    effective = dict(environment) | env
    if any(str(effective.get(key, "")).lower() in ("1", "true") for key in
           ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")):
        raise AppError("client_config_invalid", details={"reason": "unsupported_provider_transport"})
    return (Target("claude", text(effective.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"), "messages", "anthropic"),)


def build(config, environment, routes, argv, directory, profile_id=None):
    check_route_keys(inspect(config, environment), routes)
    extra = arguments(argv, switches=("--continue",), options=("--resume",))
    # Deliberately no API_KEY/AUTH_TOKEN/apiKeyHelper mutation: subscription
    # and credential selection stay exactly as the installed client resolves them.
    settings = encoded({"env": {"ANTHROPIC_BASE_URL": routes["claude"]}})
    return Overlay(("--settings", settings, *extra), {}, {})

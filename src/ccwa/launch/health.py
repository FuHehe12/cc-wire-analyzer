# feature_ids: TOOL-06, NFR-05, NFR-06
"""Evidence-bounded client configuration findings; no I/O or authentication probe."""
from ccwa.core.errors import AppError
from ccwa.launch.adapters.claude import inspect
from ccwa.proxy.guards import inspect_target
from ccwa.proxy.routes import parse_line


def claude_health(config, environment, listeners, *, revision, checked_at, local_port_open=None, oauth=None, now_ms=None):
    findings = []
    def finding(code, severity, evidence=None, action=None):
        findings.append({"code": code, "severity": severity, "message_key": code,
            "evidence_safe": evidence or {}, "remediation_action": action, "requires_restart": True})
    line = None
    history = {"kind":"open_history", "params":{"client":"claude"}}
    try:
        target = inspect(config, environment)[0]
        line = parse_line({"upstream_url": target.upstream_url})
        warnings = inspect_target(line, listeners)
        if warnings:
            finding("loopback_upstream", "warning", {"host": line.host, "port": line.port})
            if local_port_open is False:
                finding("dead_local_port", "error", {"host":line.host,"port":line.port}, history)
    except AppError as error:
        finding(error.code, "error", action=history if error.code == "self_target" else {"kind":"inspect_config", "params":{}})
    env = config.get("env", {})
    if isinstance(env, dict):
        for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL"):
            if environment.get(key) and env.get(key) and environment[key] != env[key]:
                finding("file_overrides_environment", "warning", {"field": key})
        if env.get("ANTHROPIC_API_KEY") and env.get("ANTHROPIC_AUTH_TOKEN"):
            finding("multiple_authentication_fields", "warning")
    effective = environment | (env if isinstance(env, dict) else {})
    subscription = line and line.host.lower() == "api.anthropic.com" and not any(
        effective.get(key) for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")) and not config.get("apiKeyHelper")
    expires = (oauth or {}).get("expires_at_ms")
    expired = bool(subscription and (oauth or {}).get("present") and type(expires) in (int,float) and now_ms is not None and expires <= now_ms)
    if expired:
        finding("login_expired", "error", {"expires_at_ms":expires}, {"kind":"client_login", "params":{"client":"claude"}})
    else:
        finding("authentication_not_verified", "info")
    return {"client": "claude", "observed_config_revision": revision, "checked_at": checked_at,
        "scope": "local_configuration", "findings": findings, "capability": "supported",
        "coverage": {"configuration": True, "live_client": False, "network_probe": False,
            "local_listener": local_port_open, "authentication": "expired" if expired else "unknown", "dns_aliases": "not_checked"}}

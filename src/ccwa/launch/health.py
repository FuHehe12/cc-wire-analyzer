# feature_ids: TOOL-06, NFR-05, NFR-06
"""Evidence-bounded client configuration findings; no I/O or authentication probe."""
from ccwa.core.errors import AppError
from ccwa.launch.adapters.claude import inspect
from ccwa.proxy.guards import inspect_target
from ccwa.proxy.routes import parse_line


def claude_health(config, environment, listeners, *, revision, checked_at):
    findings = []
    def finding(code, severity, evidence=None, action=None):
        findings.append({"code": code, "severity": severity, "message_key": code,
            "evidence_safe": evidence or {}, "remediation_action": action, "requires_restart": True})
    try:
        target = inspect(config, environment)[0]
        line = parse_line({"upstream_url": target.upstream_url})
        warnings = inspect_target(line, listeners)
        if warnings:
            finding("local_gateway_unprobed", "info", {"host": line.host, "port": line.port})
    except AppError as error:
        finding(error.code, "error")
    env = config.get("env", {})
    if isinstance(env, dict):
        for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL"):
            if environment.get(key) and env.get(key) and environment[key] != env[key]:
                finding("file_overrides_environment", "warning", {"field": key})
        if env.get("ANTHROPIC_API_KEY") and env.get("ANTHROPIC_AUTH_TOKEN"):
            finding("multiple_authentication_fields", "warning")
    finding("authentication_not_verified", "info")
    return {"client": "claude", "observed_config_revision": revision, "checked_at": checked_at,
        "scope": "configuration_file", "findings": findings, "capability": "supported",
        "coverage": {"configuration": True, "live_client": False, "network_probe": False,
            "authentication": "unknown", "dns_aliases": "not_checked"}}

# feature_ids: CON-01, TOOL-06, NFR-05, NFR-07
"""Read effective client inputs; no client repair, boot or config-dump command."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from ccwa.app.client_discovery import json_file
from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import merge
from ccwa.launch.config_patch import document
from ccwa.launch.plans import ClientInspection, VERIFIED


def read_config(path, *, optional=True, jsonc=False):
    try:
        if path.stat().st_size > 1048576:
            raise AppError("input_too_large")
        raw = path.read_bytes()
    except FileNotFoundError:
        if optional:
            return {}
        raise AppError("client_config_invalid") from None
    except OSError:
        raise AppError("client_config_invalid") from None
    if jsonc:
        try:
            text = raw.decode("utf-8-sig")
            tokens = r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/'
            text = re.sub(tokens, lambda match: match[0] if match[0].startswith('"') else " ", text)
            text = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',
                lambda match: match[0] if match[0].startswith('"') else "", text)
            raw = text.encode("utf-8")
        except UnicodeError:
            raise AppError("client_config_invalid") from None
    return document(raw)[1]


def environment_refs(value, environment):
    if isinstance(value, str):
        if "{file:" in value:
            raise AppError("client_config_invalid", details={"reason": "unresolved_file_reference"})
        return re.sub(r"\{env:([^}]+)\}", lambda match: environment.get(match[1], ""), value)
    if isinstance(value, dict):
        return {key: environment_refs(item, environment) for key, item in value.items()}
    if isinstance(value, list):
        return [environment_refs(item, environment) for item in value]
    return value


class ClientInputs:
    def __init__(self, config, discovery, directories):
        self.config, self.discovery, self.directories = config, discovery, directories

    def inspect(self, spec):
        installed = self.discovery.resolve(spec["client"], spec["executable_id"])
        if (installed.client, installed.version, installed.platform) not in VERIFIED and not spec.get("allow_unverified", False):
            raise AppError("client_version_unverified", details={"client": installed.client, "version": installed.version})
        cwd = self.directories.resolve(spec["cwd_token"])
        environment = dict(self.discovery.environment)
        dependencies = {}
        if installed.client == "claude":
            path = self.config.claude_settings
            if path is None:
                raise AppError("client_config_invalid")
            config = read_config(path)
            for suffix in ("settings.json", "settings.local.json"):
                config = merge(config, read_config(cwd / ".claude" / suffix))
        elif installed.client == "opencode":
            path = self.config.opencode_config
            if path is None:
                raise AppError("client_config_invalid")
            config = read_config(path, jsonc=True)
            for name in ("opencode.json", "opencode.jsonc"):
                config = merge(config, read_config(cwd / name, jsonc=True))
            if environment.get("OPENCODE_CONFIG_CONTENT"):
                config = merge(config, document(environment["OPENCODE_CONFIG_CONTENT"].encode())[1])
            config = environment_refs(config, environment)
            from ccwa.app.opencode_defaults import resolve_defaults
            config = resolve_defaults(config, self.discovery)
        else:
            config, environment, dependencies = self.dsh(installed, cwd, spec, environment)
        binary_states = [(str(Path(name).resolve()), Path(name).stat().st_size, Path(name).stat().st_mtime_ns)
            for name in installed.command]
        revision = hashlib.sha256(json.dumps([config, environment, binary_states], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        return ClientInspection(installed.client, installed.version, installed.platform, installed.executable_id,
            spec["cwd_token"], installed.command, cwd, config, environment, revision, dependencies)

    def dsh(self, installed, cwd, spec, environment):
        profile = spec.get("client_profile")
        if not isinstance(profile, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", profile) is None or profile.lower() == "desktop":
            raise AppError("client_config_invalid", details={"reason": "registered_cli_profile_required"})
        if installed.package is None:
            raise AppError("client_config_invalid")
        dependencies = {name: json_file(installed.package / "node_modules" / name / "package.json")["version"] for name in (
            "@deepseek-ai/dsh-llm-deepseek", "@deepseek-ai/dsh-llm-pi-ai", "@earendil-works/pi-ai")}
        if not spec.get("allow_unverified", False) and dependencies != {"@deepseek-ai/dsh-llm-deepseek": "0.1.5-rc.2", "@deepseek-ai/dsh-llm-pi-ai": "0.1.5-rc.2",
                "@earendil-works/pi-ai": "0.85.1"}:
            raise AppError("client_version_unverified", details={"client": "dsh", "reason": "adapter_dependency_versions_unverified"})
        home = self.config.dsh_config.parent
        if self.config.test_mode:
            # Synthetic effective input is confined to the test root; no profile boot.
            config = read_config(self.config.dsh_config, optional=False)
            if config.get("profile") != profile:
                raise AppError("client_config_invalid")
            return config, environment, dependencies
        helper = Path(__file__).with_name("dsh_inspect.mjs")
        helper_env = {key: value for key, value in environment.items() if key not in ("NODE_OPTIONS", "NODE_PATH")}
        helper_env["DSH_HOME"] = str(home)
        try:
            reply = subprocess.run([installed.command[0], str(helper), str(installed.package / "package.json"),
                profile, str(home)], cwd=cwd, env=helper_env, capture_output=True, timeout=8, shell=False,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            if reply.returncode or len(reply.stdout) > 4194304:
                raise ValueError
            data = json.loads(reply.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise AppError("client_config_invalid", details={"reason": "dsh_readonly_inspection_failed"}) from None
        # The helper resolves .env precedence in its own process; no mutation here.
        return data["config"], environment | data["environment"], dependencies

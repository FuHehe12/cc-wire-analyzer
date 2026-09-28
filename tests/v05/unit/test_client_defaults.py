"""Resolve installed catalogs without booting clients or editing their inputs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from ccwa.app.client_discovery import Installed
from ccwa.app.client_inputs import ClientInputs
from ccwa.core.errors import AppError
from ccwa.launch.adapters import dsh, opencode
from ccwa.launch.adapters.common import mapping


def test_opencode_catalog_defaults_and_auth_providers_are_readonly(tmp_path):
    cache, data = tmp_path / ".cache/opencode", tmp_path / ".local/share/opencode"
    cache.mkdir(parents=True); data.mkdir(parents=True)
    catalog = {"normal": {"npm": "@ai-sdk/openai-compatible", "api": "https://models.example/v1", "env": ["NORMAL_KEY"]},
        "disabled": {"npm": "@ai-sdk/anthropic", "api": "https://disabled.example/v1", "env": []}}
    (cache / "models.json").write_text(json.dumps(catalog))
    (data / "auth.json").write_text(json.dumps({"normal": {"type": "api", "key": "synthetic"}, "disabled": {"type": "api", "key": "synthetic"}}))
    binary = tmp_path / "fake.exe"; binary.write_bytes(b"never executed")
    path = tmp_path / "opencode.json"
    original = '{"provider":[],"model":"normal/my-model","disabled_providers":["disabled"]}'
    path.write_text(original)
    installed = Installed("opencode", "2.0.15", (str(binary),), None, "installed", "win32")
    discovery = SimpleNamespace(environment={}, user_home=tmp_path, resolve=lambda *args: installed,
        allowed=lambda path: path.resolve().is_relative_to(tmp_path))
    inputs = ClientInputs(SimpleNamespace(opencode_config=path), discovery, SimpleNamespace(resolve=lambda token: tmp_path))
    item = inputs.inspect({"client": "opencode", "executable_id": "installed", "cwd_token": "work"})
    target, = opencode.inspect(item.config, item.environment)
    assert (target.key, target.upstream_url, target.protocol) == ("normal", "https://models.example/v1", "chat")
    assert item.config["model"] == "normal/my-model"
    assert "synthetic" not in json.dumps(mapping(item.config))
    assert path.read_text() == original
    # Catalog changes participate in the already-required launch revision check.
    catalog["normal"]["api"] = "https://changed.example/v1"
    (cache / "models.json").write_text(json.dumps(catalog))
    assert inputs.inspect({"client": "opencode", "executable_id": "installed", "cwd_token": "work"}).config_revision != item.config_revision


def pi_config(models=None):
    profile = {"apiKeyEnv": "TEST_KEY"}
    if models is not None:
        profile["models"] = models
    return {"profile": "test", "entries": [
        {"id": "settings", "name": "@deepseek-ai/dsh-settings-file"},
        {"id": "pi", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {"providers": {"normal": profile}}}],
        "settings": {}, "pi_catalog": {"normal": {"baseURL": "https://api.example/v1", "models": [
            {"id": "model-1", "api": "openai-completions", "baseURL": "https://api.example/v1"}]}}}


def test_dsh_installed_builtin_route_inherits_wire_defaults_and_preserves_identity(tmp_path):
    value = pi_config()
    before = json.dumps(value, sort_keys=True)
    target, = dsh.inspect(value, {})
    assert (target.key, target.protocol, target.upstream_url) == ("pi:normal", "chat", "https://api.example/v1")
    overlay = dsh.build(value, {}, {target.key: "http://127.0.0.1/r/one"}, [], tmp_path)
    profile = json.loads(overlay.files["settings.json"])["llm-pi-ai"]["providers"]["normal"]
    assert profile == {"apiKeyEnv": "TEST_KEY", "api": "openai-completions", "baseURL": "http://127.0.0.1/r/one"}
    assert json.dumps(value, sort_keys=True) == before


def test_dsh_mixed_builtin_routes_require_an_explicit_unambiguous_route():
    value = pi_config()
    value["pi_catalog"]["normal"]["models"].append({"id": "model-2", "api": "anthropic-messages", "baseURL": "https://other.example"})
    with pytest.raises(AppError):
        dsh.inspect(value, {})
    value["entries"][1]["config"]["providers"]["normal"]["models"] = [{"id": "model-1"}]
    target, = dsh.inspect(value, {})
    assert target.protocol == "chat"


def test_dsh_declared_model_can_inherit_the_catalog_shared_protocol():
    value = pi_config([{"id": "new-model"}])
    target, = dsh.inspect(value, {})
    assert target.protocol == "chat" and target.upstream_url == "https://api.example/v1"


def test_opencode_explicit_overrides_and_isolated_catalog_boundary(tmp_path):
    from ccwa.app.opencode_defaults import resolve_defaults
    discovery = SimpleNamespace(environment={}, user_home=tmp_path, allowed=lambda path: True)
    original = {"provider": {"custom": {"npm": "@ai-sdk/openai", "options": {"baseURL": "https://custom.example", "headers": {"x-client": "keep"}},
        "models": {"model-1": {"limit": {"context": 1234}}}}}, "mcp": {"keep": {}}, "enabled_providers": ["custom"]}
    assert resolve_defaults(original, discovery) == original
    assert original["provider"]["custom"]["options"]["headers"] == {"x-client": "keep"}
    discovery.allowed = lambda path: False
    with pytest.raises(AppError):
        resolve_defaults(original, discovery)


def test_readonly_dsh_helper_resolves_import_only_pi_catalog(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the installed DSH inspection helper")
    package, home = tmp_path / "package", tmp_path / "home"
    package.mkdir(); home.mkdir()
    (package / "package.json").write_text('{"name":"synthetic-dsh"}')
    rows = [{"id": "settings", "name": "@deepseek-ai/dsh-settings-file"},
        {"id": "pi", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {"providers": {"normal": {"apiKeyEnv": "SYNTHETIC_KEY"}}}}]
    modules = package / "node_modules"
    boot = modules / "@deepseek-ai/dsh-app-boot"; boot.mkdir(parents=True)
    (boot / "package.json").write_text('{"type":"module","main":"index.js"}')
    (boot / "index.js").write_text('export function loadLayeredEnv(){}; export function loadProfileDirectory(){return {layers:[],patches:' + json.dumps(rows) + '}}; export function composeEntries(rows){return rows.flat()}; export function loadOptionalPatches(){return []}')
    yaml = modules / "js-yaml"; yaml.mkdir()
    (yaml / "index.js").write_text('exports.load=JSON.parse;exports.JSON_SCHEMA={}')
    pi = modules / "@earendil-works/pi-ai"; (pi / "dist/providers").mkdir(parents=True)
    (pi / "package.json").write_text('{"type":"module","exports":{"./providers/*":{"import":"./dist/providers/*.js"}}}')
    (pi / "dist/providers/all.js").write_text('export function builtinProviders(){return [{id:"normal",baseUrl:"https://api.example"}]}; export function getBuiltinModels(){return [{id:"model",api:"openai-completions",baseUrl:"https://api.example"}]}')
    helper = Path(__file__).resolve().parents[3] / "src/ccwa/app/dsh_inspect.mjs"
    result = subprocess.run([node, str(helper), str(package / "package.json"), "headless", str(home)],
        cwd=tmp_path, env={key: value for key, value in os.environ.items() if key.upper() in {"PATH", "SYSTEMROOT"}},
        capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    target, = dsh.inspect(data["config"], {})
    assert target.upstream_url == "https://api.example" and target.protocol == "chat"
    assert not list(home.iterdir()), "read-only inspection cannot initialize client state"

"""CON-01: OpenCode 2.1.4 config precedence and routing, no model calls."""
import json
from types import SimpleNamespace

import pytest

from ccwa.app.client_discovery import Installed
from ccwa.app.client_inputs import ClientInputs
from ccwa.core.errors import AppError
from ccwa.launch.adapters import opencode


def native(url="https://native.example/v1"):
    return {"package": "@opencode/ai/providers/openai", "settings": {"baseURL": url, "apiKey": "synthetic", "transport": "websocket"},
        "models": {"m": {"settings": {"temperature": 0.4}, "limit": {"context": 8192, "output": 256}}}}


def overlay(value, tmp_path):
    targets = opencode.inspect(value, {})
    routes = {item.key: f"http://127.0.0.1:5150/r/route-{index}" for index, item in enumerate(targets)}
    result = opencode.build(value, {}, routes, [], tmp_path)
    return targets, routes, json.loads(result.environment["OPENCODE_CONFIG_CONTENT"])


def test_native_provider_preserves_semantics_and_forces_http(tmp_path):
    value = {"providers": {"p": native()}, "model": {"providerID": "p", "model": "m"}, "tools": {"shell": False}}
    before = json.dumps(value, sort_keys=True)
    targets, routes, patched = overlay(value, tmp_path)
    assert [(t.key, t.protocol, t.upstream_url) for t in targets] == [("p", "responses", "https://native.example/v1")]
    assert patched["providers"]["p"]["settings"] == {"baseURL": routes["p"], "apiKey": "synthetic", "transport": "http"}
    assert patched["providers"]["p"]["models"]["m"]["settings"] == {"temperature": 0.4, "baseURL": routes["p"], "transport": "http"}
    assert patched["model"] == value["model"] and patched["tools"] == value["tools"]
    assert json.dumps(value, sort_keys=True) == before


def test_same_document_native_wins_entire_provider_over_legacy(tmp_path):
    value = {"provider": {"p": {"npm": "@ai-sdk/anthropic", "options": {"baseURL": "https://ignored.example", "apiKey": "ignored"}, "models": {"ignored": {}}}},
        "providers": {"p": native()}}
    targets, routes, patched = overlay(value, tmp_path)
    assert len(targets) == 1 and targets[0].protocol == "responses"
    assert patched["providers"]["p"]["settings"]["baseURL"] == routes["p"]
    assert "ignored" not in patched["providers"]["p"]["models"]
    assert patched["provider"] == value["provider"]


def test_legacy_api_and_model_api_have_actual_priority_and_all_routes_are_rewritten(tmp_path):
    value = {"provider": {"p": {"npm": "@ai-sdk/openai", "api": "https://provider.example/v1", "options": {"baseURL": "https://ignored.example"},
        "models": {"m": {"provider": {"api": "https://model.example/v1", "npm": "@ai-sdk/anthropic"}, "options": {"baseURL": "https://ignored-model.example"}}}}}}
    targets, routes, patched = overlay(value, tmp_path)
    assert {(t.upstream_url, t.protocol) for t in targets} == {("https://provider.example/v1", "responses"), ("https://model.example/v1", "messages")}
    provider = patched["provider"]["p"]
    assert provider["api"] == routes["p"] == provider["options"]["baseURL"]
    model_target = next(t for t in targets if t.key != "p")
    assert provider["models"]["m"]["provider"]["api"] == routes[model_target.key]
    assert provider["models"]["m"]["options"]["baseURL"] == routes[model_target.key]


def test_variant_endpoint_gets_its_own_route_without_changing_body(tmp_path):
    provider = native()
    provider["models"]["m"]["variants"] = [{"id": "v", "settings": {"baseURL": "https://variant.example/v1", "transport": "websocket"}, "body": {"reasoning": {"effort": "high"}}}]
    targets, routes, patched = overlay({"providers": {"p": provider}}, tmp_path)
    variant_target = next(t for t in targets if t.upstream_url == "https://variant.example/v1")
    variant = patched["providers"]["p"]["models"]["m"]["variants"][0]
    assert variant["settings"] == {"baseURL": routes[variant_target.key], "transport": "http"}
    assert variant["body"] == {"reasoning": {"effort": "high"}}


def inputs(tmp_path, environment=None):
    home, work = tmp_path / "home", tmp_path / "project/child"
    work.mkdir(parents=True); home.mkdir()
    global_path = home / ".config/opencode/opencode.json"
    global_path.parent.mkdir(parents=True)
    binary = tmp_path / "fake.exe"; binary.write_bytes(b"never executed")
    installed = Installed("opencode", "2.1.4", (str(binary),), None, "installed", "win32")
    env = {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "ProgramData": str(tmp_path / "system")}
    env.update(environment or {})
    discovery = SimpleNamespace(environment=env, user_home=home, platform="win32", test_root=tmp_path,
        resolve=lambda *args: installed, allowed=lambda path: path.resolve().is_relative_to(tmp_path))
    reader = ClientInputs(SimpleNamespace(opencode_config=global_path), discovery, SimpleNamespace(resolve=lambda token: work))
    spec = {"client": "opencode", "executable_id": "installed", "cwd_token": "work", "allow_unverified": True}
    return reader, spec, global_path, work


def test_parent_dot_directory_and_inline_layers_preserve_client_owned_nonrouting_values(tmp_path):
    inline = {"provider": {"p": {"options": {"baseURL": "https://inline.example/v1", "apiKey": "inline-synthetic"}}}, "permissions": [{"action": "shell", "resource": "*", "effect": "deny"}]}
    reader, spec, global_path, work = inputs(tmp_path, {"OPENCODE_CONFIG_CONTENT": json.dumps(inline)})
    global_path.write_text(json.dumps({"providers": {"p": native()}}))
    parent = work.parent / "opencode.jsonc"
    parent.write_text('{"providers":{"p":{"settings":{"baseURL":"https://parent.example/v1"}}},}')
    dot = work.parent / ".opencode"; dot.mkdir()
    dot_config = dot / "opencode.json"
    dot_config.write_text(json.dumps({"providers": {"p": {"settings": {"baseURL": "https://dot.example/v1"}}}}))
    originals = {p: p.read_bytes() for p in (global_path, parent, dot_config)}
    item = reader.inspect(spec)
    targets, routes, patched = overlay(item.config, tmp_path)
    assert [(t.protocol, t.upstream_url) for t in targets] == [("responses", "https://inline.example/v1")]
    assert patched["permissions"] == inline["permissions"]
    assert patched["provider"]["p"]["options"]["apiKey"] == "inline-synthetic"
    assert "providers" not in patched or "p" not in patched["providers"], "a native entry here would discard inline legacy authentication"
    assert all(p.read_bytes() == raw for p, raw in originals.items())
    dot_config.write_text(json.dumps({"providers": {"p": {"package": "@opencode/ai/providers/anthropic"}}}))
    changed = reader.inspect(spec)
    assert changed.config_revision != item.config_revision
    assert opencode.inspect(changed.config, {})[0].protocol == "messages"


def test_managed_config_fails_explicitly_before_launch(tmp_path):
    reader, spec, global_path, _ = inputs(tmp_path)
    global_path.write_text(json.dumps({"providers": {"p": native()}}))
    managed = tmp_path / "system/opencode"; managed.mkdir(parents=True)
    (managed / "opencode.json").write_text(json.dumps({"providers": {"p": native("https://managed.example/v1")}}))
    with pytest.raises(AppError) as caught:
        reader.inspect(spec)
    assert caught.value.details["reason"] == "managed_opencode_config_unsupported"


def test_config_directory_and_disable_project_match_actual_cli_options(tmp_path):
    custom = tmp_path / "custom"
    custom.mkdir()
    reader, spec, global_path, work = inputs(tmp_path, {"OPENCODE_CONFIG_DIR": str(custom), "OPENCODE_CONFIG_PROJECT_DISABLE": "true"})
    global_path.write_text(json.dumps({"providers": {"p": native("https://ignored-global.example/v1")}}))
    (custom / "opencode.jsonc").write_text(json.dumps({"providers": {"p": native("https://custom.example/v1")}}))
    (work / "opencode.json").write_text(json.dumps({"providers": {"p": native("https://ignored-project.example/v1")}}))
    item = reader.inspect(spec)
    assert opencode.inspect(item.config, {})[0].upstream_url == "https://custom.example/v1"

"""A0-04/08 validation must precede creating any runtime/control files."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

import pytest

pytestmark = pytest.mark.contract


@pytest.mark.parametrize("variable", [
    "CCWA_V05_HOME", "CCWA_V05_DISCOVERY_HOME", "CCWA_V05_CLAUDE_SETTINGS",
    "CCWA_V05_OPENCODE_CONFIG", "CCWA_V05_DSH_CONFIG",
])
def test_same_prefix_sibling_is_not_inside_test_root(isolated_env, serve_factory, variable):
    sibling = isolated_env.root.with_name(isolated_env.root.name + "-outside")
    assert not sibling.exists()
    process = serve_factory(wait=False, env_override={variable: str(sibling / "fixture.json")})
    assert process.process.wait(timeout=8) != 0
    process.finish()
    assert not process.stdout_lines and not sibling.exists()
    assert not (isolated_env.home / "control.json").exists()
    assert not (isolated_env.home / "runtime.json").exists()
    assert not list(isolated_env.discovery.iterdir())
    assert json.loads("\n".join(process.stderr_lines))["error"]["code"] == "bad_parameter"


def test_system_temp_itself_is_not_an_isolated_test_root(serve_factory):
    process = serve_factory(wait=False, extra_args=["--test-root", tempfile.gettempdir()])
    assert process.process.wait(timeout=8) != 0
    process.finish()
    assert not process.stdout_lines
    assert "temporary_child_required" in "\n".join(process.stderr_lines)


def test_new_home_cannot_be_an_old_data_directory(isolated_env, serve_factory):
    process = serve_factory(wait=False, env_override={"CCWA_V05_HOME": isolated_env.env["CCWA_V04_HOME"]})
    assert process.process.wait(timeout=8) != 0
    process.finish()
    assert "legacy_directory" in "\n".join(process.stderr_lines)
    isolated_env.assert_untouched()


def test_traversal_is_resolved_before_containment(isolated_env, serve_factory):
    escape = isolated_env.root / ".." / (isolated_env.root.name + "-outside") / "config.json"
    process = serve_factory(wait=False, env_override={"CCWA_V05_CLAUDE_SETTINGS": str(escape)})
    assert process.process.wait(timeout=8) != 0
    process.finish()
    assert not escape.exists()
    assert "path_outside_isolation" in "\n".join(process.stderr_lines)


def test_directory_link_cannot_escape_isolation(isolated_env, serve_factory):
    with tempfile.TemporaryDirectory(prefix="ccwa-v05-link-target-") as target:
        outside = Path(target)
        sentinel = outside / "settings.json"
        sentinel.write_text('{"fixture":"outside root"}', encoding="utf-8")
        original = sentinel.read_bytes()
        link = isolated_env.root / "linked-directory"
        if os.name == "nt":
            # Junction creation needs no symlink privilege. Paths are generated
            # by TemporaryDirectory; cleanup below removes this link only.
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                    capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            assert result.returncode == 0, result.stderr
            assert link.is_junction()
        else:
            link.symlink_to(outside, target_is_directory=True)
        try:
            process = serve_factory(wait=False, env_override={"CCWA_V05_CLAUDE_SETTINGS": str(link / "settings.json")})
            assert process.process.wait(timeout=8) != 0
            process.finish()
            assert not process.stdout_lines
            assert "path_outside_isolation" in "\n".join(process.stderr_lines)
            assert sentinel.read_bytes() == original
        finally:
            if os.name == "nt":
                assert link.is_junction()
                link.rmdir()
            else:
                link.unlink()


@pytest.mark.parametrize("variable", [
    "CCWA_V05_CLAUDE_SETTINGS", "CCWA_V05_OPENCODE_CONFIG", "CCWA_V05_DSH_CONFIG",
])
@pytest.mark.parametrize("directory", ["home", "discovery"])
def test_client_config_cannot_alias_runtime_metadata(isolated_env, serve_factory, variable, directory):
    base = isolated_env.home if directory == "home" else isolated_env.discovery
    target = base / "port.json"
    original = b'{"fixture":"client configuration must survive","last_port":5150}\n'
    target.write_bytes(original)
    isolated_env.sentinels[target] = original
    before = {path.relative_to(base) for path in base.rglob("*")}
    process = serve_factory(wait=False, env_override={variable: str(target)})
    assert process.process.wait(timeout=8) == 2
    process.finish()
    assert not process.stdout_lines
    error = json.loads("\n".join(process.stderr_lines))["error"]
    assert error["code"] == "bad_parameter"
    assert error["details"]["reason"] == "client_inside_runtime_directory"
    assert target.read_bytes() == original
    assert {path.relative_to(base) for path in base.rglob("*")} == before

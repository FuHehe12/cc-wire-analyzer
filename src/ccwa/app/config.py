# feature_ids: APP-03, NFR-05, NFR-07
"""Resolve one immutable configuration before any runtime resource is opened."""
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Mapping

from ccwa.core.errors import AppError


@dataclass(frozen=True)
class Config:
    home: Path
    discovery_home: Path
    claude_settings: Path | None
    opencode_config: Path | None
    dsh_config: Path | None
    legacy_homes: tuple[Path, ...]
    preferred_port: int | None = None
    test_mode: bool = False
    test_root: Path | None = None
    mode: str = "serve"


def load_config(environ: Mapping[str, str], *, user_home: Path,
                temp_home: Path, test_mode: bool = False,
                test_root: str | None = None, port: int | None = None) -> Config:
    """No mkdir/config reads. Resolve catches traversal and existing junctions."""
    def path(value: str) -> Path:
        candidate = Path(value)
        if value == "~" or value.startswith(("~/", "~\\")):
            candidate = user_home / value[2:]
        if not candidate.is_absolute():
            raise AppError("bad_parameter", details={"field": "path", "reason": "absolute_required"})
        return candidate.resolve()

    home = path(environ.get("CCWA_V05_HOME", str(user_home / ".cc-wire-analyzer-v05")))
    discovery = path(environ.get("CCWA_V05_DISCOVERY_HOME", str(user_home / ".cc-wire-analyzer-instances")))
    legacy = tuple(dict.fromkeys(path(p) for p in (
        str(user_home / ".cc-wire-analyzer"),
        environ.get("CCWA_V04_HOME", str(user_home / ".cc-wire-analyzer")),
        environ.get("CCWA_HOME", str(user_home / ".cc-wire-analyzer")),
    )))
    for name, candidate in (("CCWA_V05_HOME", home), ("CCWA_V05_DISCOVERY_HOME", discovery)):
        if any(candidate == old or candidate.is_relative_to(old) for old in legacy):
            raise AppError("bad_parameter", details={"field": name, "reason": "legacy_directory"})
    defaults = (
        str(path(environ.get("CLAUDE_CONFIG_DIR", str(user_home / ".claude"))) / "settings.json"),
        environ.get("OPENCODE_CONFIG", str(path(environ.get("XDG_CONFIG_HOME", str(user_home / ".config"))) / "opencode" / "opencode.json")),
        str(path(environ.get("DSH_HOME", str(user_home / ".dsh"))) / "settings.yaml"))
    client_paths = tuple(path(environ[key]) if environ.get(key) else None if test_mode else path(default)
        for key, default in zip(("CCWA_V05_CLAUDE_SETTINGS", "CCWA_V05_OPENCODE_CONFIG", "CCWA_V05_DSH_CONFIG"), defaults))
    if port is not None and (isinstance(port, bool) or not 1024 <= port <= 65535):
        raise AppError("bad_parameter", details={"field": "port", "reason": "range_1024_65535"})
    root = path(test_root) if test_root else None
    if test_mode:
        system_temp = temp_home.resolve()
        if root is None or root == system_temp or not root.is_relative_to(system_temp):
            raise AppError("bad_parameter", details={"field": "test_root", "reason": "temporary_child_required"})
        for checked in (home, discovery, *client_paths):
            if checked is None or checked == root or not checked.is_relative_to(root):
                raise AppError("bad_parameter", details={"field": "test_root", "reason": "path_outside_isolation"})
    elif root is not None:
        raise AppError("bad_parameter", details={"field": "test_root", "reason": "requires_test_mode"})
    if home == discovery or home in client_paths or discovery in client_paths:
        raise AppError("bad_parameter", details={"field": "path", "reason": "conflicting_paths"})
    if any(client is not None and (client.is_relative_to(home) or client.is_relative_to(discovery))
           for client in client_paths):
        raise AppError("bad_parameter", details={"field": "path", "reason": "client_inside_runtime_directory"})
    return Config(home, discovery, *client_paths, legacy, port, test_mode, root)

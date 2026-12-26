"""Isolation fixtures (NFR-05/07): synthetic files, never user copies."""
from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path


def reserve_port(start: int | None = None, stop: int | None = None) -> socket.socket:
    """Own the selected socket until the caller explicitly hands it off."""
    if start is None:
        start = int(os.environ.get("CCWA_TEST_PORT_START", "5150"))
    if stop is None:
        stop = int(os.environ.get("CCWA_TEST_PORT_STOP", "65000"))
    for port in range(start, stop):
        sock = socket.socket()
        try:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                # Reserve the same TIME_WAIT ports as the service. With reuse
                # enabled, bind alone does not exclude another POSIX listener.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            if os.name != "nt":
                sock.listen()
            return sock
        except OSError:
            sock.close()
    raise RuntimeError(f"No isolated test port available in {start}..{stop - 1}")


def free_port() -> int:
    with reserve_port() as sock:
        return sock.getsockname()[1]


@dataclass
class IsolatedEnvironment:
    root: Path
    env: dict[str, str]
    sentinels: dict[Path, bytes] = field(repr=False)

    @property
    def home(self) -> Path:
        return Path(self.env["CCWA_V05_HOME"])

    @property
    def discovery(self) -> Path:
        return Path(self.env["CCWA_V05_DISCOVERY_HOME"])

    @classmethod
    def create(cls, root: Path) -> "IsolatedEnvironment":
        root = root.resolve()
        # No inherited CCWA aliases, Python paths, or HTTP proxies may escape the fixture.
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("CCWA_") and key.upper() not in {
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "PYTHONPATH", "PYTHONHOME",
            }
        }
        paths = {
            "CCWA_V05_HOME": root / "v05",
            "CCWA_V05_DISCOVERY_HOME": root / "discovery",
            "CCWA_V05_CLAUDE_SETTINGS": root / "clients/claude/settings.json",
            "CCWA_V05_OPENCODE_CONFIG": root / "clients/opencode/opencode.json",
            "CCWA_V05_DSH_CONFIG": root / "clients/dsh/config.json",
            "CCWA_V04_HOME": root / "v04",
            "CCWA_HOME": root / "v04",
            "CCWA_CLAUDE_SETTINGS": root / "clients/legacy/settings.json",
            "HOME": root / "user",
            "USERPROFILE": root / "user",
            "APPDATA": root / "user/AppData/Roaming",
            "LOCALAPPDATA": root / "user/AppData/Local",
            "XDG_CONFIG_HOME": root / "user/.config",
            "XDG_DATA_HOME": root / "user/.local/share",
            "OPENCODE_CONFIG": root / "clients/opencode/opencode.json",
            "DSH_HOME": root / "clients/dsh",
        }
        sentinels = {}
        for key, path in paths.items():
            env[key] = str(path)
            if path.suffix == ".json":
                path.parent.mkdir(parents=True, exist_ok=True)
                data = json.dumps({"fixture": key, "env": {}}, sort_keys=True).encode()
                path.write_bytes(data)
                sentinels[path] = data
            else:
                path.mkdir(parents=True, exist_ok=True)
        marker = root / "v04/fixture-untouched.txt"
        marker.write_bytes(b"synthetic old data - do not modify")
        sentinels[marker] = marker.read_bytes()
        env.update(CCWA_V05_TEST_ROOT=str(root), PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                   PYTHONDONTWRITEBYTECODE="1", NO_PROXY="127.0.0.1,localhost,::1")
        return cls(root, env, sentinels)

    def assert_untouched(self) -> None:
        for path, original in self.sentinels.items():
            assert path.read_bytes() == original, f"Fixture input was modified: {path}"

# feature_ids: CON-01, TOOL-06, NFR-05, NFR-07
"""Explicit, read-only installed-client discovery with opaque executable IDs."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from ccwa.core.errors import AppError
from ccwa.launch.plans import VERIFIED

PACKAGES = {"claude": ("@anthropic-ai/claude-code", "bin/claude.exe"),
    "opencode": ("@opencode/cli", "bin/opencode.exe"), "dsh": ("@deepseek-ai/dsh", "lib/bin.js")}


def json_file(path):
    try:
        if path.stat().st_size > 1048576:
            raise AppError("input_too_large")
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeError, OSError):
        raise AppError("client_config_invalid") from None


@dataclass(frozen=True)
class Installed:
    client: str
    version: str
    command: tuple
    package: Path | None
    executable_id: str
    platform: str

    def public(self):
        return {"client": self.client, "version": self.version, "executable_id": self.executable_id,
            "platform": self.platform, "verified": (self.client, self.version, self.platform) in VERIFIED}


class ClientDiscovery:
    def __init__(self, environ, user_home, *, platform=sys.platform, test_root=None):
        self.environment, self.user_home = dict(environ), Path(user_home)
        self.platform, self.test_root = platform, test_root

    def allowed(self, path):
        return self.test_root is None or path.resolve().is_relative_to(self.test_root)

    def detect(self):
        roots = []
        appdata = self.environment.get("APPDATA")
        if appdata:
            roots.append(Path(appdata) / "npm" / "node_modules")
        for value in self.environment.get("PATH", "").split(os.pathsep):
            if value and Path(value).is_absolute():
                folder = Path(value)
                roots.extend((folder / "node_modules", folder.parent / "lib" / "node_modules"))
        roots = tuple(dict.fromkeys(path.resolve() for path in roots if self.allowed(path)))[:128]
        found = {}
        for client, (package_name, entry) in PACKAGES.items():
            for root in roots:
                package = root / package_name
                manifest = package / "package.json"
                binary = package / entry
                if not manifest.is_file() or not binary.is_file() or not self.allowed(binary):
                    continue
                value = json_file(manifest)
                if value.get("name") != package_name or not isinstance(value.get("version"), str):
                    continue
                command = (str(binary.resolve()),)
                if client == "dsh":
                    node = shutil.which("node", path=self.environment.get("PATH", ""))
                    if not node or not self.allowed(Path(node)):
                        continue
                    command = (str(Path(node).resolve()), *command)
                found[client] = self.item(client, value["version"], command, package)
                break
            if client not in found and client != "dsh":
                binary = shutil.which(client, path=self.environment.get("PATH", ""))
                if binary and Path(binary).suffix.lower() not in (".ps1", ".cmd", ".bat", ".sh") and self.allowed(Path(binary)):
                    # An installed native binary may have no npm manifest.
                    try:
                        reply = subprocess.run([binary, "--version"], capture_output=True, timeout=5,
                            env=self.environment, shell=False, creationflags=subprocess.CREATE_NO_WINDOW if self.platform == "win32" else 0)
                        match = re.search(rb"\b(\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?)\b", reply.stdout[:4096])
                        if reply.returncode == 0 and match:
                            found[client] = self.item(client, match[1].decode(), (str(Path(binary).resolve()),), None)
                    except (OSError, subprocess.TimeoutExpired):
                        continue
        return found

    def item(self, client, version, command, package):
        identity = json.dumps([client, version, command], separators=(",", ":"))
        return Installed(client, version, command, package, "exe_"+hashlib.sha256(identity.encode()).hexdigest(), self.platform)

    def resolve(self, client, executable_id):
        item = self.detect().get(client)
        if item is None or item.executable_id != executable_id:
            raise AppError("config_changed", details={"field": "executable_id"})
        return item

# feature_ids: APP-02, APP-03, CON-05, NFR-05, NFR-07
"""Attach to a verified service or launch the same installed entry in the background."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import time

from ccwa.app.discovery import verify
from ccwa.app.files import read_json
from ccwa.core.errors import AppError


def service_environment(config, environ):
    env = dict(environ)
    env["CCWA_V05_HOME"] = str(config.home)
    env["CCWA_V05_DISCOVERY_HOME"] = str(config.discovery_home)
    for key, path in (("CCWA_V05_CLAUDE_SETTINGS", config.claude_settings),
                      ("CCWA_V05_OPENCODE_CONFIG", config.opencode_config),
                      ("CCWA_V05_DSH_CONFIG", config.dsh_config)):
        if path is None:
            env.pop(key, None)
        else:
            env[key] = str(path)
    if getattr(sys, "frozen", False):
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def service_command(config):
    command = ([sys.executable] if getattr(sys, "frozen", False) else
        [sys.executable, str(Path(__file__).resolve().parents[2]/"main.py")])
    command += ["serve", "--started-by", "desktop"]
    if config.preferred_port is not None:
        command += ["--port", str(config.preferred_port)]
    if config.test_mode:
        command += ["--test-mode", "--test-root", str(config.test_root)]
    return command


def discover_current(config):
    try:
        return asyncio.run(verify(read_json(config.home/"runtime.json")))
    except (OSError, ValueError):
        return None


def attach_or_start(config, *, environ=None, spawn=subprocess.Popen, timeout=15):
    current = discover_current(config)
    if current:
        return current
    config.home.mkdir(parents=True, exist_ok=True)
    logs = config.home/"logs"
    logs.mkdir(exist_ok=True)
    options = {"stdin": subprocess.DEVNULL, "shell": False, "close_fds": True,
        "env": service_environment(config, os.environ if environ is None else environ)}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        options["startupinfo"] = startup
    else:
        options["start_new_session"] = True
    with (logs/"service.log").open("ab", buffering=0) as output:
        process = spawn(service_command(config), stdout=output, stderr=output, **options)
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        current = discover_current(config)
        if current:
            return current
        if process.poll() not in (None, 0):
            raise AppError("capability_unavailable", details={"reason": "service_start_failed"})
        time.sleep(.1)
    raise AppError("capability_unavailable", details={"reason": "service_start_timeout"})

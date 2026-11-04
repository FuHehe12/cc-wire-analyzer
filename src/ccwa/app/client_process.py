# feature_ids: CON-01, CON-05, NFR-02, NFR-05
"""Launch the selected native client in its own terminal and retain its handle."""
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from ccwa.launch.plans import ProcessHandle


def terminal_script(argv, cwd, env, directory):
    directory = Path(directory)
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Invalid private terminal directory")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory/"launch.command"
    lines = ["#!/bin/sh", 'if [ "$1" != "--ccwa-clean-environment" ]; then',
             '  exec /usr/bin/env -i /bin/sh "$0" --ccwa-clean-environment', "fi"]
    for key, value in env.items():
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) is None or "\0" in value:
            raise ValueError("Invalid terminal environment")
        lines.append("export "+key+"="+shlex.quote(value))
    lines.extend(["cd "+shlex.quote(str(cwd))+" || exit 1", "/bin/rm -f "+shlex.quote(str(path)),
                  "exec "+shlex.join(argv)])
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines)+"\n")
    return path


def spawn(argv, *, cwd, env, shell=False, terminal_dir=None, opencode_server_command=None):
    if shell:
        raise ValueError("Shell execution is not supported")
    if opencode_server_command is not None:
        if sys.platform != "win32":
            raise ValueError("OpenCode private-server compatibility is Windows only")
        from ccwa.app.opencode_server import start
        return start(opencode_server_command, argv, cwd=cwd, env=env, spawn_terminal=spawn)
    if sys.platform == "darwin":
        if terminal_dir is None:
            raise ValueError("A private terminal directory is required")
        script = terminal_script(argv, cwd, env, terminal_dir)
        try:
            child = subprocess.Popen(["/usr/bin/open", "-a", "Terminal", str(script)], cwd=cwd, shell=False, close_fds=True)
        except BaseException:
            script.unlink(missing_ok=True)
            raise
        return ProcessHandle(child.pid, datetime.now(timezone.utc).isoformat(), child, reliable_identity=False)
    child = subprocess.Popen(argv, cwd=cwd, env=env, shell=False, close_fds=True,
        creationflags=subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0)
    started = datetime.now(timezone.utc).isoformat()
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)]*4)]
        kernel.GetProcessTimes.restype = wintypes.BOOL
        creation, end, system, user = (wintypes.FILETIME() for _ in range(4))
        if kernel.GetProcessTimes(int(child._handle), creation, end, system, user):
            ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            started = datetime.fromtimestamp(ticks / 10000000 - 11644473600, timezone.utc).isoformat()
    # A Popen handle, unlike a PID lookup, cannot silently refer to a reused PID.
    return ProcessHandle(child.pid, started, child, reliable_identity=True)


def poll(handle):
    code = handle.opaque.poll()
    return {"pid": handle.pid, "process_started_at": handle.process_started_at,
        "exited": code is not None, "exit_code": code, "reliable": handle.reliable_identity}

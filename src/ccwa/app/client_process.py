# feature_ids: CON-01, CON-05, NFR-02, NFR-05
"""Launch the selected native client in its own terminal and retain its handle."""
from datetime import datetime, timezone
import subprocess
import sys

from ccwa.launch.plans import ProcessHandle


def spawn(argv, *, cwd, env, shell=False):
    if shell:
        raise ValueError("Shell execution is not supported")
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
        "exited": code is not None, "exit_code": code, "reliable": True}

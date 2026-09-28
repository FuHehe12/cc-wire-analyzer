# feature_ids: APP-01, NFR-02, NFR-07
"""PID plus native creation identity; never signal a bare persisted PID."""
import ctypes
import os
import signal
import sys
import time

from ccwa.core.errors import AppError


def _windows():
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)]*4)]
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    return api


def _mac_info(pid):
    class BsdInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint32) for name in ("flags", "status", "xstatus", "pid", "ppid",
            "uid", "gid", "ruid", "rgid", "svuid", "svgid", "rfu")]+[
            ("comm", ctypes.c_char*16), ("name", ctypes.c_char*32)]+[
            (name, ctypes.c_uint32) for name in ("nfiles", "pgid", "jobc", "tdev", "tpgid", "nice")]+[
            ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64)]
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    value = BsdInfo()
    if lib.proc_pidinfo(pid, 3, 0, ctypes.byref(value), ctypes.sizeof(value)) != ctypes.sizeof(value):
        return None
    return value


class ProcessIdentity:
    """Keep a Windows handle open across validation and termination (no PID race)."""
    def __init__(self, pid, *, terminate=False):
        if type(pid) is not int or pid <= 0:
            raise ValueError("Invalid process identity")
        self.pid, self.handle, self.marker = pid, None, None
        if sys.platform == "win32":
            from ctypes import wintypes
            self.api = _windows()
            self.handle = self.api.OpenProcess(0x100000 | 0x1000 | (1 if terminate else 0), False, pid)
            if not self.handle:
                if ctypes.get_last_error() == 87:
                    return
                raise AppError("capability_unavailable", details={"reason": "process_identity_unavailable"})
            times = [wintypes.FILETIME() for _ in range(4)]
            if not self.api.GetProcessTimes(self.handle, *(ctypes.byref(value) for value in times)):
                self.close()
                raise AppError("capability_unavailable", details={"reason": "process_identity_unavailable"})
            self.marker = str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        elif sys.platform == "darwin":
            info = _mac_info(pid)
            self.marker = f"{info.start_sec}:{info.start_usec}" if info else None
        else:
            from pathlib import Path
            try:
                self.marker = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
            except FileNotFoundError:
                pass

    def record(self):
        return {"pid": self.pid, "created": self.marker}

    def exited(self):
        if self.marker is None:
            return True
        if sys.platform == "win32":
            return self.api.WaitForSingleObject(self.handle, 0) == 0
        if sys.platform == "darwin":
            info = _mac_info(self.pid)
            if info is None or info.status == 5:
                return True
        else:
            from pathlib import Path
            try:
                if Path(f"/proc/{self.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
            except FileNotFoundError:
                return True
        probe = ProcessIdentity(self.pid)
        try:
            return probe.marker != self.marker
        finally:
            probe.close()

    def stop(self):
        if self.exited():
            return
        if sys.platform == "win32":
            if not self.api.TerminateProcess(self.handle, 1):
                raise AppError("busy", details={"reason": "update_process_stop_failed"})
        else:
            os.kill(self.pid, signal.SIGTERM)

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


def stop_record(record, timeout=10):
    if not record or record.get("created") is None:
        return
    process = ProcessIdentity(record["pid"], terminate=True)
    try:
        if process.marker != record["created"]:
            return
        process.stop()
        deadline = time.monotonic()+timeout
        while not process.exited():
            if time.monotonic() >= deadline:
                raise AppError("busy", details={"reason": "update_process_stop_failed"})
            time.sleep(.05)
    finally:
        process.close()


def descendant(pid, parent):
    """Account for the Windows onefile bootloader's application child."""
    for _ in range(16):
        if pid == parent:
            return True
        if pid <= 1:
            return False
        if sys.platform == "win32":
            api = _windows()
            handle = api.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                native = ctypes.WinDLL("ntdll")
                native.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p]
                fields = (ctypes.c_void_p*6)()
                if native.NtQueryInformationProcess(handle, 0, ctypes.byref(fields), ctypes.sizeof(fields), None) != 0:
                    return False
                pid = fields[5] or 0
            finally:
                api.CloseHandle(handle)
        elif sys.platform == "darwin":
            info = _mac_info(pid)
            pid = info.ppid if info else 0
        else:
            from pathlib import Path
            try:
                pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
            except FileNotFoundError:
                return False
    return False

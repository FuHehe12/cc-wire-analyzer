# feature_ids: APP-03, APP-04, NFR-02
"""Recover redirected streams in a windowed executable without opening a console."""
import io
import os
import sys


def redirected_fd(number):
    try:
        return os.dup(number)
    except OSError:
        if sys.platform != "win32":
            return None
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.DuplicateHandle.restype = wintypes.BOOL
    handle = kernel.GetStdHandle(-10-number)
    if handle in (None, ctypes.c_void_p(-1).value):
        return None
    process, duplicate = kernel.GetCurrentProcess(), wintypes.HANDLE()
    if not kernel.DuplicateHandle(process, handle, process, ctypes.byref(duplicate), 0, False, 2):
        return None
    try:
        return msvcrt.open_osfhandle(duplicate.value, os.O_BINARY | (os.O_RDONLY if number == 0 else os.O_WRONLY))
    except OSError:
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(duplicate)
        return None


def configure():
    for number, name in enumerate(("stdin", "stdout", "stderr")):
        if getattr(sys, name) is not None:
            continue
        fd = redirected_fd(number)
        mode = "rb" if number == 0 else "wb"
        stream = None
        if fd is not None:
            try:
                stream = os.fdopen(fd, mode, buffering=0)
            except OSError:
                # 双击启动时标准句柄是无效的：dup 能成功，但用它读写会报 WinError 6
                try:
                    os.close(fd)
                except OSError:
                    pass
        if stream is None:
            stream = open(os.devnull, mode, buffering=0)
        setattr(sys, name, io.TextIOWrapper(stream, encoding="utf-8", errors="backslashreplace", write_through=True))

# feature_ids: NFR-02, NFR-05, TOOL-06
"""Replace existing user documents without replacing their access policy."""
import ctypes
import os
from pathlib import Path
import shutil
import sys


def replace_user_file(temporary: Path, target: Path) -> None:
    if not target.exists():
        # A previously absent file has no access policy to preserve.
        temporary.replace(target)
    elif sys.platform == "win32":
        from ctypes import wintypes
        function = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        function.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                             wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
        function.restype = wintypes.BOOL
        # ReplaceFile preserves the destination DACL, streams and attributes.
        # Never use IGNORE_ACL_ERRORS / IGNORE_MERGE_ERRORS: fail closed.
        if not function(str(target.resolve()), str(temporary.resolve()), None, 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        if sys.platform == "darwin":
            library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
            function = library.copyfile
            function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
            function.restype = ctypes.c_int
            # Darwin copyfile: ACL | STAT | XATTR, deliberately excluding DATA.
            if function(os.fsencode(target), os.fsencode(temporary), None, 1 | 2 | 4):
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error))
        else:
            # copystat includes extended attributes (including POSIX ACLs) on Linux.
            shutil.copystat(target, temporary)
        temporary.replace(target)

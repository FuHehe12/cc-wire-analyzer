# feature_ids: APP-03, NFR-02, NFR-05, NFR-07, TOOL-06
"""Windows DACL primitives and permission-preserving file replacement."""
import ctypes
import os
from pathlib import Path
import re
import shutil
import sys

_SID_RE = re.compile(r"S-1-(?:\d+-)+\d+")


def win32_current_user_sid() -> str:
    """Read the current process user SID via Win32 token API (no subprocess)."""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if not needed.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buf = (ctypes.c_ubyte * needed.value)()
        if not advapi32.GetTokenInformation(token, 1, buf, needed.value, ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        str_ptr = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_ptr)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sid = ctypes.wstring_at(str_ptr.value)
        finally:
            kernel32.LocalFree(str_ptr.value)
    finally:
        kernel32.CloseHandle(token)
    if not _SID_RE.fullmatch(sid):
        raise ValueError(f"Unexpected Windows SID: {sid!r}")
    return sid


def win32_set_private_dacl(path: Path, sid: str) -> None:
    """Replace the file DACL with a protected single-ACE grant for sid only.

    Unlike `icacls /inheritance:r /grant:r`, replacing the entire DACL via
    SetNamedSecurityInfoW strips pre-existing explicit ACEs as well (such as
    OW/SY/BA present under Windows Server 2025 elevated temp directories) and
    avoids spawning an external process per write.
    """
    from ctypes import wintypes

    if not _SID_RE.fullmatch(sid):
        raise ValueError(f"Invalid Windows SID: {sid!r}")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi32.GetSecurityDescriptorDacl.argtypes = [
        wintypes.LPVOID, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.BOOL),
    ]
    advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID,
    ]
    advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD

    sd = wintypes.LPVOID()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"D:P(A;;FA;;;{sid})", 1, ctypes.byref(sd), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present = wintypes.BOOL()
        dacl = wintypes.LPVOID()
        defaulted = wintypes.BOOL()
        if not advapi32.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        # DACL_SECURITY_INFORMATION (0x4) | PROTECTED_DACL_SECURITY_INFORMATION (0x80000000)
        rc = advapi32.SetNamedSecurityInfoW(str(path), 1, 0x00000004 | 0x80000000, None, None, dacl, None)
        if rc != 0:
            raise ctypes.WinError(rc)
    finally:
        kernel32.LocalFree(sd)


def _win32_snapshot_dacl(target: Path) -> tuple[bool, int, bytes | None]:
    """Capture target's DACL protection flag, ACL revision and explicit-or-all ACEs."""
    from ctypes import wintypes

    class _AclRevisionInfo(ctypes.Structure):
        _fields_ = [("AclRevision", wintypes.DWORD)]

    class _AclSizeInfo(ctypes.Structure):
        _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]

    class _AceHeader(ctypes.Structure):
        _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", ctypes.c_uint16)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.LPVOID),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.GetSecurityDescriptorControl.argtypes = [
        wintypes.LPVOID, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL
    advapi32.GetAclInformation.argtypes = [wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD]
    advapi32.GetAclInformation.restype = wintypes.BOOL
    advapi32.GetAce.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
    advapi32.GetAce.restype = wintypes.BOOL
    advapi32.InitializeAcl.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD]
    advapi32.InitializeAcl.restype = wintypes.BOOL
    advapi32.AddAce.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
    advapi32.AddAce.restype = wintypes.BOOL

    dacl = wintypes.LPVOID()
    sd = wintypes.LPVOID()
    rc = advapi32.GetNamedSecurityInfoW(str(target), 1, 0x00000004, None, None, ctypes.byref(dacl), None, ctypes.byref(sd))
    if rc != 0:
        raise ctypes.WinError(rc)
    try:
        control = wintypes.WORD()
        sd_rev = wintypes.DWORD()
        if not advapi32.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(sd_rev)):
            raise ctypes.WinError(ctypes.get_last_error())
        protected = bool(control.value & 0x1000)
        if not dacl.value:
            return protected, 2, None
        rev_info = _AclRevisionInfo()
        size_info = _AclSizeInfo()
        if not advapi32.GetAclInformation(dacl, ctypes.byref(rev_info), ctypes.sizeof(rev_info), 1):
            raise ctypes.WinError(ctypes.get_last_error())
        if not advapi32.GetAclInformation(dacl, ctypes.byref(size_info), ctypes.sizeof(size_info), 2):
            raise ctypes.WinError(ctypes.get_last_error())
        buf_size = max(8, size_info.AclBytesInUse)
        new_acl = (ctypes.c_ubyte * buf_size)()
        if not advapi32.InitializeAcl(new_acl, buf_size, rev_info.AclRevision):
            raise ctypes.WinError(ctypes.get_last_error())
        for index in range(size_info.AceCount):
            ace_ptr = wintypes.LPVOID()
            if not advapi32.GetAce(dacl, index, ctypes.byref(ace_ptr)):
                raise ctypes.WinError(ctypes.get_last_error())
            header = _AceHeader.from_address(ace_ptr.value)
            # For unprotected DACLs, omit INHERITED_ACE (0x10) so Windows
            # recomputes parent inheritance instead of duplicating inherited ACEs
            # as explicit entries (observed on Windows Server 2025 ReplaceFileW).
            if not protected and (header.AceFlags & 0x10):
                continue
            if not advapi32.AddAce(new_acl, rev_info.AclRevision, 0xFFFFFFFF, ace_ptr, header.AceSize):
                raise ctypes.WinError(ctypes.get_last_error())
        return protected, rev_info.AclRevision, bytes(new_acl)
    finally:
        kernel32.LocalFree(sd)


def _win32_restore_dacl(target: Path, protected: bool, acl_bytes: bytes | None) -> None:
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID,
    ]
    advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    flags = 0x00000004 | (0x80000000 if protected else 0x20000000)
    acl_buf = (ctypes.c_ubyte * len(acl_bytes)).from_buffer_copy(acl_bytes) if acl_bytes is not None else None
    rc = advapi32.SetNamedSecurityInfoW(str(target), 1, flags, None, None, acl_buf, None)
    if rc != 0:
        raise ctypes.WinError(rc)


def replace_user_file(temporary: Path, target: Path) -> None:
    if not target.exists():
        # A previously absent file has no access policy to preserve.
        temporary.replace(target)
    elif sys.platform == "win32":
        from ctypes import wintypes

        resolved_target = target.resolve()
        resolved_temp = temporary.resolve()
        protected, _, acl_bytes = _win32_snapshot_dacl(resolved_target)
        function = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        function.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                             wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
        function.restype = wintypes.BOOL
        # ReplaceFile preserves streams and attributes atomically.
        # Never use IGNORE_ACL_ERRORS / IGNORE_MERGE_ERRORS: fail closed.
        if not function(str(resolved_target), str(resolved_temp), None, 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        _win32_restore_dacl(resolved_target, protected, acl_bytes)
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

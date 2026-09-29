# feature_ids: TOOL-06, NFR-05, NFR-07
"""Read local expiry metadata and probe only literal loopback listener addresses."""
import errno
import ipaddress
import socket
import sys

from ccwa.app.client_discovery import json_file
from ccwa.core.errors import AppError
from ccwa.launch.adapters.claude import inspect
from ccwa.proxy.routes import parse_line


def oauth_summary(path):
    try:
        value = json_file(path)
    except AppError:
        return {"present":False, "expires_at_ms":None}
    if not isinstance(value, dict):
        return {"present":False, "expires_at_ms":None}
    value = value.get("claudeAiOauth") or value.get("claude.ai_oauth") or {}
    if not isinstance(value, dict):
        return {"present":False, "expires_at_ms":None}
    expires = value.get("expiresAt")
    return {"present":bool(value), "expires_at_ms":expires if type(expires) in (int,float) else None}


def local_listener(config, environment):
    try:
        line = parse_line({"upstream_url":inspect(config, environment)[0].upstream_url})
        if line.host.lower() == "localhost":
            addresses = ['127.0.0.1', '::1']
        else:
            address = ipaddress.ip_address(line.host)
            if not address.is_loopback and not address.is_unspecified:
                return None
            addresses = [str(address) if not address.is_unspecified else '127.0.0.1' if address.version == 4 else '::1']
    except (AppError, ValueError):
        return None
    if sys.platform == "win32":
        return windows_listener(addresses, line.port)
    states = []
    for address in addresses:
        try:
            with socket.create_connection((address, line.port), timeout=1.5):
                return True
        except OSError as error:
            states.append(False if error.errno in {errno.ECONNREFUSED,10061} else None)
    return False if all(state is False for state in states) else None


def windows_listener(addresses, port):
    # Windows may silently drop even local connection attempts. Read the OS
    # numeric listener table: netstat's state text depends on the OS language.
    wanted = [ipaddress.ip_address(address) for address in addresses]
    unknown = False
    for family in {address.version for address in wanted}:
        try:
            for bind, number, state in _windows_rows(family):
                if number == port and state == 2 and any(address.version == bind.version and
                        (bind.is_unspecified or bind == address) for address in wanted):
                    return True
        except (OSError, ValueError):
            unknown = True
    return None if unknown else False


def _windows_rows(family):
    """GetExtendedTcpTable / MIB_TCP[6]ROW_OWNER_PID; numeric LISTEN is 2."""
    import ctypes
    dword = ctypes.c_uint32
    class Row4(ctypes.Structure):
        _fields_ = [(name, dword) for name in ("state", "local", "port", "remote", "remote_port", "pid")]
    class Row6(ctypes.Structure):
        _fields_ = [("local", ctypes.c_ubyte*16), ("scope", dword), ("port", dword),
            ("remote", ctypes.c_ubyte*16), ("remote_scope", dword), ("remote_port", dword),
            ("state", dword), ("pid", dword)]
    api = ctypes.WinDLL("iphlpapi", use_last_error=True).GetExtendedTcpTable
    api.argtypes = [ctypes.c_void_p, ctypes.POINTER(dword), ctypes.c_int, dword, ctypes.c_int, dword]
    api.restype = dword
    row_type = Row4 if family == 4 else Row6
    af = socket.AF_INET if family == 4 else socket.AF_INET6
    size = dword(0)
    result = api(None, ctypes.byref(size), False, af, 3, 0)  # OWNER_PID_LISTENER
    for _ in range(3):
        if result != 122 or not 4 <= size.value <= 16*1024*1024:
            raise OSError("TCP listener table unavailable")
        table = ctypes.create_string_buffer(size.value)
        result = api(table, ctypes.byref(size), False, af, 3, 0)
        if result == 122:
            continue  # Table grew between size query and read.
        if result:
            raise OSError("TCP listener table unavailable")
        count = dword.from_buffer_copy(table).value
        stride = ctypes.sizeof(row_type)
        if 4+count*stride > len(table):
            raise OSError("Invalid TCP listener table")
        rows = []
        for index in range(count):
            row = row_type.from_buffer_copy(table, 4+index*stride)
            packed = row.local.to_bytes(4, "little") if family == 4 else bytes(row.local)
            rows.append((ipaddress.ip_address(packed), socket.ntohs(row.port & 0xffff), row.state))
        return rows
    raise OSError("TCP listener table changed repeatedly")

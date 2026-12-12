"""Read numeric TCP listener states independently of Windows UI language."""
import ipaddress
import ctypes
import socket
import struct
from types import SimpleNamespace

import pytest

from ccwa.app import client_health


@pytest.mark.parametrize("family,address", [(4, "127.0.0.1"), (6, "::1")])
@pytest.mark.parametrize("truncated", [False, True])
def test_listener_decodes_native_table_after_growth(monkeypatch, family, address, truncated):
    packed = ipaddress.ip_address(address).packed
    def row(port, state):
        if family == 4:
            return struct.pack("<I4sIIII", state, packed, socket.htons(port), 0, 0, 42)
        return struct.pack("<16sII16sIIII", packed, 0, socket.htons(port), bytes(16), 0, 0, state, 42)
    data = struct.pack("<I", 3 if truncated else 2)+row(1234, 5)+row(55123, 2)
    calls = []
    def get_table(buffer, size, sort, af, kind, reserved):
        assert af == (socket.AF_INET if family == 4 else socket.AF_INET6)
        assert (sort, kind, reserved) == (False, 3, 0)
        calls.append(buffer)
        size._obj.value = len(data) if buffer is not None else 4
        if buffer is None or len(buffer) < len(data):
            return 122
        ctypes.memmove(buffer, data, len(data))
        return 0
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: SimpleNamespace(GetExtendedTcpTable=get_table), raising=False)
    assert client_health.windows_listener([address], 55123) is (None if truncated else True)
    assert len(calls) == 3
    if not truncated:
        assert client_health._windows_rows(family) == [(ipaddress.ip_address(address), 1234, 5),
                                                        (ipaddress.ip_address(address), 55123, 2)]


@pytest.mark.parametrize("rows,addresses,port,expected", [
    ([("0.0.0.0", 55123, 2)], ["127.0.0.1"], 55123, True),
    ([("::", 55123, 2)], ["::1"], 55123, True),
    ([("::1", 55123, 5)], ["::1"], 55123, False),
    ([("127.0.0.2", 55123, 2)], ["127.0.0.1"], 55123, False),
    ([("127.0.0.1", 55124, 2)], ["127.0.0.1"], 55123, False),
])
def test_listener_address_port_and_numeric_state(monkeypatch, rows, addresses, port, expected):
    monkeypatch.setattr(client_health, "_windows_rows", lambda family: [(ipaddress.ip_address(a), p, s) for a,p,s in rows], raising=False)
    assert client_health.windows_listener(addresses, port) is expected

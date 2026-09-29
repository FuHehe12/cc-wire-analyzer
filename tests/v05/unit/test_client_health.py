"""Read numeric TCP listener states independently of Windows UI language."""
import ipaddress
import subprocess
from types import SimpleNamespace

import pytest

from ccwa.app import client_health


@pytest.mark.parametrize("label", ["ABHÖREN", "ÉCOUTE", "LISTENING"])
def test_localized_listener_table_uses_numeric_os_state(monkeypatch, label):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0,
        stdout=f"TCP 127.0.0.1:55123 0.0.0.0:0 {label} 123\n".encode("ascii", errors="replace")))
    monkeypatch.setattr(client_health, "_windows_rows", lambda family: [(ipaddress.ip_address("127.0.0.1"), 55123, 2)], raising=False)
    assert client_health.windows_listener(["127.0.0.1"], 55123) is True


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

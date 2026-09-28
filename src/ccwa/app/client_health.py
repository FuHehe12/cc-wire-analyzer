# feature_ids: TOOL-06, NFR-05, NFR-07
"""Read local expiry metadata and probe only literal loopback listener addresses."""
import errno
import ipaddress
import socket
import os
import sys
import subprocess
from pathlib import Path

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
    # listener table rather than treating a connect timeout as a dead gateway.
    binary = Path(os.environ.get("SystemRoot", "C:/Windows"))/"System32/netstat.exe"
    try:
        reply = subprocess.run([str(binary), "-ano"], capture_output=True, timeout=3,
            shell=False, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if reply.returncode:
        return None
    rows = [line.split() for line in reply.stdout.decode("oem", errors="replace").splitlines()]
    tcp = [row for row in rows if len(row) >= 5 and row[0] == "TCP"]
    if not tcp:
        return None
    for row in tcp:
        if row[3] != "LISTENING":
            continue
        host, _, number = row[1].rpartition(":")
        if number != str(port):
            continue
        try:
            bind = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            return None
        if any(ipaddress.ip_address(address).version == bind.version and
               (bind.is_unspecified or str(bind) == address) for address in addresses):
            return True
    return False

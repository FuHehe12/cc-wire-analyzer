# feature_ids: NFR-06, REC-05
"""Reject our own listeners, including host aliases resolving to loopback."""
import asyncio
import ipaddress
import socket

from ccwa.core.errors import AppError


def inspect_target(line, listeners):
    """The file-only health check shares hard checks without DNS/network I/O."""
    known_ports = {port for _, port in listeners}
    if any(line.host.lower() == host.lower() and line.port == port for host, port in listeners):
        raise AppError("self_target")
    try:
        address = ipaddress.ip_address(line.host)
        loopback = address.is_loopback or address.is_unspecified
    except ValueError:
        loopback = line.host.lower() == "localhost"
    if loopback and line.port in known_ports:
        raise AppError("self_target")
    return ("loopback_upstream",) if loopback else ()


async def check_target(line, listeners: list[tuple[str, int]]) -> tuple[str, ...]:
    inspect_target(line, listeners)
    known_ports = {port for _, port in listeners}
    try:
        addresses = {str(ipaddress.ip_address(line.host))}
    except ValueError:
        try:
            records = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
                line.host, line.port, type=socket.SOCK_STREAM), 10)
        except (OSError, TimeoutError):
            raise AppError("upstream_unavailable") from None
        addresses = {record[4][0] for record in records}
    loopback = any(ipaddress.ip_address(address).is_loopback or ipaddress.ip_address(address).is_unspecified
                   for address in addresses)
    if line.port in known_ports and loopback:
        raise AppError("self_target")
    return ("loopback_upstream",) if loopback else ()

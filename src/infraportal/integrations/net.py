"""Netzregeln für Verbindungen, die das Portal selbst zu Servern aufbaut.

Bis 3.70.x in ``systems/inventory.py``; von dort nutzten sie auch die Überwachung, die
Portprüfung und die Zertifikate.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterable


def allowed(address: str, extra_networks: Iterable[str]) -> bool:
    """Private Adressen und freigegebene Netze, nie Loopback, Link-Local oder Multicast.

    Dieselbe Regel wie bei der Überwachung der Zertifikate (certificates/monitoring.py).
    """
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    if any(ip in ipaddress.ip_network(n, strict=False) for n in extra_networks):
        return True
    if ip.is_loopback or ip.is_reserved:
        return False
    return ip.is_private


def resolve_host(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def port_open(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False

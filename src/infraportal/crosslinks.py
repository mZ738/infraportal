"""Zuordnung zwischen Überwachungszielen (Zertifikatsinventar) und Servern (Firewall-Management).

Es gibt keinen Verweis in der Datenbank. Ein Ziel gehört zu einem Server, wenn seine zuletzt
aufgelöste Adresse eine Adresse des Servers ist oder sein Hostname dem Servernamen gleicht, auch
nur mit dem Teil vor dem ersten Punkt.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass

BY_ADDRESS = "Adresse"
BY_NAME = "Name"
BY_BOTH = "Adresse und Name"


@dataclass(frozen=True)
class ServerRef:
    """Was das Zertifikatsinventar von einem Server wissen muss."""

    id: int
    name: str
    ip_addresses: tuple[str, ...]


def _ip(value: str) -> str | None:
    try:
        return str(ipaddress.ip_address(value.strip().strip("[]")))
    except ValueError:
        return None


def _short(name: str) -> str:
    return name.strip().rstrip(".").split(".", 1)[0].casefold()


def match_reason(
    host: str, address: str, server_name: str, server_ips: Iterable[str]
) -> str | None:
    """Worüber Ziel und Server zusammengehören; None, wenn gar nicht."""
    ips = {ip for ip in (_ip(value) for value in server_ips) if ip}
    target_ips = {ip for ip in (_ip(address), _ip(host)) if ip}
    by_address = bool(ips & target_ips)
    # Ein Ziel, das selbst eine IP-Adresse ist, hat keinen Namen zum Vergleichen.
    by_name = _ip(host) is None and bool(_short(host)) and _short(host) == _short(server_name)
    if by_address and by_name:
        return BY_BOTH
    if by_address:
        return BY_ADDRESS
    if by_name:
        return BY_NAME
    return None


def servers_for_target(
    host: str, address: str, servers: Iterable[ServerRef]
) -> list[tuple[ServerRef, str]]:
    found = []
    for server in servers:
        reason = match_reason(host, address, server.name, server.ip_addresses)
        if reason:
            found.append((server, reason))
    return found

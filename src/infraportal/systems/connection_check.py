"""Server / Systeme: Abgleich einer Verbindung mit den dokumentierten Firewall-Regeln.

Geprüft wird, ob zu einer Dienst-Abhängigkeit oder einer von Hand gepflegten Verbindung zwischen
zwei Servern eine Regel steht. Das ist ein Hinweis auf eine Lücke in der Dokumentation, keine
Prüfung der Firewall selbst.

- Ein Paar von Adressen im selben Netz braucht keine Regel.
- Eine Regel passt, wenn sie in derselben Richtung läuft und beide Adressen trifft, genau oder
  über ein Netz, das sie enthält. Sind Protokoll und Ports angegeben, müssen die passenden Regeln
  sie zusammen abdecken.
- Fehlt einem Server die Adresse oder das Netz und passt keine Regel, ist nichts zu entscheiden.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence

from ..ports import merge_ranges, parse_ports

CHECK_OK = "ok"
CHECK_MISSING = "missing"
CHECK_UNKNOWN = "unknown"

Address = tuple[str, str]
"""(IP-Adresse, Netz); das Netz ist leer, wenn es nicht bekannt ist."""
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _network(value: str) -> _Network | None:
    try:
        return ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None


def _covers(needed: str, offered: Iterable[str]) -> bool:
    """Ob die Ports der Regeln zusammen alle verlangten enthalten."""
    ranges = merge_ranges(item for ports in offered for item in parse_ports(ports))
    return all(
        any(first <= low and high <= last for first, last in ranges)
        for low, high in parse_ports(needed)
    )


class RuleBook:
    """Die Regeln, nachschlagbar nach Quelle und Ziel."""

    def __init__(self, rules: Iterable[tuple[bool, str, str, str, str]]) -> None:
        """Je Regel: (Server ist Quelle, seine Adresse, Gegenstelle, Protokoll, Ports)."""
        self._pairs: dict[tuple[str, str], list[tuple[str, str]]] = {}
        values: set[str] = set()
        for outbound, address, peer, protocol, ports in rules:
            pair = (address, peer) if outbound else (peer, address)
            self._pairs.setdefault(pair, []).append((protocol, ports))
            values.update(pair)
        self._networks = [
            (value, network)
            for value in values
            if "/" in value and (network := _network(value)) is not None
        ]
        self._containing: dict[str, tuple[str, ...]] = {}

    def _values(self, address: str) -> tuple[str, ...]:
        """Die Adresse selbst und alle Netze aus den Regeln, die sie enthalten."""
        found = self._containing.get(address)
        if found is None:
            own = _network(address)
            found = (
                address,
                *(
                    value
                    for value, network in self._networks
                    if own is not None and own.network_address in network
                ),
            )
            self._containing[address] = found
        return found

    def _allowed(self, source: str, target: str, protocol: str, ports: str) -> bool:
        rules = [
            rule
            for a in self._values(source)
            for b in self._values(target)
            for rule in self._pairs.get((a, b), ())
            if not protocol or rule[0] == protocol
        ]
        if not rules:
            return False
        if not ports:
            return True
        return _covers(ports, [offered for _, offered in rules])

    def check(
        self, source: Sequence[Address], target: Sequence[Address], protocol: str, ports: str
    ) -> str:
        """``CHECK_OK``, ``CHECK_MISSING``, ``CHECK_UNKNOWN`` oder "" (im selben Netz)."""
        same = unknown = compared = False
        for ip, network in source:
            for peer_ip, peer_network in target:
                if (":" in ip) != (":" in peer_ip):
                    continue
                compared = True
                if self._allowed(ip, peer_ip, protocol, ports):
                    return CHECK_OK
                if _same_network(ip, network, peer_ip, peer_network):
                    same = True
                elif not network or not peer_network:
                    unknown = True
        if same:
            return ""
        return CHECK_UNKNOWN if unknown or not compared else CHECK_MISSING


def _same_network(ip: str, network: str, peer_ip: str, peer_network: str) -> bool:
    for address, value in ((ip, peer_network), (peer_ip, network)):
        own, other = _network(address), _network(value) if value else None
        if own is not None and other is not None and own.network_address in other:
            return True
    return False

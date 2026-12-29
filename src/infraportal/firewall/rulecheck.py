"""Regel-Check: überflüssige und riskante Firewall-Regeln erkennen (docs/firewall.md).

Reine Auswertung des Verzeichnisses, ohne Netz und ohne Datenbank. Zwei Arten von Befunden:

- **abgedeckt:** Eine andere Regel desselben Servers erlaubt dasselbe und mehr (gleiche Adresse,
  Richtung und Protokoll; Gegenstück und Ports liegen in denen der anderen Regel).
- **riskant:** sehr große Netze, sehr viele Ports, unverschlüsselte Fernzugänge, Verwaltungsports
  für ein ganzes Netz.

Ein Gegenstück als Freitext hat keine bekannte Größe: Was von ihr abhängt, wird nicht geprüft.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .models import RuleMatch, RuleRecord
from .validation import Protocol, ServerRole

COVERED = "covered"
WIDE_NET = "wide_net"
MANY_PORTS = "many_ports"
PLAINTEXT = "plaintext"
ADMIN_NET = "admin_net"
TITLES = {
    WIDE_NET: "sehr großes Netz",
    ADMIN_NET: "Verwaltungsport für ein Netz",
    PLAINTEXT: "unverschlüsselter Fernzugang",
    MANY_PORTS: "sehr viele Ports",
    COVERED: "schon abgedeckt",
}
"""Befunde mit Namen, in der Reihenfolge der Anzeige."""

WIDE_PREFIX = {4: 16, 6: 48}
"""Ab dieser Präfixlänge abwärts gilt ein Netz als sehr groß."""
ADMIN_PREFIX = {4: 24, 6: 64}
"""Größer als dieses Netz soll die Quelle eines Verwaltungsports nicht sein."""
MANY_PORTS_LIMIT = 1000

PLAINTEXT_PORTS: Mapping[Protocol, Mapping[int, str]] = {
    Protocol.TCP: {21: "FTP", 23: "Telnet", 512: "rexec", 513: "rlogin", 514: "rsh"},
    Protocol.UDP: {69: "TFTP"},
}
ADMIN_PORTS: Mapping[Protocol, Mapping[int, str]] = {
    Protocol.TCP: {
        22: "SSH",
        139: "SMB",
        445: "SMB",
        3389: "RDP",
        5900: "VNC",
        5985: "WinRM",
        5986: "WinRM",
    },
    Protocol.UDP: {3389: "RDP"},
}

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str
    other: RuleRecord | None = None
    """Bei „abgedeckt“ die Regel, die schon alles erlaubt."""

    @property
    def title(self) -> str:
        return TITLES[self.code]


@dataclass(frozen=True)
class CheckedRule:
    """Eine Regel mit mindestens einem Befund."""

    match: RuleMatch
    findings: tuple[Finding, ...]

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(finding.code for finding in self.findings)

    @property
    def signature(self) -> str:
        """Wofür eine Annahme gilt: Verbindung und Befunde. Ändert sich etwas daran, zählt sie
        nicht mehr. Zweck, Mandant und Ticket gehören nicht dazu."""
        rule = self.match.rule
        return "|".join(
            (
                rule.source(self.match.server.own_label),
                rule.destination(self.match.server.own_label),
                rule.protocol.value,
                rule.ports,
                ",".join(sorted(self.codes)),
            )
        )


def _network(value: str) -> Network | None:
    try:
        return ipaddress.ip_network(value)
    except ValueError:
        return None


def _names(rule: RuleRecord, known: Mapping[Protocol, Mapping[int, str]]) -> list[str]:
    """Bekannte Dienste, die die Ports der Regel treffen: „RDP (3389)“."""
    return [
        f"{name} ({port})"
        for port, name in known[rule.protocol].items()
        if any(low <= port <= high for low, high in rule.port_ranges)
    ]


def _covers(wide: RuleRecord, narrow: RuleRecord) -> bool:
    """``wide`` erlaubt alles, was ``narrow`` erlaubt (Adresse, Richtung, Protokoll gleich)."""
    if wide.peer != narrow.peer:
        outer, inner = _network(wide.peer), _network(narrow.peer)
        if outer is None or inner is None or outer.version != inner.version:
            return False
        # Der Umweg über Zahlen spart die Unterscheidung der beiden Netztypen.
        if not (
            int(outer.network_address) <= int(inner.network_address)
            and int(inner.broadcast_address) <= int(outer.broadcast_address)
        ):
            return False
    return all(
        any(low <= first and last <= high for low, high in wide.port_ranges)
        for first, last in narrow.port_ranges
    )


def _risks(match: RuleMatch) -> list[Finding]:
    rule = match.rule
    found = []
    peer = _network(rule.peer)
    own = _network(rule.server_ip or match.server.ip_address)
    nets = [net for net in (own, peer) if net is not None]
    wide = [net for net in nets if net.prefixlen <= WIDE_PREFIX[net.version]]
    if wide:
        found.append(Finding(WIDE_NET, ", ".join(str(net) for net in wide)))
    source = own if rule.server_role is ServerRole.SOURCE else peer
    if source is not None and source.prefixlen < ADMIN_PREFIX[source.version]:
        names = _names(rule, ADMIN_PORTS)
        if names:
            found.append(Finding(ADMIN_NET, f"{', '.join(names)} aus {source}"))
    names = _names(rule, PLAINTEXT_PORTS)
    if names:
        found.append(Finding(PLAINTEXT, ", ".join(names)))
    count = sum(high - low + 1 for low, high in rule.port_ranges)
    if count > MANY_PORTS_LIMIT:
        found.append(Finding(MANY_PORTS, f"{count} Ports"))
    return found


def check(matches: Iterable[RuleMatch]) -> list[CheckedRule]:
    """Alle Regeln mit Befund, in der Reihenfolge der Eingabe."""
    items = list(matches)
    groups: dict[tuple[object, ...], list[RuleRecord]] = {}
    for item in items:
        rule = item.rule
        key = (rule.server_id, rule.address_id, rule.server_role, rule.protocol)
        groups.setdefault(key, []).append(rule)
    checked = []
    for item in items:
        rule = item.rule
        found = _risks(item)
        group = groups[(rule.server_id, rule.address_id, rule.server_role, rule.protocol)]
        for other in group:
            # Gleichwertige Regeln (dieselbe Menge, anders geschrieben): nur die jüngere melden.
            if (
                other.id != rule.id
                and _covers(other, rule)
                and (not _covers(rule, other) or other.id < rule.id)
            ):
                detail = f"durch die Regel {other.peer}, {other.protocol.title} {other.ports}"
                found.append(Finding(COVERED, detail, other))
                break
        if found:
            checked.append(CheckedRule(item, tuple(found)))
    return checked

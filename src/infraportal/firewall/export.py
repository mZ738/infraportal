"""CSV-Export der Firewall-Regeln (Excel-kompatibel: UTF-8 mit BOM, Semikolon)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence

from .. import csvexport
from .models import RuleMatch, ServerLink

CSV_COLUMNS: tuple[str, ...] = (
    "Server / System",
    "Server-IP",
    "Server-Netz",
    "Server-VLAN",
    "Sachgebiet",
    "Produkte",
    "Anwendung",
    "Server ist",
    "Quelle",
    "Ziel",
    "Protokoll",
    "Port",
    "Mandant",
    "Ticket-Nr.",
    "Formular-Link",
    "Zweck",
    "Gegenstück-Server",
)


def rule_rows(
    matches: Iterable[RuleMatch], peer_servers: Mapping[str, Sequence[ServerLink]]
) -> Iterator[tuple[str, ...]]:
    """Je Regel eine Zeile in der Reihenfolge von :data:`CSV_COLUMNS`."""
    for match in matches:
        server, rule = match.server, match.rule
        peer_names = ", ".join(
            link.name for link in peer_servers.get(rule.peer, ()) if link.id != server.id
        )
        # Seit 1.27.0 die Adresse der Regel (ein Server kann mehrere haben).
        own_vlan = rule.server_vlan if rule.server_ip else server.vlan
        yield (
            server.name,
            rule.server_ip or server.ip_address,
            rule.server_network if rule.server_ip else server.network,
            "" if own_vlan is None else str(own_vlan),
            server.team,
            server.products,
            server.applications,
            rule.server_role.title,
            rule.source(server.own_label),
            rule.destination(server.own_label),
            rule.protocol.title,
            rule.ports,
            rule.tenants,
            rule.ticket_numbers,
            rule.form_url,
            rule.description,
            peer_names,
        )


def rules_csv(
    matches: Iterable[RuleMatch], peer_servers: Mapping[str, Sequence[ServerLink]]
) -> str:
    """Format und Formelschutz kommen aus ``csvexport`` (seit 1.43.0 die eine Stelle dafür)."""
    return csvexport.render(CSV_COLUMNS, rule_rows(matches, peer_servers))

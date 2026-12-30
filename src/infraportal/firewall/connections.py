"""Was die Verbindungen der Server (``systems/connections.py``) aus dem Firewall-Management lesen.

Server und Client-Netze mit ihren Stammdaten und die Regeln, jede mit dem Server oder Client-Netz
ihrer Gegenstelle. Die Zuordnung ist die der Kommunikationsmatrix (``matrix.Index``): gleiche
Adresse bzw. gleiches Netz, sonst bleibt die Gegenstelle, was in der Regel steht. Nur lesend; die
Tabellen gibt es auch, wenn die Anwendung ausgeschaltet ist.
"""

from __future__ import annotations

from ..db import Database
from ..systems.connections import StockRule, StockServer
from .matrix import Index
from .queries import server_facts
from .repository import Repository
from .validation import ServerRole


def read(
    database: Database, repository: Repository, with_rules: bool
) -> tuple[tuple[StockServer, ...], tuple[StockRule, ...]]:
    """Alle Server und Client-Netze nach Namen, dazu auf Wunsch alle Regeln."""
    servers = repository.list_servers()
    systems = {row["server_id"]: row["system_id"] for row in server_facts(database)}
    stock = tuple(
        StockServer(
            server.id,
            systems.get(server.id),
            server.name,
            client_net=server.is_client_net,
            team=server.team,
            environment=server.environment,
            products=server.product_list,
            tenants=server.net_tenant_list,
            addresses=tuple((a.ip_address, a.network) for a in server.addresses if a.ip_address),
        )
        for server in servers
    )
    return stock, _rules(database, Index(servers)) if with_rules else ()


def _rules(database: Database, index: Index) -> tuple[StockRule, ...]:
    """Die Regeln ohne Tickets und Mandanten (die Verbindungen zeigen sie nicht)."""
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT r.id, r.server_id, r.server_role, COALESCE(a.ip_address, '') AS address,"
            " r.peer, r.protocol, r.ports, r.description FROM firewall_rules r"
            " LEFT JOIN server_addresses a ON a.id = r.address_id"
            " ORDER BY r.server_id, r.protocol, r.port_first, r.id"
        ).fetchall()
    found = []
    for row in rows:
        known = index.by_value.get(row["peer"])
        found.append(
            StockRule(
                row["id"],
                row["server_id"],
                row["server_role"] == ServerRole.SOURCE,
                row["address"],
                row["peer"],
                known[0].id if known else None,
                row["protocol"],
                row["ports"],
                row["description"],
            )
        )
    return tuple(found)


def visible_rules(database: Database) -> frozenset[int]:
    """Nummern der Regeln, die der Benutzer der laufenden Anfrage sieht."""
    with database.connect() as conn:
        return frozenset(row[0] for row in conn.execute("SELECT id FROM firewall_rules"))

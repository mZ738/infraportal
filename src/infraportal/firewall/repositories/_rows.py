"""SQL-Bausteine, Zeilen-Umwandlung und Adress-Prüfungen des Firewall-Managements.

Gemeinsam genutzt von der Klasse ``Repository`` und ihren Teilen; aus
``repository.py`` herausgelöst.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import json
import re
import sqlite3

from ...db import from_db_timestamp
from ..models import (
    AddressNotFoundError,
    DuplicateServerError,
    IpVersionConflictError,
    PendingTicket,
    RuleRecord,
    ServerAddress,
    ServerRecord,
)
from ..validation import (
    MAX_SEARCH_LENGTH,
    Protocol,
    ServerAddressValue,
    ServerInput,
    ServerRole,
    ip_version,
    is_address,
)

# Suchbegriff "20", "VLAN 20" oder "vlan20" sucht exakt nach dieser VLAN-ID.
_VLAN_SEARCH = re.compile(r"^(?:vlan\s*)?([0-9]{1,4})$", re.IGNORECASE)


_SERVER_SELECT = """
    SELECT s.*, u.username AS created_by_username,
           (SELECT json_group_array(json_object('id', a.id, 'ip', a.ip_address,
                   'network', a.network, 'vlan', a.vlan) ORDER BY a.position, a.id)
            FROM server_addresses a WHERE a.server_id = s.id) AS addresses_json,
           (SELECT COUNT(*) FROM firewall_rules r WHERE r.server_id = s.id) AS rule_count,
           (SELECT group_concat(r.tenants, ', ') FROM firewall_rules r
            WHERE r.server_id = s.id AND r.tenants != '') AS rule_tenants
    FROM servers s
    LEFT JOIN users u ON u.id = s.created_by
"""

_RULE_SELECT = """
    SELECT r.*, u.username AS created_by_username,
           ra.ip_address AS server_ip, ra.network AS server_network, ra.vlan AS server_vlan,
           (SELECT group_concat(t.work_item_id) FROM firewall_rule_tickets l
            JOIN firewall_tickets t ON t.id = l.ticket_id
            WHERE l.rule_id = r.id AND t.work_item_id IS NOT NULL) AS ticket_ids
    FROM firewall_rules r
    LEFT JOIN users u ON u.id = r.created_by
    LEFT JOIN server_addresses ra ON ra.id = r.address_id
"""

# Feste Reihenfolge: erst ausgehend (Server = Quelle), dann eingehend; innerhalb nach Dienst.
_RULE_ORDER_COLUMNS = (
    "CASE r.server_role WHEN 'source' THEN 0 ELSE 1 END,"
    " r.protocol, r.port_first, r.ports, r.peer, r.id"
)
_RULE_ORDER = " ORDER BY " + _RULE_ORDER_COLUMNS
# Regeln mehrerer Server: nach Servername gruppiert, innerhalb wie oben.
_RULES_BY_SERVER_FROM = _RULE_SELECT + " JOIN servers s ON s.id = r.server_id"
_RULES_BY_SERVER_ORDER = " ORDER BY s.name COLLATE NOCASE, s.id, " + _RULE_ORDER_COLUMNS
_RULES_BY_SERVER = _RULES_BY_SERVER_FROM + _RULES_BY_SERVER_ORDER
# Liste von Werten als ein Parameter (JSON-Array): keine Grenze für die Anzahl der Variablen.
_IN_JSON = "IN (SELECT value FROM json_each(?))"

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _overlaps(value: str, network: Network) -> bool:
    """Adresse bzw. Netz (normalisiert gespeichert) überschneidet sich mit network.

    Ein Gegenstück als Freitext (seit 3.33.0) hat keine Adresse und überschneidet sich nie.
    """
    try:
        candidate = ipaddress.ip_network(value)
    except ValueError:
        return False
    return candidate.version == network.version and candidate.overlaps(network)


def _server_filter(search: str) -> tuple[str, list[object]]:
    """WHERE-Klausel und Parameter der Serversuche (gemeinsam für Liste und Anzahl)."""
    term = search.strip()[:MAX_SEARCH_LENGTH]
    if not term:
        return "", []
    pattern = f"%{_escape_like(term)}%"
    columns = (
        "s.name",
        "s.products",
        "s.applications",
        "s.team",
        "s.environment",
        "s.description",
    )
    address_columns = ("a.ip_address", "a.network")
    rule_columns = ("r.peer", "r.description", "r.tenants", "r.ticket_reference")
    conditions = [f"{column} LIKE ? ESCAPE '\\'" for column in columns]
    conditions.append(
        "EXISTS (SELECT 1 FROM server_addresses a WHERE a.server_id = s.id AND ("  # noqa: S608
        + " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in address_columns)
        + "))"
    )
    # Spaltennamen sind Konstanten; Werte laufen ausschließlich über Platzhalter.
    conditions.append(
        "EXISTS (SELECT 1 FROM firewall_rules r WHERE r.server_id = s.id AND ("  # noqa: S608
        + " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in rule_columns)
        + "))"
    )
    params: list[object] = [pattern] * (len(columns) + len(address_columns) + len(rule_columns))
    vlan_match = _VLAN_SEARCH.match(term)
    if vlan_match:
        conditions.append(
            "EXISTS (SELECT 1 FROM server_addresses a WHERE a.server_id = s.id AND a.vlan = ?)"
        )
        params.append(int(vlan_match.group(1)))
    return " WHERE " + " OR ".join(conditions), params


def _ensure_unique_name(conn: sqlite3.Connection, name: str, exclude_id: int | None) -> None:
    """Servername eindeutig ohne Beachtung der Groß-/Kleinschreibung, auch bei Umlauten.

    Ergänzt den UNIQUE-Index (COLLATE NOCASE kennt nur ASCII); läuft in der Schreibtransaktion,
    daher ohne Race mit parallelen Anlagen.
    """
    wanted = name.casefold()
    for row in conn.execute("SELECT id, name FROM servers"):
        if row["id"] != exclude_id and row["name"].casefold() == wanted:
            raise DuplicateServerError(name)


def _ensure_rule_fits_server(
    conn: sqlite3.Connection, server_id: int, peer: str, address_id: int | None = None
) -> int | None:
    """Wie RuleInput.validated, aber gegen den aktuellen Stand in der Transaktion (die Adresse
    kann sich seit dem Lesen geändert haben). Liefert die Kennung der Adresse (None = erste
    gewünscht, aber der Server hat keine mehr)."""
    if address_id is None:
        row = conn.execute(
            "SELECT id, ip_address FROM server_addresses WHERE server_id = ?"
            " ORDER BY position, id LIMIT 1",
            (server_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, ip_address FROM server_addresses WHERE id = ? AND server_id = ?",
            (address_id, server_id),
        ).fetchone()
        if (
            row is None
            and conn.execute("SELECT 1 FROM servers WHERE id = ?", (server_id,)).fetchone()
        ):
            raise AddressNotFoundError
    if row is None:
        return None  # Server gelöscht: Fremdschlüssel bzw. rowcount melden das
    server_ip = row["ip_address"]
    if not is_address(peer) or not is_address(server_ip):
        # Freitext oder Client-Netz ohne bekannten Bereich: nichts zu vergleichen.
        return row["id"]
    if ip_version(peer) != ip_version(server_ip):
        raise IpVersionConflictError(
            f"Gegenstück {peer} hat eine andere IP-Version als der Server ({server_ip})"
        )
    if peer == server_ip:
        raise IpVersionConflictError(
            "Das Gegenstück darf nicht die IP-Adresse des Servers selbst sein"
        )
    return row["id"]


def _addresses_from_json(raw: str | None) -> tuple[ServerAddress, ...]:
    items = json.loads(raw or "[]")
    return tuple(
        ServerAddress(item["id"], item["ip"], item["network"] or "", item["vlan"])
        for item in items
        if item and item.get("id") is not None
    )


def _row_to_server(row: sqlite3.Row) -> ServerRecord:
    addresses = _addresses_from_json(row["addresses_json"])
    first = addresses[0] if addresses else None
    return ServerRecord(
        id=row["id"],
        name=row["name"],
        ip_address=first.ip_address if first else "",
        network=first.network if first else "",
        vlan=first.vlan if first else None,
        addresses=addresses,
        products=row["products"],
        applications=row["applications"],
        team=row["team"],
        environment=row["environment"],
        kind=row["kind"],
        net_type=row["net_type"],
        owner=row["owner"],
        net_tenants=row["tenants"],
        description=row["description"],
        rule_count=row["rule_count"],
        created_by=row["created_by_username"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        rule_tenants=row["rule_tenants"] or "",
    )


def _row_to_rule(row: sqlite3.Row) -> RuleRecord:
    return RuleRecord(
        id=row["id"],
        server_id=row["server_id"],
        server_role=ServerRole(row["server_role"]),
        peer=row["peer"],
        protocol=Protocol(row["protocol"]),
        ports=row["ports"],
        port_first=row["port_first"],
        description=row["description"],
        tenants=row["tenants"],
        ticket_reference=row["ticket_reference"],
        form_url=row["form_url"],
        created_by=row["created_by_username"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        ticket_ids=tuple(sorted(int(n) for n in (row["ticket_ids"] or "").split(",") if n)),
        address_id=row["address_id"],
        server_ip=row["server_ip"] or "",
        server_network=row["server_network"] or "",
        server_vlan=row["server_vlan"],
    )


def _row_to_pending(row: sqlite3.Row) -> PendingTicket:
    return PendingTicket(
        id=row["id"],
        server_id=row["server_id"],
        payload=json.loads(row["payload_json"]),
        created_at=from_db_timestamp(row["created_at"]),
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _is_unique_violation(exc: sqlite3.IntegrityError) -> bool:
    return "UNIQUE constraint failed" in str(exc)


def _sync_addresses(conn: sqlite3.Connection, server_id: int, server: ServerInput) -> None:
    """Gleicht die Adressen eines Servers mit dem Formular ab (seit 1.27.0).

    Vorhandene Adressen behalten ihre Kennung, damit ihre Regeln mitgehen. Eine Adresse mit
    Regeln lässt sich nicht entfernen, und ihre IP muss zu den Gegenstücken der Regeln passen.
    """
    current = {
        row["id"]: row
        for row in conn.execute(
            "SELECT id, ip_address FROM server_addresses WHERE server_id = ?", (server_id,)
        )
    }
    wanted: list[tuple[ServerAddressValue, str]] = []
    first = server.addresses[0]
    if first.id is None and current:
        # Ohne Kennung (API, Kommandozeile, alte Formulare): die bisherige erste Adresse.
        row = conn.execute(
            "SELECT id FROM server_addresses WHERE server_id = ? ORDER BY position, id LIMIT 1",
            (server_id,),
        ).fetchone()
        first = dataclasses.replace(first, id=row["id"])
    wanted.append((first, ""))
    position_of = {}
    for index, extra in enumerate(server.more):
        if not extra.is_blank:
            position_of[id(extra)] = index
    rest = [a for a in server.more if not a.is_blank]
    for value, extra in zip(server.addresses[1:], rest, strict=True):
        wanted.append((value, f"addr-{position_of[id(extra)]}-"))
    keep = {value.id for value, _ in wanted if value.id in current}
    for address_id in set(current) - keep:
        used = conn.execute(
            "SELECT COUNT(*) FROM firewall_rules WHERE address_id = ?", (address_id,)
        ).fetchone()[0]
        if used:
            raise IpVersionConflictError(
                f"Die Adresse {current[address_id]['ip_address']} wird von {used} Regel(n)"
                " verwendet und kann nicht entfernt werden",
                _field_of(server, address_id),
            )
    for value, prefix in wanted:
        if value.id not in current:
            continue
        peers = conn.execute(
            "SELECT DISTINCT peer FROM firewall_rules WHERE address_id = ?", (value.id,)
        ).fetchall()
        version = ip_version(value.ip_address)
        if any(is_address(row["peer"]) and ip_version(row["peer"]) != version for row in peers):
            raise IpVersionConflictError(
                "Die IP-Version kann nicht geändert werden, solange Regeln mit"
                " Gegenstücken der bisherigen IP-Version vorhanden sind",
                prefix + "ip_address",
            )
        if any(row["peer"] == value.ip_address for row in peers):
            raise IpVersionConflictError(
                f"Eine vorhandene Regel hat {value.ip_address} als Gegenstück;"
                " der Server kann nicht diese IP-Adresse erhalten",
                prefix + "ip_address",
            )
    removed = set(current) - keep
    if removed:
        conn.execute(
            f"DELETE FROM server_addresses WHERE id {_IN_JSON}",  # noqa: S608 - Konstante
            (json.dumps(sorted(removed)),),
        )
    # Erst alle IPs vorübergehend freimachen (UNIQUE je Server), dann eintragen.
    conn.execute(
        "UPDATE server_addresses SET ip_address = '~' || id WHERE server_id = ?", (server_id,)
    )
    for position, (value, _) in enumerate(wanted):
        if value.id in current:
            conn.execute(
                "UPDATE server_addresses SET position = ?, ip_address = ?, network = ?, vlan = ?"
                " WHERE id = ?",
                (position, value.ip_address, value.network, value.vlan, value.id),
            )
        else:
            conn.execute(
                "INSERT INTO server_addresses (server_id, position, ip_address, network, vlan)"
                " VALUES (?, ?, ?, ?, ?)",
                (server_id, position, value.ip_address, value.network, value.vlan),
            )


def _field_of(server: ServerInput, address_id: int) -> str:
    """Formularfeld einer weiteren Adresse (geleerte Zeile); sonst die erste Adresse."""
    for index, extra in enumerate(server.more):
        if extra.id_value == address_id:
            return f"addr-{index}-ip_address"
    return "ip_address"

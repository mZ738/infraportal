"""Server und Client-Netze: anlegen, ändern, löschen, suchen, Regeln über Server hinweg.

Teil der Klasse ``Repository`` (``firewall/repository.py``). Die Tabelle ``servers`` führt das
Firewall-Management; andere Anwendungen lesen
sie über ``firewall/queries.py``.
"""

from __future__ import annotations

import ipaddress
import json
import sqlite3
from collections.abc import Callable, Collection, Iterable

from ...db import Database, to_db_timestamp, utc_now
from ...repository import User
from ...systems.models import ORIGIN_FIREWALL
from ...systems.repositories.systems import ensure_system, rename_system_row
from ..models import (
    DuplicateServerError,
    IpVersionConflictError,
    RuleMatch,
    ServerLink,
    ServerRecord,
)
from ..validation import KIND_CLIENT_NET, ClientNetInput, ServerInput, ip_version, is_address
from ._rows import (
    _IN_JSON,
    _RULES_BY_SERVER,
    _RULES_BY_SERVER_FROM,
    _RULES_BY_SERVER_ORDER,
    _SERVER_SELECT,
    Network,
    _ensure_unique_name,
    _is_unique_violation,
    _overlaps,
    _row_to_rule,
    _row_to_server,
    _server_filter,
    _sync_addresses,
)


class ServersMixin:
    """Datenzugriff auf Server und Client-Netze; ``_db`` setzt ``Repository``."""

    _db: Database

    def server_ids_by_system(self) -> dict[int, int]:
        """Server je System (``servers.system_id``), für die Sammelbearbeitung in Systeme."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT id, system_id FROM servers WHERE system_id IS NOT NULL")
            return {row["system_id"]: row["id"] for row in rows}

    def create_server(self, server: ServerInput, created_by: User) -> int:
        """server muss bereits validiert sein (ServerInput.validated)."""
        now = to_db_timestamp(utc_now())
        try:
            with self._db.transaction() as conn:
                _ensure_unique_name(conn, server.name, exclude_id=None)
                # Seit 1.33.0 gehört jeder Server zu einem System (Stammtabelle systems).
                system_id = ensure_system(conn, server.name, ORIGIN_FIREWALL, now)
                cursor = conn.execute(
                    "INSERT INTO servers (system_id, name, products, applications, team,"
                    " environment, tenants, description, created_by, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        system_id,
                        server.name,
                        server.products,
                        server.applications,
                        server.team,
                        server.environment,
                        # Seit 3.42.0 auch für Server (Spalte seit 3.37.0 für Client-Netze).
                        server.tenants,
                        server.description,
                        created_by.id,
                        now,
                        now,
                    ),
                )
                server_id = cursor.lastrowid or 0
                for position, address in enumerate(server.addresses):
                    conn.execute(
                        "INSERT INTO server_addresses"
                        " (server_id, position, ip_address, network, vlan)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (server_id, position, address.ip_address, address.network, address.vlan),
                    )
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc):
                raise DuplicateServerError(server.name) from exc
            raise
        return server_id

    def create_client_net(self, net: ClientNetInput, created_by: User) -> int:
        """Client-Netz (seit 3.37.0): ohne System, mit einer Adresse (leer = unbekannt)."""
        now = to_db_timestamp(utc_now())
        try:
            with self._db.transaction() as conn:
                _ensure_unique_name(conn, net.name, exclude_id=None)
                cursor = conn.execute(
                    "INSERT INTO servers (kind, name, net_type, owner, tenants, description,"
                    " created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        KIND_CLIENT_NET,
                        net.name,
                        net.net_type,
                        net.owner,
                        net.tenants,
                        net.description,
                        created_by.id,
                        now,
                        now,
                    ),
                )
                server_id = cursor.lastrowid or 0
                # Die Regeln hängen an einer Adresse; das Netz hat genau eine, auch unbekannt.
                conn.execute(
                    "INSERT INTO server_addresses (server_id, position, ip_address, network)"
                    " VALUES (?, 0, ?, '')",
                    (server_id, net.address),
                )
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc):
                raise DuplicateServerError(net.name) from exc
            raise
        return server_id

    def update_client_net(self, server_id: int, net: ClientNetInput) -> bool:
        """Ändert ein Client-Netz; ein Bereich muss zur IP-Version der Regeln passen."""
        try:
            with self._db.transaction() as conn:
                row = conn.execute("SELECT kind FROM servers WHERE id = ?", (server_id,)).fetchone()
                if row is None or row["kind"] != KIND_CLIENT_NET:
                    return False
                _ensure_unique_name(conn, net.name, exclude_id=server_id)
                if net.address:
                    version = ip_version(net.address)
                    peers = conn.execute(
                        "SELECT DISTINCT peer FROM firewall_rules WHERE server_id = ?",
                        (server_id,),
                    ).fetchall()
                    if any(
                        is_address(p["peer"]) and ip_version(p["peer"]) != version for p in peers
                    ):
                        raise IpVersionConflictError(
                            "Die Regeln des Netzes haben Gegenstücke einer anderen IP-Version",
                            "address",
                        )
                conn.execute(
                    "UPDATE servers SET name = ?, net_type = ?, owner = ?, tenants = ?,"
                    " description = ?, updated_at = ? WHERE id = ?",
                    (
                        net.name,
                        net.net_type,
                        net.owner,
                        net.tenants,
                        net.description,
                        to_db_timestamp(utc_now()),
                        server_id,
                    ),
                )
                first = conn.execute(
                    "SELECT id FROM server_addresses WHERE server_id = ? ORDER BY position, id",
                    (server_id,),
                ).fetchone()
                if first is None:
                    conn.execute(
                        "INSERT INTO server_addresses (server_id, position, ip_address, network)"
                        " VALUES (?, 0, ?, '')",
                        (server_id, net.address),
                    )
                else:
                    conn.execute(
                        "UPDATE server_addresses SET ip_address = ?, network = '', vlan = NULL"
                        " WHERE id = ?",
                        (net.address, first["id"]),
                    )
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc):
                raise DuplicateServerError(net.name) from exc
            raise
        return True

    def get_server(self, server_id: int) -> ServerRecord | None:
        with self._db.connect() as conn:
            row = conn.execute(_SERVER_SELECT + " WHERE s.id = ?", (server_id,)).fetchone()
        return _row_to_server(row) if row else None

    def server_summary(self, name: str) -> dict[str, object] | None:
        """Für Querverweise: Gibt es den Server, wie viele Regeln hat er? None bei leerem Namen."""
        cleaned = " ".join(name.split())
        if not cleaned:
            return None
        server_id = self.find_server_id_by_name(cleaned)
        server = self.get_server(server_id) if server_id is not None else None
        return {"exists": server is not None, "rules": server.rule_count if server else 0}

    def find_server_id_by_name(self, name: str) -> int | None:
        """Server mit genau diesem Namen, ohne Beachtung der Groß-/Kleinschreibung.

        Vergleich in Python (casefold), da SQLite NOCASE nur ASCII berücksichtigt.
        """
        wanted = " ".join(name.split()).casefold()
        if not wanted:
            return None
        with self._db.connect() as conn:
            rows = conn.execute("SELECT id, name FROM servers ORDER BY id").fetchall()
        return next((row["id"] for row in rows if row["name"].casefold() == wanted), None)

    def list_servers(self, *, search: str = "", limit: int | None = None) -> list[ServerRecord]:
        """Suche über Server/System, IP, Netz, VLAN, Notizen sowie Gegenstück/Zweck der Regeln.

        Textfelder als Teiltreffer; das VLAN nur exakt (siehe _VLAN_SEARCH). Mit limit nur die
        ersten Treffer in Sortierreihenfolge (Gesamtzahl: count_servers).
        """
        where, params = _server_filter(search)
        sql = _SERVER_SELECT + where + " ORDER BY s.name COLLATE NOCASE, s.id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, limit))
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_server(row) for row in rows]

    def count_servers(self, *, search: str = "") -> int:
        """Anzahl der Treffer von list_servers mit derselben Suche."""
        where, params = _server_filter(search)
        with self._db.connect() as conn:
            # where stammt aus _server_filter (nur Konstanten, Werte über Platzhalter).
            sql = "SELECT COUNT(*) FROM servers s" + where  # noqa: S608
            return conn.execute(sql, params).fetchone()[0]

    def update_server(self, server_id: int, server: ServerInput) -> bool:
        """Ändert einen Server; die IP-Version muss zu vorhandenen Regeln passen."""
        try:
            with self._db.transaction() as conn:
                _ensure_unique_name(conn, server.name, exclude_id=server_id)
                current = conn.execute(
                    "SELECT name, system_id FROM servers WHERE id = ?", (server_id,)
                ).fetchone()
                if current is not None and current["name"] != server.name:
                    # Der Name gehört dem System: Dort wird umbenannt, der Server zieht mit.
                    if current["system_id"] is None:
                        system_id = ensure_system(
                            conn, server.name, ORIGIN_FIREWALL, to_db_timestamp(utc_now())
                        )
                    else:
                        system_id = rename_system_row(conn, current["system_id"], server.name)
                    conn.execute(
                        "UPDATE servers SET system_id = ? WHERE id = ?", (system_id, server_id)
                    )
                cursor = conn.execute(
                    "UPDATE servers SET name = ?,"
                    " products = ?, applications = ?, team = ?, environment = ?, tenants = ?,"
                    " description = ?, updated_at = ? WHERE id = ?",
                    (
                        server.name,
                        server.products,
                        server.applications,
                        server.team,
                        server.environment,
                        server.tenants,
                        server.description,
                        to_db_timestamp(utc_now()),
                        server_id,
                    ),
                )
                if cursor.rowcount == 1:
                    _sync_addresses(conn, server_id, server)
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc):
                raise DuplicateServerError(server.name) from exc
            raise
        return cursor.rowcount == 1

    def delete_server(self, server_id: int) -> bool:
        """Löscht den Server samt seiner Regeln (ON DELETE CASCADE)."""
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM servers WHERE id = ?", (server_id,))
        return cursor.rowcount == 1

    def search_by_network(self, network: Network) -> tuple[list[ServerRecord], list[RuleMatch]]:
        """Welche Regeln betreffen eine IP-Adresse bzw. ein Netz?

        Eine Regel ist betroffen, wenn ihr Gegenstück sich mit network überschneidet oder die
        IP-Adresse ihres Servers in network liegt. Geliefert werden diese Regeln sowie alle
        Server, die betroffene Regeln haben oder deren IP-Adresse in network liegt.
        SQLite kennt keine Netzoperationen, daher wird in Python gefiltert (linear in der
        Anzahl der Regeln).
        """
        servers, matches = self._snapshot_servers_and_rules()
        matches = [
            match
            for match in matches
            if _overlaps(match.rule.peer, network)
            or _overlaps(match.rule.server_ip or match.server.ip_address, network)
        ]
        hit_ids = {match.server.id for match in matches}
        return [
            server
            for server in servers
            if server.id in hit_ids or any(_overlaps(ip, network) for ip in server.ip_addresses)
        ], matches

    def rules_referencing(self, server: ServerRecord) -> tuple[list[RuleMatch], list[RuleMatch]]:
        """Regeln anderer Server, deren Gegenstück diesen Server betrifft.

        Erste Liste: Gegenstück ist genau die IP-Adresse des Servers (so entsteht auch der Link
        beim Gegenstück). Zweite Liste: Gegenstück ist ein Netz, das die Adresse enthält, z. B.
        10.0.10.0/24 oder 0.0.0.0/0. Sortiert nach Servername. SQL liefert nur Kandidaten
        (gleiche Adresse über den Index oder ein Netz); die Netzprüfung erfolgt in Python.
        """
        # Seit 3.37.0 auch für Client-Netze: Die eigene Adresse kann ein Netz sein, oder fehlen.
        own = {ip for ip in server.ip_addresses if is_address(ip)}
        if not own:
            return [], []
        nets = [ipaddress.ip_network(ip, strict=False) for ip in own]
        direct: list[RuleMatch] = []
        via_network: list[RuleMatch] = []

        def concerns(peer: str) -> bool:
            if peer in own:
                return True
            try:
                network = ipaddress.ip_network(peer)
            except ValueError:
                return False  # Freitext mit Schrägstrich, z. B. „Netz A/B“
            return any(n.version == network.version and n.overlaps(network) for n in nets)

        # Seit 2.5.1 prüft keep() vor dem Umwandeln: Bei vielen Netzregeln fallen die meisten
        # Kandidaten weg, und das Umwandeln war der größte Teil der Zeit. Ist die eigene Adresse
        # ein Netz (Client-Netz), betrifft es auch einzelne Adressen darin.
        if any("/" in ip for ip in own):
            candidates = self._rule_matches(" WHERE r.server_id <> ?", (server.id,), keep=concerns)
        else:
            candidates = self._rule_matches(
                f" WHERE r.server_id <> ? AND (r.peer {_IN_JSON} OR r.peer LIKE '%/%')",
                (server.id, json.dumps(sorted(own))),
                keep=concerns,
            )
        for match in candidates:
            (direct if match.rule.peer in own else via_network).append(match)
        return direct, via_network

    def rule_matches(self, server_ids: Collection[int] | None = None) -> list[RuleMatch]:
        """Regeln mit ihrem Server; ohne server_ids alle Regeln."""
        if server_ids is None:
            return self._rule_matches()
        if not server_ids:
            return []
        return self._rule_matches(f" WHERE r.server_id {_IN_JSON}", (json.dumps(list(server_ids)),))

    def _rule_matches(
        self,
        where: str = "",
        params: tuple[object, ...] = (),
        keep: Callable[[str], bool] | None = None,
    ) -> list[RuleMatch]:
        """Regeln (gefiltert per where, dann je Gegenstück per keep) mit ihrem Server; lädt
        nur die beteiligten Server."""
        with self._db.read_snapshot() as conn:
            rule_rows = conn.execute(
                _RULES_BY_SERVER_FROM + where + _RULES_BY_SERVER_ORDER, params
            ).fetchall()
            if keep is not None:
                rule_rows = [row for row in rule_rows if keep(row["peer"])]
            ids = sorted({row["server_id"] for row in rule_rows})
            server_rows = (
                conn.execute(_SERVER_SELECT + f" WHERE s.id {_IN_JSON}", (json.dumps(ids),))
                if ids
                else ()
            )
            by_id = {server.id: server for server in map(_row_to_server, server_rows)}
        return [
            RuleMatch(server=by_id[rule.server_id], rule=rule)
            for rule in map(_row_to_rule, rule_rows)
        ]

    def _snapshot_servers_and_rules(self) -> tuple[list[ServerRecord], list[RuleMatch]]:
        """Alle Server und alle Regeln aus demselben Datenstand (Netzsuche)."""
        with self._db.read_snapshot() as conn:
            server_rows = conn.execute(
                _SERVER_SELECT + " ORDER BY s.name COLLATE NOCASE, s.id"
            ).fetchall()
            rule_rows = conn.execute(_RULES_BY_SERVER).fetchall()
        servers = [_row_to_server(row) for row in server_rows]
        by_id = {server.id: server for server in servers}
        matches = [
            RuleMatch(server=by_id[rule.server_id], rule=rule)
            for rule in map(_row_to_rule, rule_rows)
        ]
        return servers, matches

    def server_links_by_ip(
        self, addresses: Iterable[str] | None = None
    ) -> dict[str, list[ServerLink]]:
        """Server je IP-Adresse (für die Verlinkung von Gegenstücken; IPs sind nicht eindeutig).

        Mit addresses nur für diese Adressen (über den Index), sonst für alle Server.
        """
        sql = (
            "SELECT DISTINCT s.id, s.name, a.ip_address FROM server_addresses a"
            " JOIN servers s ON s.id = a.server_id"
        )
        params: tuple[object, ...] = ()
        if addresses is not None:
            wanted = sorted(set(addresses))
            if not wanted:
                return {}
            sql += f" WHERE a.ip_address {_IN_JSON}"
            params = (json.dumps(wanted),)
        with self._db.connect() as conn:
            rows = conn.execute(sql + " ORDER BY s.name COLLATE NOCASE, s.id", params).fetchall()
        links: dict[str, list[ServerLink]] = {}
        for row in rows:
            links.setdefault(row["ip_address"], []).append(ServerLink(row["id"], row["name"]))
        return links

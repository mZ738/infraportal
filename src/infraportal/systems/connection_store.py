"""Server / Systeme: von Hand gepflegte Verbindungen (Tabelle ``system_connections``).

Für alles, was weder als Firewall-Regel noch als Abhängigkeit im Portal steht. Mindestens ein
Ende ist ein Server; das andere ist ein Server, ein Client-Netz oder der freie Name eines
Fremdsystems. Mit einem Server verschwinden seine Verbindungen.

Wer auf Teams eingeschränkt ist, liest und schreibt nur Einträge, deren Server alle zu
seinen Teams gehören (``teamscope``); die Ansicht zeigt ihm auch die übrigen Einträge, die einen
seiner Server berühren (``connections.py``).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from starlette.exceptions import HTTPException as StarletteHTTPException

from ..db import Database, to_db_timestamp, utc_now
from ..fielderrors import Collector, FormError
from ..ports import format_port_list, parse_ports

MAX_PURPOSE = 200
MAX_PEER_NAME = 100
PROTOCOLS = {"tcp": "TCP", "udp": "UDP"}


@dataclass(frozen=True)
class End:
    """Ein Ende aus dem Formular: genau eine der drei Angaben ist gesetzt."""

    name: str
    system_id: int | None = None
    net_id: int | None = None


@dataclass(frozen=True)
class ConnectionInput:
    system_id: int
    inbound: bool
    """True: von der Gegenstelle zum Server."""
    peer_system_id: int | None
    peer_net_id: int | None
    peer_name: str
    protocol: str
    ports: str
    purpose: str


@dataclass(frozen=True)
class ConnectionEntry(ConnectionInput):
    id: int
    created_by: str


def between(source: End, target: End) -> tuple[int, bool, int | None, int | None, str]:
    """Die beiden Enden so, wie die Tabelle sie speichert; FormError ohne Server."""
    if source.system_id is None and target.system_id is None:
        raise FormError.one("target", "Mindestens ein Ende muss ein Server aus dem Portal sein")
    if source.system_id is not None and source.system_id == target.system_id:
        raise FormError.one("target", "Quelle und Ziel sind derselbe Server")
    if source.system_id is not None:
        own, peer, inbound = source.system_id, target, False
    else:
        own, peer, inbound = target.system_id or 0, source, True
    name = "" if peer.system_id is not None or peer.net_id is not None else peer.name
    return own, inbound, peer.system_id, peer.net_id, name


def parse_details(protocol: str, ports: str, purpose: str) -> tuple[str, str, str]:
    """Prüft Protokoll, Ports und Zweck; FormError nennt alle fehlerhaften Felder."""
    errors = Collector()
    chosen = protocol.strip().lower()
    with errors.field("protocol"):
        if chosen and chosen not in PROTOCOLS:
            raise ValueError("Protokoll: TCP, UDP oder keine Angabe")
    cleaned = ""
    with errors.field("ports"):
        if ports.strip():
            cleaned = format_port_list(parse_ports(ports))
            if not chosen:
                raise ValueError("Zu einem Port gehört das Protokoll")
    text = " ".join(purpose.split())
    with errors.field("purpose"):
        if not text:
            raise ValueError("Bitte angeben, wofür die Verbindung da ist")
        if len(text) > MAX_PURPOSE:
            raise ValueError(f"Höchstens {MAX_PURPOSE} Zeichen")
    errors.raise_if_any()
    return chosen, cleaned, text


_SELECT = (
    "SELECT id, created_by, system_id, inbound, peer_system_id, peer_net_id, peer_name, protocol,"
    " ports, purpose FROM system_connections"
)


def _values(entry: ConnectionInput) -> tuple[object, ...]:
    return (
        entry.system_id,
        int(entry.inbound),
        entry.peer_system_id,
        entry.peer_net_id,
        entry.peer_name,
        entry.protocol,
        entry.ports,
        entry.purpose,
    )


def _entry(row: sqlite3.Row) -> ConnectionEntry:
    return ConnectionEntry(
        system_id=row["system_id"],
        inbound=bool(row["inbound"]),
        peer_system_id=row["peer_system_id"],
        peer_net_id=row["peer_net_id"],
        peer_name=row["peer_name"],
        protocol=row["protocol"],
        ports=row["ports"],
        purpose=row["purpose"],
        id=row["id"],
        created_by=row["created_by"],
    )


def _reject_duplicate(conn: sqlite3.Connection, entry: ConnectionInput, own_id: int) -> None:
    found = conn.execute(
        "SELECT 1 FROM system_connections WHERE id <> ? AND system_id = ? AND inbound = ?"
        " AND peer_system_id IS ? AND peer_net_id IS ? AND peer_name = ? COLLATE NOCASE"
        " AND protocol = ? AND ports = ?",
        (own_id, *_values(entry)[:-1]),
    ).fetchone()
    if found:
        raise FormError.one("target", "Diese Verbindung ist schon eingetragen")


class ConnectionStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def entries(self) -> list[ConnectionEntry]:
        with self._db.connect() as conn:
            rows = conn.execute(f"{_SELECT} ORDER BY id").fetchall()
        return [_entry(row) for row in rows]

    def get(self, entry_id: int) -> ConnectionEntry | None:
        with self._db.connect() as conn:
            row = conn.execute(f"{_SELECT} WHERE id = ?", (entry_id,)).fetchone()
        return _entry(row) if row else None

    def add(self, entry: ConnectionInput, username: str) -> None:
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            _reject_duplicate(conn, entry, 0)
            conn.execute(
                "INSERT INTO system_connections (system_id, inbound, peer_system_id, peer_net_id,"
                " peer_name, protocol, ports, purpose, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*_values(entry), username, now, now),
            )

    def update(self, entry_id: int, entry: ConnectionInput) -> None:
        with self._db.transaction() as conn:
            _reject_duplicate(conn, entry, entry_id)
            done = conn.execute(
                "UPDATE system_connections SET system_id = ?, inbound = ?, peer_system_id = ?,"
                " peer_net_id = ?, peer_name = ?, protocol = ?, ports = ?, purpose = ?,"
                " updated_at = ? WHERE id = ?",
                (*_values(entry), to_db_timestamp(utc_now()), entry_id),
            )
            if not done.rowcount:
                raise StarletteHTTPException(status_code=404)

    def delete(self, entry_id: int) -> None:
        with self._db.transaction() as conn:
            done = conn.execute("DELETE FROM system_connections WHERE id = ?", (entry_id,))
            if not done.rowcount:
                raise StarletteHTTPException(status_code=404)

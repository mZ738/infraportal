"""Systemzeilen: anlegen, umbenennen, zusammenführen, löschen und lesen.

Die freien Funktionen nehmen eine offene Verbindung und laufen so in der Transaktion
des Aufrufers.
"""

from __future__ import annotations

import sqlite3

from ...db import from_db_timestamp
from ...hostnames import is_fqdn, normalize
from ...lists import split_list
from ..models import (
    INVENTORY_AUTO,
    INVENTORY_NONE,
    INVENTORY_TITLES,
    ORIGIN_CERTIFICATE,
    ORIGIN_FIREWALL,
    ORIGIN_SUGGESTION,
    ORIGIN_SUGGESTION_API,
    Address,
    Defender,
    Disk,
    Folder,
    Hardware,
    ServerTags,
    SoftwareHit,
    SystemConflictError,
    SystemInUseError,
    SystemRecord,
)
from ._base import RepositoryBase


def find_system_id(conn: sqlite3.Connection, name: str) -> int | None:
    """System mit genau diesem Namen, ohne Beachtung der Groß-/Kleinschreibung."""
    wanted = name.casefold()
    for row in conn.execute("SELECT id, name FROM systems ORDER BY id"):
        if row["name"].casefold() == wanted:
            return row["id"]
    return None


def ensure_system(conn: sqlite3.Connection, name: str, origin: str, stamp: str) -> int:
    """Nummer des Systems mit diesem Namen; legt es ohne Meldung an, wenn es fehlt.

    Läuft in der Schreibtransaktion der aufrufenden Anwendung. Seit 2.13.0 entscheidet die
    Herkunft über die Abfrage: Nur was über die API in die Vorschlagsliste kommt
    (ORIGIN_SUGGESTION_API), wird automatisch abgefragt. Was jemand von Hand anlegt
    (Firewall-Management, Zertifikat, Vorschlagsliste im Portal), steht auf „keine“, bis ein
    Admin es umstellt.
    """
    found = find_system_id(conn, name)
    if found is not None:
        return found
    inventory = INVENTORY_AUTO if origin == ORIGIN_SUGGESTION_API else INVENTORY_NONE
    cursor = conn.execute(
        "INSERT INTO systems (name, first_report_at, last_report_at, report_count, inventory,"
        " origin) VALUES (?, ?, ?, 0, ?, ?)",
        (name, stamp, stamp, inventory, origin),
    )
    return cursor.lastrowid or 0


def enable_inventory_from_api(conn: sqlite3.Connection, system_id: int) -> bool:
    """Stellt ein von Hand angelegtes System einmalig auf „automatisch“ (seit 2.13.0).

    Aufgerufen, wenn sein Name über die API in die Vorschlagsliste kommt. Die Herkunft wechselt
    dabei auf ORIGIN_SUGGESTION_API; deshalb greift das nur einmal, und ein „keine“, das ein
    Admin danach setzt, bleibt bei späteren Importen stehen. Systeme mit Meldung („extern“)
    und solche, die schon über die API kamen, bleiben unverändert.
    """
    cursor = conn.execute(
        "UPDATE systems SET inventory = ?, origin = ? WHERE id = ? AND inventory = ?"
        " AND origin IN (?, ?, ?)",
        (
            INVENTORY_AUTO,
            ORIGIN_SUGGESTION_API,
            system_id,
            INVENTORY_NONE,
            ORIGIN_FIREWALL,
            ORIGIN_CERTIFICATE,
            ORIGIN_SUGGESTION,
        ),
    )
    return cursor.rowcount > 0


def link_certificate_systems(
    conn: sqlite3.Connection, certificate_id: int, names: tuple[str, ...], stamp: str
) -> None:
    """Verweise eines Zertifikats auf seine Systeme, in der Reihenfolge des Felds (seit 1.34.0).

    Fehlt ein System, entsteht es ohne Meldung. Läuft in der Schreibtransaktion des Aufrufers.
    """
    conn.execute("DELETE FROM certificate_systems WHERE certificate_id = ?", (certificate_id,))
    for position, name in enumerate(names):
        system_id = ensure_system(conn, name, ORIGIN_CERTIFICATE, stamp)
        conn.execute(
            "INSERT OR IGNORE INTO certificate_systems (certificate_id, system_id, position)"
            " VALUES (?, ?, ?)",
            (certificate_id, system_id, position),
        )


def _refresh_certificate_texts(conn: sqlite3.Connection, system_id: int) -> None:
    """Schreibt das Feld „Server / System“ der Zertifikate eines Systems aus den Verweisen neu."""
    certificate_ids = [
        row[0]
        for row in conn.execute(
            "SELECT certificate_id FROM certificate_systems WHERE system_id = ?", (system_id,)
        )
    ]
    for certificate_id in certificate_ids:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT y.name FROM certificate_systems l JOIN systems y ON y.id = l.system_id"
                " WHERE l.certificate_id = ? ORDER BY l.position, y.id",
                (certificate_id,),
            )
        ]
        conn.execute(
            "UPDATE certificates SET system = ? WHERE id = ?", (", ".join(names), certificate_id)
        )


def _merge_into(conn: sqlite3.Connection, keep: int, drop: int) -> None:
    """Hängt Server, Zertifikate und Verlauf von ``drop`` an ``keep`` und löscht ``drop``."""
    conn.execute("UPDATE servers SET system_id = ? WHERE system_id = ?", (keep, drop))
    conn.execute(
        "INSERT OR IGNORE INTO certificate_systems (certificate_id, system_id, position)"
        " SELECT certificate_id, ?, position FROM certificate_systems WHERE system_id = ?",
        (keep, drop),
    )
    conn.execute("DELETE FROM certificate_systems WHERE system_id = ?", (drop,))
    conn.execute("UPDATE system_changes SET system_id = ? WHERE system_id = ?", (keep, drop))
    # Seit 3.51.0: Einstellungen zum automatischen Start ziehen mit, wo es noch keine gibt.
    conn.execute(
        "UPDATE OR IGNORE service_autostart SET system_id = ? WHERE system_id = ?", (keep, drop)
    )
    # Seit 3.60.0: ebenso die Voraussetzungen, auf beiden Seiten.
    conn.execute(
        "UPDATE OR IGNORE service_requirements SET system_id = ? WHERE system_id = ?",
        (keep, drop),
    )
    conn.execute(
        "UPDATE OR IGNORE service_requirements SET req_system_id = ? WHERE req_system_id = ?",
        (keep, drop),
    )
    conn.execute(
        "UPDATE OR IGNORE check_unwatched SET system_id = ? WHERE system_id = ?", (keep, drop)
    )
    conn.execute("DELETE FROM systems WHERE id = ?", (drop,))


def rename_system_row(conn: sqlite3.Connection, system_id: int, new_name: str) -> int:
    """Gibt dem System einen neuen Namen und liefert die Nummer des Systems, das ihn trägt.

    Gibt es den Namen schon, werden beide Systeme eines (seit 1.34.0 auch, wenn beide gemeldete
    Daten haben): Es bleiben die Daten der jüngeren Meldung, der Verlauf beider Systeme und alle
    Zertifikate. Sind beide Server im Firewall-Management, ist das ein Konflikt. Servername und
    das Feld „Server / System“ der Zertifikate ziehen mit.
    """
    target = find_system_id(conn, new_name)
    keep = system_id
    if target is not None and target != system_id:
        rows = {
            row["id"]: row
            for row in conn.execute(
                "SELECT y.id, y.report_count, y.last_report_at,"
                " (SELECT s.id FROM servers s WHERE s.system_id = y.id) AS server_id"
                " FROM systems y WHERE y.id IN (?, ?)",
                (system_id, target),
            )
        }
        source_row, target_row = rows[system_id], rows[target]
        if source_row["server_id"] is not None and target_row["server_id"] is not None:
            raise SystemConflictError(
                f"„{new_name}“ gibt es bereits, und beide sind Server im"
                " Firewall-Management. Bitte dort einen der beiden Server löschen."
            )
        if source_row["report_count"] and target_row["report_count"]:
            # Beide haben Daten: Es gilt die jüngere Meldung (Zeitstempel in UTC, ISO 8601).
            newer = source_row["last_report_at"] > target_row["last_report_at"]
            keep = system_id if newer else target
        else:
            keep = system_id if source_row["report_count"] else target
        drop = target if keep == system_id else system_id
        _merge_into(conn, keep, drop)
    conn.execute("UPDATE systems SET name = ? WHERE id = ?", (new_name, keep))
    conn.execute("UPDATE servers SET name = ? WHERE system_id = ?", (new_name, keep))
    _refresh_certificate_texts(conn, keep)
    return keep


def _defender_of(row: sqlite3.Row) -> Defender | None:
    if not row["defender_state"]:
        return None
    realtime = row["defender_realtime"]
    signature = row["defender_signature_at"]
    return Defender(
        state=row["defender_state"],
        mode=row["defender_mode"],
        realtime=None if realtime is None else bool(realtime),
        signature_at=from_db_timestamp(signature) if signature else None,
        source=row["defender_source"],
    )


class SystemsMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Systemzeilen ändern und lesen."""

    def delete_system(self, system_id: int) -> bool:
        """Löscht das System samt Daten. Ein Server im Firewall-Management oder ein Zertifikat,
        das es unter „Server / System“ nennt, hält es fest."""
        with self._db.transaction() as conn:
            uses = self._uses(conn, system_id)
            if uses:
                raise SystemInUseError(
                    "Der Server wird noch verwendet: " + "; ".join(uses) + ". Bitte zuerst dort"
                    " löschen oder ändern."
                )
            return conn.execute("DELETE FROM systems WHERE id = ?", (system_id,)).rowcount > 0

    @staticmethod
    def _uses(conn: sqlite3.Connection, system_id: int) -> list[str]:
        uses: list[str] = []
        if conn.execute("SELECT 1 FROM servers WHERE system_id = ?", (system_id,)).fetchone():
            uses.append("als Server im Firewall-Management")
        count = conn.execute(
            "SELECT COUNT(*) FROM certificate_systems WHERE system_id = ?", (system_id,)
        ).fetchone()[0]
        if count:
            uses.append(f"in {count} {'Zertifikat' if count == 1 else 'Zertifikaten'}")
        return uses

    def certificate_ids(self, system_id: int) -> list[int]:
        """Zertifikate, die das System unter „Server / System“ nennen (auch archivierte)."""
        with self._db.connect() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT certificate_id FROM certificate_systems WHERE system_id = ?"
                    " ORDER BY certificate_id",
                    (system_id,),
                )
            ]

    def rename_system(self, system_id: int, new_name: str) -> int:
        """Benennt um (``new_name`` ist schon ein geprüfter FQDN); liefert die Nummer des
        Systems, das den Namen danach trägt. Siehe rename_system_row."""
        with self._db.transaction() as conn:
            return rename_system_row(conn, system_id, new_name)

    def lowercase_names(self) -> list[tuple[str, str]]:
        """Schreibt FQDN klein, die nur an Großbuchstaben scheitern (seit 2.4.1).

        Altbestand vor 1.33.0 trägt Namen wie eingegeben. Geändert wird nur die Schreibweise,
        über rename_system_row, damit Server und Zertifikate mitziehen. Einen zweiten Server mit
        dem klein geschriebenen Namen gibt es nicht (``UNIQUE COLLATE NOCASE``). Liefert die
        Paare aus bisherigem und neuem Namen.
        """
        done: list[tuple[str, str]] = []
        with self._db.transaction() as conn:
            rows = conn.execute("SELECT id, name FROM systems ORDER BY id").fetchall()
            for row in rows:
                name = row["name"]
                lower = name.lower()
                if name == lower or not is_fqdn(lower):
                    continue
                rename_system_row(conn, row["id"], lower)
                done.append((name, lower))
        return done

    def set_inventory(self, system_id: int, inventory: str) -> bool:
        if inventory not in INVENTORY_TITLES:
            raise ValueError("Inventarisierung: unbekannter Wert")
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE systems SET inventory = ? WHERE id = ?", (inventory, system_id)
            )
        return cursor.rowcount == 1

    def set_external(self, system_id: int, external: bool) -> bool:
        """Kennzeichen „extern erreichbar“ (seit 3.5.0)."""
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE systems SET external = ? WHERE id = ?", (int(external), system_id)
            )
        return cursor.rowcount == 1

    def incomplete_systems(self) -> list[SystemRecord]:
        """Systeme, deren Name kein FQDN ist (Altbestand vor 1.33.0)."""
        return [record for record in self._records() if not record.name_complete]

    def products(self) -> dict[int, str]:
        """Produkte je System, wie am Server im Firewall-Management eingetragen (seit 2.6.0)."""
        with self._db.connect() as conn:
            return {
                row["system_id"]: row["products"]
                for row in conn.execute(
                    "SELECT system_id, products FROM servers"
                    " WHERE system_id IS NOT NULL AND products <> ''"
                )
            }

    def entered_addresses(self) -> dict[int, list[str]]:
        """Von Hand eingetragene Adressen je System (Formular, seit 2.6.3), in Reihenfolge."""
        result: dict[int, list[str]] = {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.system_id, a.ip_address FROM server_addresses a"
                " JOIN servers s ON s.id = a.server_id"
                " WHERE s.system_id IS NOT NULL ORDER BY s.system_id, a.position, a.id"
            ).fetchall()
        for row in rows:
            result.setdefault(row["system_id"], []).append(row["ip_address"])
        return result

    def teams(self) -> dict[int, str]:
        """Sachgebiet je System, wie am Server eingetragen (seit 3.44.0). Alles, was an einem
        Server hängt, erbt es."""
        with self._db.connect() as conn:
            return {
                row["system_id"]: row["team"]
                for row in conn.execute(
                    "SELECT system_id, team FROM servers WHERE system_id IS NOT NULL AND team <> ''"
                )
            }

    def names(self) -> list[tuple[int, str, str]]:
        """Seit 4.13.0: (Nummer, Name, gemeldeter FQDN) je System, ohne alles Weitere. Darüber
        findet ein Automic-Agent zu seinem Server (``web/automic_bridge.py``)."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT id, name, fqdn FROM systems ORDER BY id").fetchall()
        return [(row["id"], row["name"], row["fqdn"]) for row in rows]

    def server_tags(self) -> dict[int, ServerTags]:
        """Sachgebiet und Mandanten je System (seit 3.44.0), für die Labels der Alarme."""
        teams = self.teams()
        tenants = self.tenants()
        return {
            system_id: ServerTags(team=teams.get(system_id, ""), tenants=tenants.get(system_id, ()))
            for system_id in teams.keys() | tenants.keys()
        }

    def environments(self) -> dict[int, str]:
        """Umgebung je System, wie am Server eingetragen (seit 2.6.0)."""
        with self._db.connect() as conn:
            return {
                row["system_id"]: row["environment"]
                for row in conn.execute(
                    "SELECT system_id, environment FROM servers"
                    " WHERE system_id IS NOT NULL AND environment <> ''"
                )
            }

    def tenants(self) -> dict[int, tuple[str, ...]]:
        """Mandanten je System, wie am Server eingetragen (seit 3.42.0, mehrere je Server).

        Nur aus dem Formular des Servers: Abfragen, Meldungen und Skripte schreiben die Spalte
        nie (``servers.tenants``; Client-Netze haben kein System und zählen nicht).
        """
        with self._db.connect() as conn:
            return {
                row["system_id"]: split_list(row["tenants"])
                for row in conn.execute(
                    "SELECT system_id, tenants FROM servers"
                    " WHERE system_id IS NOT NULL AND tenants <> ''"
                )
            }

    def server_system_id(self, server_id: int) -> int | None:
        """System eines Servers im Firewall-Management (seit 2.5.0)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT system_id FROM servers WHERE id = ?", (server_id,)
            ).fetchone()
        return row["system_id"] if row is not None else None

    def system_server_id(self, system_id: int) -> int | None:
        """Server im Firewall-Management zu einem System (seit 2.5.0)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM servers WHERE system_id = ?", (system_id,)
            ).fetchone()
        return row["id"] if row is not None else None

    def server_ids(self) -> dict[int, int]:
        """Nummer des Servers im Firewall-Management je System."""
        with self._db.connect() as conn:
            return {
                row["system_id"]: row["id"]
                for row in conn.execute(
                    "SELECT id, system_id FROM servers WHERE system_id IS NOT NULL"
                )
            }

    # -- Lesen --

    # where kommt nur aus festen Texten dieser Klasse, nie aus einer Eingabe.
    def _records(self, where: str = "", params: tuple[object, ...] = ()) -> list[SystemRecord]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM system_software w WHERE w.system_id = s.id)"  # noqa: S608
                f" AS software_count FROM systems s {where} ORDER BY s.name COLLATE NOCASE",
                params,
            ).fetchall()
            disks: dict[int, list[Disk]] = {}
            for row in conn.execute(
                "SELECT system_id, name, label, filesystem, size_bytes, free_bytes"
                " FROM system_disks ORDER BY system_id, position"
            ):
                disks.setdefault(row["system_id"], []).append(
                    Disk(
                        row["name"],
                        row["label"],
                        row["filesystem"],
                        row["size_bytes"],
                        row["free_bytes"],
                    )
                )
            folders: dict[int, list[Folder]] = {}
            for row in conn.execute(
                "SELECT system_id, path, present, size_bytes, file_count, complete, reason"
                " FROM system_folders ORDER BY system_id, position"
            ):
                folders.setdefault(row["system_id"], []).append(
                    Folder(
                        row["path"],
                        bool(row["present"]),
                        row["size_bytes"],
                        row["file_count"],
                        bool(row["complete"]),
                        row["reason"],
                    )
                )
            addresses: dict[int, list[Address]] = {}
            for row in conn.execute(
                "SELECT system_id, ip_address, prefix, network FROM system_addresses"
                " ORDER BY system_id, position"
            ):
                addresses.setdefault(row["system_id"], []).append(
                    Address(row["ip_address"], row["prefix"], row["network"])
                )
        return [
            SystemRecord(
                id=row["id"],
                name=row["name"],
                fqdn=row["fqdn"],
                os_family=row["os_family"],
                os_name=row["os_name"],
                os_version=row["os_version"],
                os_build=row["os_build"],
                last_boot=from_db_timestamp(row["last_boot"]) if row["last_boot"] else None,
                last_update=row["last_update"],
                first_report_at=from_db_timestamp(row["first_report_at"]),
                last_report_at=from_db_timestamp(row["last_report_at"]),
                report_count=row["report_count"],
                software_count=row["software_count"],
                addresses=tuple(addresses.get(row["id"], ())),
                inventory=row["inventory"],
                external=bool(row["external"]),
                origin=row["origin"],
                hardware=Hardware(
                    row["cpu_name"], row["cpu_cores"], row["cpu_logical"], row["memory_bytes"]
                ),
                os_display_version=row["os_display_version"],
                os_revision=row["os_revision"],
                reboot_pending=(
                    None if row["reboot_pending"] is None else bool(row["reboot_pending"])
                ),
                disks=tuple(disks.get(row["id"], ())),
                folders=tuple(folders.get(row["id"], ())),
                tasks_reported=bool(row["tasks_reported"]),
                state_checked_at=from_db_timestamp(row["state_checked_at"])
                if row["state_checked_at"]
                else None,
                events_reported=bool(row["events_reported"]),
                iis_reported=bool(row["iis_reported"]),
                updates_reported=bool(row["updates_reported"]),
                patches_reported=bool(row["patches_reported"]),
                hotfixes_reported=bool(row["hotfixes_reported"]),
                defender=_defender_of(row),
                missing=tuple(item for item in row["missing"].split(", ") if item),
            )
            for row in rows
        ]

    def list_systems(self, search: str = "") -> list[SystemRecord]:
        term = search.strip()
        if not term:
            return self._records()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        where = (
            "WHERE s.name LIKE ? ESCAPE '\\' OR s.fqdn LIKE ? ESCAPE '\\'"
            " OR s.os_name LIKE ? ESCAPE '\\' OR s.os_version LIKE ? ESCAPE '\\'"
            " OR EXISTS (SELECT 1 FROM system_addresses a WHERE a.system_id = s.id"
            " AND a.ip_address LIKE ? ESCAPE '\\')"
            " OR EXISTS (SELECT 1 FROM system_software w WHERE w.system_id = s.id"
            " AND w.name LIKE ? ESCAPE '\\')"
            # Seit 2.6.0 auch die Produkte des Servers aus dem Firewall-Management.
            " OR EXISTS (SELECT 1 FROM servers v WHERE v.system_id = s.id"
            " AND v.products LIKE ? ESCAPE '\\')"
        )
        return self._records(where, (pattern,) * 7)

    def get_system(self, system_id: int) -> SystemRecord | None:
        found = self._records("WHERE s.id = ?", (system_id,))
        return found[0] if found else None

    def find_by_name(self, name: str) -> SystemRecord | None:
        found = self._records("WHERE s.name = ?", (normalize(name),))
        return found[0] if found else None

    def search_software(self, name: str = "", version: str = "") -> list[SoftwareHit]:
        """Anwendungen über alle Systeme: Name enthält, Version beginnt mit."""

        def escaped(value: str) -> str:
            return value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

        clauses: list[str] = []
        params: list[object] = []
        if name.strip():
            clauses.append("w.name LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped(name)}%")
        if version.strip():
            clauses.append("w.version LIKE ? ESCAPE '\\'")
            params.append(f"{escaped(version)}%")
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        # where besteht nur aus den festen Texten oben.
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.id AS system_id, s.name AS system, w.name, w.version, w.publisher,"  # noqa: S608
                f" w.installed FROM system_software w JOIN systems s ON s.id = w.system_id {where}"
                " ORDER BY w.name COLLATE NOCASE, w.version, s.name COLLATE NOCASE",
                params,
            ).fetchall()
        return [
            SoftwareHit(
                r["system_id"], r["system"], r["name"], r["version"], r["publisher"], r["installed"]
            )
            for r in rows
        ]

    def count_systems(self) -> int:
        with self._db.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM systems").fetchone()[0]

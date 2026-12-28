"""Verwaltung → „Team fehlt“ (seit 3.45.0): Einträge ohne Sachgebiet je Anwendung.

Eingeschränkte Benutzer sehen einen
Eintrag ohne Sachgebiet nie; diese Seite zeigt Admins, was fehlt, mit Direktlink. Zuordnen auf
einmal geht nur in den Tabellen, die das Sachgebiet mit 3.45.0 bekommen haben und kein eigenes
Formular mit weiteren Prüfungen haben (AD-Überwachung, AD-Berechtigungen, SAP, Push-Prüfungen).
Software fehlt seit 3.46.0: Ein Produkt ohne Sachgebiet ist Standard-Software, die alle sehen.
Server, Zertifikate und Lizenzen bekommen es in ihrem Formular, weil dort mehr geprüft wird
(etwa: Lizenz und Pool im selben Sachgebiet). Automic und die Zertifikats-Überwachung haben kein
eigenes Feld: Dort fehlt eine passende Regel bzw. das Sachgebiet am Zertifikat.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

from .config import (
    AD_APP,
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SYSTEMS_APP,
    VULNERABILITIES_APP,
    Settings,
)
from .db import Database, to_db_timestamp, utc_now
from .team_term import TERM
from .teams import TeamRule

MAX_ROWS = 500
"""Je Abschnitt höchstens so viele Zeilen; die Zahl darüber nennt alle."""
MAX_ASSIGN = 500

_CHUNK = 500
"""So viele Kennungen je UPDATE (Grenze für Platzhalter)."""


@dataclass(frozen=True)
class Bulk:
    """Abschnitt, in dem „Zuordnen“ das Sachgebiet direkt setzt. Nur Konstanten, nie Eingaben."""

    table: str
    name: str
    """SQL-Ausdruck für den Namen im Änderungsprotokoll."""
    where: str = ""
    """Weitere Bedingung, dieselbe wie in der Abfrage des Abschnitts."""
    touch: bool = False
    """Die Tabelle hat ``updated_at``."""


BULK: dict[str, Bulk] = {
    # Seit 3.46.0 auch Server, Zertifikate, Lizenzen, Pools und Zugänge.
    # Client-Netze haben kein Sachgebiet und fehlen hier.
    "servers": Bulk("servers", "name", "kind <> 'client_net'", touch=True),
    "certificates": Bulk(
        "certificates",
        "COALESCE(NULLIF(label, ''), common_name, subject)",
        "archived = 0",
        touch=True,
    ),
    "licenses": Bulk("licenses", "product", touch=True),
    "pools": Bulk("license_pools", "name", touch=True),
    "credentials": Bulk("credentials", "name", touch=True),
    "adwatch": Bulk("adwatch_groups", "name"),
    "adperm": Bulk("ad_applications", "name"),
    "sap": Bulk("sap_systems", "sid"),
    "push": Bulk("push_checks", "name"),
}


@dataclass(frozen=True)
class Assigned:
    """Ergebnis von assign: geänderte Einträge (Namen) und übersprungene (Zahl, mit Grund)."""

    names: tuple[str, ...]
    skipped: int = 0
    reason: str = ""


@dataclass(frozen=True)
class Gap:
    id: int
    name: str
    url: str
    detail: str = ""


@dataclass(frozen=True)
class GapSection:
    key: str
    title: str
    gaps: tuple[Gap, ...]
    total: int
    how: str
    """Wie man das Sachgebiet setzt (ein Satz)."""
    rules_url: str = ""
    """Einstellung mit den Zuordnungsregeln, falls es welche gibt."""
    bulk: bool = False
    apply_rules: bool = False
    """Knopf „Regeln anwenden“ für diesen Abschnitt."""

    @property
    def more(self) -> int:
        return self.total - len(self.gaps)


@dataclass
class Sources:
    """Was nicht in der Datenbank steht: die Ansicht der Zertifikats-Überwachung."""

    monitor_views: Callable[[], Sequence[object]] | None = None


def _rows(conn: sqlite3.Connection, sql: str) -> tuple[list[sqlite3.Row], int]:
    rows = conn.execute(f"{sql} LIMIT {MAX_ROWS + 1}").fetchall()
    if len(rows) <= MAX_ROWS:
        return rows, len(rows)
    # sql kommt nur aus diesem Modul (feste Abfragen), nie aus einer Eingabe.
    count_sql = "SELECT COUNT(*) FROM (" + sql + ")"  # noqa: S608
    return rows[:MAX_ROWS], conn.execute(count_sql).fetchone()[0]


def _server_url(settings: Settings, server_id: int, system_id: int | None) -> str:
    """Seite des Servers: in Server / Systeme über das System, sonst im Firewall-Management."""
    if settings.is_enabled(SYSTEMS_APP) and system_id is not None:
        return f"/{SYSTEMS_APP}/systems/{system_id}"
    return f"/{FIREWALL_APP}/servers/{server_id}"


def collect(
    database: Database, settings: Settings, sources: Sources | None = None
) -> list[GapSection]:
    """Je eingeschaltete Anwendung ein Abschnitt; leere Abschnitte bleiben weg."""
    sources = sources or Sources()
    sections: list[GapSection] = []

    def add(section: GapSection) -> None:
        if section.total:
            sections.append(section)

    with database.connect() as conn:
        if settings.is_enabled(SYSTEMS_APP) or settings.is_enabled(FIREWALL_APP):
            rows, total = _rows(
                conn,
                "SELECT id, name, system_id, environment FROM servers WHERE team = ''"
                " AND kind <> 'client_net' ORDER BY name COLLATE NOCASE",
            )
            add(
                GapSection(
                    "servers",
                    "Server",
                    tuple(
                        Gap(
                            r["id"],
                            r["name"],
                            _server_url(settings, r["id"], r["system_id"]),
                            r["environment"],
                        )
                        for r in rows
                    ),
                    total,
                    "Hier zuordnen oder auf der Seite des Servers „Bearbeiten“; dort ist es"
                    " Pflicht. Laufwerke, Dienste, Regeln und Befunde des Servers erben es.",
                    bulk=True,
                )
            )
        if settings.is_enabled(VULNERABILITIES_APP):
            # Befunde erben das Sachgebiet vom Server des Hosts; ohne Server fehlt es.
            rows, total = _rows(
                conn,
                "SELECT h.id, h.name, h.system_id IS NULL AS without_server"
                " FROM vuln_hosts h WHERE NOT EXISTS (SELECT 1 FROM servers s"
                " WHERE s.system_id = h.system_id AND s.team <> '')"
                " ORDER BY h.name COLLATE NOCASE",
            )
            add(
                GapSection(
                    "vulnerabilities",
                    "Hosts der Schwachstellen",
                    tuple(
                        Gap(
                            r["id"],
                            r["name"],
                            f"/{VULNERABILITIES_APP}/hosts/{r['id']}",
                            "kein Server zugeordnet"
                            if r["without_server"]
                            else f"Server ohne {TERM.one}",
                        )
                        for r in rows
                    ),
                    total,
                    f"Kein eigenes Feld: Die Befunde erben das {TERM.one} vom Server des Hosts. Den"
                    f" Host einem Server zuordnen bzw. das {TERM.one} am Server setzen.",
                )
            )
        if settings.is_enabled(CERTIFICATES_APP):
            rows, total = _rows(
                conn,
                "SELECT id, COALESCE(NULLIF(label, ''), common_name, subject) AS name"
                " FROM certificates WHERE team = '' AND archived = 0"
                " ORDER BY name COLLATE NOCASE",
            )
            add(
                GapSection(
                    "certificates",
                    "Zertifikate",
                    tuple(
                        Gap(r["id"], r["name"], f"/{CERTIFICATES_APP}/certificates/{r['id']}")
                        for r in rows
                    ),
                    total,
                    "Hier zuordnen oder am Zertifikat „Bearbeiten“; dort ist es Pflicht."
                    " Archivierte zählen nicht.",
                    bulk=True,
                )
            )
        if settings.is_enabled(LICENSES_APP):
            fit = (
                f" Lizenzen eines Pools müssen das {TERM.one} des Pools haben: Passt es nicht,"
                " bleibt der Eintrag aus."
            )
            how_of = {
                "licenses": fit,
                "pools": fit + f" Ein Pool gibt sein {TERM.one} an seine Lizenzen ohne {TERM.one}"
                " weiter.",
                "credentials": "",
            }
            for key, title, sql, path in (
                (
                    "licenses",
                    "Lizenzen",
                    "SELECT id, product AS name, vendor AS detail FROM licenses WHERE team = ''"
                    " ORDER BY product COLLATE NOCASE",
                    "licenses",
                ),
                (
                    "pools",
                    "Lizenz-Pools",
                    "SELECT id, name, '' AS detail FROM license_pools WHERE team = ''"
                    " ORDER BY name COLLATE NOCASE",
                    "pools",
                ),
                (
                    "credentials",
                    "Zugänge",
                    "SELECT id, name, service AS detail FROM credentials WHERE team = ''"
                    " ORDER BY name COLLATE NOCASE",
                    "credentials",
                ),
            ):
                rows, total = _rows(conn, sql)
                add(
                    GapSection(
                        key,
                        title,
                        tuple(
                            Gap(
                                r["id"], r["name"], f"/{LICENSES_APP}/{path}/{r['id']}", r["detail"]
                            )
                            for r in rows
                        ),
                        total,
                        "Hier zuordnen oder im Formular „Bearbeiten“; dort ist es Pflicht."
                        + how_of[key],
                        bulk=True,
                    )
                )
        if settings.is_enabled(ADWATCH_APP):
            rows, total = _rows(
                conn,
                "SELECT id, name, domain FROM adwatch_groups WHERE team = ''"
                " ORDER BY name COLLATE NOCASE",
            )
            add(
                GapSection(
                    "adwatch",
                    "Überwachte AD-Gruppen",
                    tuple(
                        Gap(r["id"], r["name"], f"/{ADWATCH_APP}/gruppen/{r['id']}", r["domain"])
                        for r in rows
                    ),
                    total,
                    "Hier zuordnen oder auf der Seite der Gruppe.",
                    bulk=True,
                )
            )
        if settings.is_enabled(AD_APP):
            rows, total = _rows(
                conn,
                "SELECT a.id, a.name, t.name AS tenant FROM ad_applications a"
                " JOIN ad_tenants t ON t.id = a.tenant_id WHERE a.team = ''"
                " ORDER BY t.name COLLATE NOCASE, a.name COLLATE NOCASE",
            )
            add(
                GapSection(
                    "adperm",
                    "Applikationen der AD-Berechtigungen",
                    tuple(Gap(r["id"], r["name"], "/admin/adperm", r["tenant"]) for r in rows),
                    total,
                    "Hier zuordnen oder unter Verwaltung → AD-Berechtigungen.",
                    bulk=True,
                )
            )
        if settings.is_enabled(SAP_APP):
            rows, total = _rows(
                conn,
                "SELECT id, sid AS name, description FROM sap_systems WHERE team = '' ORDER BY sid",
            )
            add(
                GapSection(
                    "sap",
                    "SAP-Systeme",
                    tuple(
                        Gap(r["id"], r["name"], f"/{SAP_APP}/systems/{r['name']}", r["description"])
                        for r in rows
                    ),
                    total,
                    "Hier zuordnen, auf der Seite des Systems oder per Regel nach SID.",
                    rules_url=f"/admin/settings?app={SAP_APP}#SAP_TEAM_RULES",
                    bulk=True,
                    apply_rules=bool(settings.sap.team_rules),
                )
            )
        if settings.is_enabled(MONITORING_APP):
            rows, total = _rows(
                conn,
                "SELECT id, name, collector FROM push_checks WHERE team = ''"
                " ORDER BY name COLLATE NOCASE",
            )
            add(
                GapSection(
                    "push",
                    "Gemeldete Prüfungen",
                    tuple(
                        Gap(r["id"], r["name"], f"/{MONITORING_APP}/push/{r['id']}", r["collector"])
                        for r in rows
                    ),
                    total,
                    "Hier zuordnen, auf der Seite der Prüfung, per Regel nach Name oder im"
                    " Skript mit team.",
                    rules_url=f"/admin/settings?app={MONITORING_APP}#MONITORING_PUSH_TEAM_RULES",
                    bulk=True,
                    apply_rules=bool(settings.monitoring.push_team_rules),
                )
            )
        if settings.is_enabled(AUTOMIC_APP) and settings.automic.enabled:
            types = settings.automic.types
            marks = ",".join("?" * len(types))
            names = [
                row[0]
                for row in conn.execute(
                    f"SELECT DISTINCT name FROM automic_runs WHERE type IN ({marks})"  # noqa: S608
                    " ORDER BY name",
                    types,
                ).fetchall()
            ]
            missing = [name for name in names if not settings.automic.team_of(name)]
            add(
                GapSection(
                    "automic",
                    "Automic-Objekte",
                    tuple(
                        Gap(i, name, f"/{AUTOMIC_APP}/runs?q={quote(name)}")
                        for i, name in enumerate(missing[:MAX_ROWS])
                    ),
                    len(missing),
                    "Kein eigenes Feld: eine Regel nach Objektname ergänzen; sie wirkt sofort.",
                    rules_url=f"/admin/settings?app={AUTOMIC_APP}#AUTOMIC_TEAM_RULES",
                )
            )
    if sources.monitor_views is not None:
        missing_views = [view for view in sources.monitor_views() if not getattr(view, "team", "")]
        add(
            GapSection(
                "endpoints",
                "Adressen der Zertifikats-Überwachung",
                tuple(
                    Gap(
                        view.target.id,  # type: ignore[attr-defined]
                        view.target.endpoint,  # type: ignore[attr-defined]
                        f"/{CERTIFICATES_APP}/monitoring",
                        view.label,  # type: ignore[attr-defined]
                    )
                    for view in missing_views[:MAX_ROWS]
                ),
                len(missing_views),
                f"Kein eigenes Feld: Das {TERM.one} kommt vom Zertifikat der Adresse; am"
                " Zertifikat nachtragen oder die Adresse einem Zertifikat zuordnen.",
            )
        )
    return sections


def assign(
    database: Database,
    key: str,
    ids: Sequence[int],
    team: str,
    *,
    everything: bool = False,
) -> Assigned:
    """Sachgebiet für die gewählten Einträge eines Abschnitts setzen, nur wo es noch fehlt.

    ``everything`` (seit 3.46.0): alle Einträge des Abschnitts ohne Sachgebiet, auch die nicht
    angezeigten; ``ids`` zählt dann nicht. ``team`` ist schon geprüft (teams.check_team).
    Lizenzen in einem Pool mit anderem Sachgebiet und Pools mit Lizenzen eines anderen
    Sachgebiets bleiben aus (sie müssen zusammenpassen); ein Pool gibt sein neues Sachgebiet an
    seine Lizenzen ohne Sachgebiet weiter.
    """
    bulk = BULK.get(key)
    if bulk is None:
        raise ValueError("In diesem Abschnitt lässt sich nicht hier zuordnen.")
    if not everything:
        if not ids:
            raise ValueError("Bitte mindestens einen Eintrag auswählen.")
        if len(ids) > MAX_ASSIGN:
            raise ValueError(f"Höchstens {MAX_ASSIGN} Einträge auf einmal.")
    conditions = ["team = ''"] + ([bulk.where] if bulk.where else [])
    params: list[object] = []
    if not everything:
        conditions.append(f"id IN ({','.join('?' * len(ids))})")
        params.extend(ids)
    wanted = team.casefold()
    stamp = to_db_timestamp(utc_now())
    with database.transaction() as conn:
        # Tabelle, Ausdrücke und Bedingungen sind Konstanten aus BULK.
        rows = conn.execute(
            f"SELECT id, {bulk.name} AS name FROM {bulk.table}"  # noqa: S608
            f" WHERE {' AND '.join(conditions)} ORDER BY name COLLATE NOCASE",
            params,
        ).fetchall()
        chosen = [(row["id"], row["name"]) for row in rows]
        reason = ""
        if key == "licenses":
            pools = {
                row["id"]: row["team"]
                for row in conn.execute("SELECT id, team FROM license_pools WHERE team <> ''")
            }
            pool_of = {
                row["id"]: row["pool_id"]
                for row in conn.execute(
                    "SELECT id, pool_id FROM licenses WHERE pool_id IS NOT NULL"
                )
            }
            chosen = [
                (number, name)
                for number, name in chosen
                if pools.get(pool_of.get(number, 0), team).casefold() == wanted
            ]
            reason = f"Lizenz in einem Pool mit anderem {TERM.one}"
        elif key == "pools":
            other = {
                row["pool_id"]
                for row in conn.execute(
                    "SELECT pool_id, team FROM licenses WHERE pool_id IS NOT NULL AND team <> ''"
                )
                if row["team"].casefold() != wanted
            }
            chosen = [(number, name) for number, name in chosen if number not in other]
            reason = f"Pool mit Lizenzen eines anderen {TERM.genitive}"
        numbers = [number for number, _ in chosen]
        touch = ", updated_at = ?" if bulk.touch else ""
        for start in range(0, len(numbers), _CHUNK):
            part = numbers[start : start + _CHUNK]
            marks = ",".join("?" * len(part))
            conn.execute(
                f"UPDATE {bulk.table} SET team = ?{touch}"  # noqa: S608
                f" WHERE team = '' AND id IN ({marks})",
                (team, *([stamp] if bulk.touch else []), *part),
            )
            if key == "pools":
                conn.execute(
                    "UPDATE licenses SET team = ?, updated_at = ?"  # noqa: S608
                    f" WHERE team = '' AND pool_id IN ({marks})",
                    (team, stamp, *part),
                )
    skipped = len(rows) - len(chosen)
    return Assigned(tuple(name for _, name in chosen), skipped, reason if skipped else "")


RuleApplier = Callable[[Sequence[TeamRule]], int]
"""Wendet Regeln auf die Einträge einer Anwendung ohne Sachgebiet an; Zahl der zugeordneten."""


def apply_rules(settings: Settings, appliers: Mapping[str, RuleApplier]) -> dict[str, int]:
    """Zuordnungsregeln auf Einträge ohne Sachgebiet anwenden; je Abschnitt die Zahl.

    ``appliers`` nennt je Abschnitt (``sap``, ``push``) den Anwender der Anwendung. Er kommt vom
    Aufrufer, damit dieses Modul keine Anwendung importiert. Aufgerufen wird er nur, wenn die
    Anwendung aktiv ist und Regeln hat.
    """
    due: tuple[tuple[str, str, Sequence[TeamRule]], ...] = (
        ("sap", SAP_APP, settings.sap.team_rules),
        ("push", MONITORING_APP, settings.monitoring.push_team_rules),
    )
    return {
        key: appliers[key](rules) for key, app, rules in due if settings.is_enabled(app) and rules
    }

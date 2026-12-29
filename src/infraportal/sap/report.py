"""SAP: Bericht des Skripts hana-abfrage.py prüfen (seit 3.13.0).

Das Skript liefert je Datenbank und Abfrage Zeilen aus Text oder einen Fehlertext. Namen und
Spaltenzahl der Abfragen stehen hier und im Skript (``deploy/skripte/hana-abfrage.py``); wer
eine ändert, ändert beide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..monitoring.external import HeartbeatError, clean_collector

KIND_SYSTEM, KIND_TENANT = "system", "tenant"
KINDS = (KIND_SYSTEM, KIND_TENANT)
KIND_TITLES = {KIND_SYSTEM: "System-DB", KIND_TENANT: "Tenant"}
Q_IDENTITY, Q_DATABASES, Q_REPLICATION = "identity", "databases", "replication"
Q_BLOCKED, Q_LOCKS, Q_BACKUPS, Q_ALERTS = "blocked", "locks", "backups", "alerts"
Q_SERVICES, Q_LICENSE, Q_BACKUP_SUCCESS = "services", "license", "backup_success"
Q_REPLICATION_DETAILS, Q_CHECKERS = "replication_details", "checkers"
# Seit 3.45.0 (Skript-Version 2): HANA erweitert und Tabellen des ABAP-Systems.
Q_CERTIFICATES, Q_SECURITY, Q_BACKUP_SIZES = "certificates", "security", "backup_sizes"
Q_JOBS, Q_JOB_FAILURES, Q_DUMPS, Q_UPDATES = "jobs", "job_failures", "shortdumps", "updates"
Q_TRFC, Q_QRFC, Q_IDOCS = "trfc", "qrfc", "idocs"
# Seit 3.67.0 (Skript-Version 3): Belegung von Data und Log (SYS.M_DISKS).
Q_DISKS = "disks"
# Skript-Version 4: Komponenten des ABAP-Systems (CVERS).
Q_SOFTWARE = "software"
EXTRA_QUERIES = {
    Q_CERTIFICATES: 6,
    Q_SECURITY: 3,
    Q_BACKUP_SIZES: 4,
    Q_JOBS: 3,
    Q_JOB_FAILURES: 5,
    Q_DUMPS: 3,
    Q_UPDATES: 3,
    Q_TRFC: 4,
    Q_QRFC: 6,
    Q_IDOCS: 5,
    Q_DISKS: 5,
    Q_SOFTWARE: 3,
}
"""Abfragen, deren Zeilen das Portal als Ganzes je Datenbank speichert (Spalte ``extra``)."""
QUERIES = {
    Q_IDENTITY: 5,
    Q_DATABASES: 2,
    Q_REPLICATION: 2,
    Q_BLOCKED: 1,
    Q_LOCKS: 1,
    Q_BACKUPS: 3,
    Q_ALERTS: 6,
    Q_SERVICES: 4,
    Q_LICENSE: 5,
    Q_BACKUP_SUCCESS: 2,
    Q_REPLICATION_DETAILS: 5,
    Q_CHECKERS: 2,
    **EXTRA_QUERIES,
}
"""Abfrage und Zahl ihrer Spalten."""
QUERY_TITLES = {
    Q_IDENTITY: "Verbindung",
    Q_DATABASES: "DB aktiv",
    Q_REPLICATION: "Replikation",
    Q_BLOCKED: "Blockierte Transaktionen",
    Q_LOCKS: "Tabellensperren",
    Q_BACKUPS: "Backups",
    Q_ALERTS: "Meldungen",
    Q_SERVICES: "Dienste",
    Q_LICENSE: "Lizenz",
    Q_BACKUP_SUCCESS: "Alter der Backups",
    Q_REPLICATION_DETAILS: "Replikation im Detail",
    Q_CHECKERS: "Prüfer des Statistikdienstes",
    Q_CERTIFICATES: "Zertifikate der HANA",
    Q_SECURITY: "Sicherheitsstand",
    Q_BACKUP_SIZES: "Dauer und Größe der Backups",
    Q_JOBS: "Jobs des Tages",
    Q_JOB_FAILURES: "Abgebrochene Jobs",
    Q_DUMPS: "Kurzdumps",
    Q_UPDATES: "Verbuchung",
    Q_TRFC: "tRFC",
    Q_QRFC: "qRFC",
    Q_IDOCS: "IDocs mit Fehler",
    Q_DISKS: "Data und Log",
    Q_SOFTWARE: "Softwarestand",
}
MAX_BYTES = 2 * 1024 * 1024
MAX_DATABASES = 200
MAX_ROWS = 500
MAX_FIELD = 2000
MAX_ERROR = 200
_SID = re.compile(r"[A-Z][A-Z0-9]{2}")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class ReportError(ValueError):
    """Der Bericht passt nicht; der Text nennt das Feld."""


@dataclass(frozen=True)
class DatabaseReport:
    label: str
    sid: str
    kind: str
    method: str
    rows: dict[str, tuple[tuple[str, ...], ...]]
    """Abfragen, die gelangen."""
    errors: dict[str, str]
    """Abfragen, die scheiterten, mit dem Fehlertext des Skripts."""

    @property
    def reachable(self) -> bool:
        return Q_IDENTITY in self.rows


@dataclass(frozen=True)
class Report:
    collector: str
    script_version: str
    databases: tuple[DatabaseReport, ...]


def _text(value: object, limit: int) -> str:
    return _CONTROL.sub(" ", value)[:limit] if isinstance(value, str) else ""


def _rows(raw: object, columns: int, where: str) -> tuple[tuple[str, ...], ...]:
    if not isinstance(raw, list) or len(raw) > MAX_ROWS:
        raise ReportError(f"{where}: Liste mit höchstens {MAX_ROWS} Zeilen erwartet")
    rows = []
    for row in raw:
        if not isinstance(row, list) or len(row) != columns:
            raise ReportError(f"{where}: jede Zeile braucht {columns} Werte")
        if not all(isinstance(value, str) for value in row):
            raise ReportError(f"{where}: Werte müssen Text sein")
        rows.append(tuple(_text(value, MAX_FIELD) for value in row))
    return tuple(rows)


def _database(raw: object, position: int) -> DatabaseReport:
    where = f"databases[{position}]"
    if not isinstance(raw, dict):
        raise ReportError(f"{where}: Objekt erwartet")
    label = raw.get("label")
    if not isinstance(label, str) or not _LABEL.fullmatch(label):
        raise ReportError(f"{where}.label: Name aus Buchstaben, Ziffern, . _ - (bis 64)")
    sid = raw.get("sid")
    if not isinstance(sid, str) or not _SID.fullmatch(sid):
        raise ReportError(f"{where}.sid: drei Zeichen, zuerst ein Buchstabe, groß")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ReportError(f"{where}.kind: system oder tenant")
    queries = raw.get("queries")
    if not isinstance(queries, dict):
        raise ReportError(f"{where}.queries: Objekt erwartet")
    rows: dict[str, tuple[tuple[str, ...], ...]] = {}
    errors: dict[str, str] = {}
    for name, result in queries.items():
        if name not in QUERIES:
            # Ein neueres Skript darf mehr liefern, als dieses Portal kennt.
            continue
        if not isinstance(result, dict):
            raise ReportError(f"{where}.queries.{name}: Objekt erwartet")
        if "error" in result:
            errors[name] = _text(result["error"], MAX_ERROR) or "Fehler ohne Text"
        else:
            rows[name] = _rows(result.get("rows"), QUERIES[name], f"{where}.queries.{name}.rows")
    if Q_IDENTITY in rows and len(rows[Q_IDENTITY]) != 1:
        raise ReportError(f"{where}.queries.{Q_IDENTITY}.rows: genau eine Zeile erwartet")
    if Q_IDENTITY not in rows and Q_IDENTITY not in errors:
        raise ReportError(f"{where}.queries: {Q_IDENTITY} fehlt")
    return DatabaseReport(
        label=label,
        sid=sid,
        kind=kind,
        method=_text(raw.get("method"), 16),
        rows=rows,
        errors=errors,
    )


def parse_report(payload: object) -> Report:
    if not isinstance(payload, dict):
        raise ReportError("Objekt erwartet")
    try:
        collector = clean_collector(payload.get("collector"))
    except HeartbeatError as exc:
        raise ReportError(str(exc)) from exc
    raw = payload.get("databases")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_DATABASES:
        raise ReportError(f"databases: Liste mit 1 bis {MAX_DATABASES} Einträgen erwartet")
    databases = tuple(_database(item, position) for position, item in enumerate(raw))
    keys = [(item.sid, item.label.casefold()) for item in databases]
    if len(set(keys)) != len(keys):
        raise ReportError("databases: zwei Einträge mit derselben sid und demselben label")
    return Report(
        collector=collector,
        script_version=_text(payload.get("script_version"), 16),
        databases=databases,
    )

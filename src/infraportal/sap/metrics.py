"""Messwerte der Anwendung „SAP“ für Prometheus und Grafana (seit 3.45.0).

Die Bewertung rechnet das Portal (repository.py), nicht Prometheus: ``portal_sap_problem`` trägt
je Prüfung mit Befund die Stufe, daraus entstehen die Alarme. Die Zahlen daneben (Alter der
Backups, Sperren, Meldungen) sind für das Dashboard. Labels je Datenbank: ``sid``,
``datenbank`` (Name wie in der Übersicht), ``art`` (system, tenant) und ``sachgebiet`` des Systems.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from ..integrations.prometheus.exposition import Family
from .config import SapSettings
from .evaluate import SapDatabase
from .models import LEVEL_BAD, LEVEL_OK, LEVEL_STALE, LEVEL_WARN, SapSystem
from .report import Q_DUMPS, Q_IDOCS, Q_JOBS, Q_TRFC, Q_UPDATES

LEVEL_VALUES = {LEVEL_OK: 0, LEVEL_WARN: 1, LEVEL_BAD: 2, LEVEL_STALE: 3}
"""Zahl der Stufe in ``portal_sap_database_level``; „ohne Wertung“ zählt wie in Ordnung."""


def _labels(system: SapSystem, database: SapDatabase) -> dict[str, str]:
    return {
        "sid": system.sid,
        "datenbank": database.label,
        "art": database.kind,
        "sachgebiet": system.team,
    }


def sap_families(systems: Sequence[SapSystem], rules: SapSettings, now: datetime) -> list[Family]:
    level = Family(
        "portal_sap_database_level",
        "Stufe je HANA-Datenbank: 0 in Ordnung, 1 Warnung, 2 Fehler, 3 veraltet (kein Bericht)",
    )
    problem = Family(
        "portal_sap_problem",
        "Prüfung einer HANA-Datenbank mit Befund; check = Abfrage, title = Prüfung, level = warn"
        " oder bad. Nur bei aktuellem Bericht",
    )
    stale = Family(
        "portal_sap_database_stale",
        "1 = von der Datenbank kam seit drei Intervallen kein Bericht",
    )
    age = Family("portal_sap_report_age_seconds", "Alter des letzten Berichts je Datenbank")
    backup = Family(
        "portal_sap_backup_age_seconds",
        "Alter des letzten erfolgreichen Backups je Art (data, log)",
    )
    blocked = Family("portal_sap_blocked_transactions", "Blockierte Transaktionen über 60 Sekunden")
    locks = Family("portal_sap_table_locks", "Tabellensperren über 60 Sekunden")
    alerts = Family(
        "portal_sap_alerts", "Offene Meldungen der Datenbank je Bewertung (1 bis 5, System-DB)"
    )
    certificate = Family(
        "portal_sap_certificate_expiry_seconds",
        "Restlaufzeit je eigenem Zertifikat der HANA; negativ = abgelaufen (Skript-Version 2)",
    )
    size = Family("portal_sap_backup_size_bytes", "Größe des jüngsten vollständigen Daten-Backups")
    duration = Family(
        "portal_sap_backup_duration_seconds", "Dauer des jüngsten vollständigen Daten-Backups"
    )
    jobs = Family(
        "portal_sap_jobs",
        "Jobs des ABAP-Systems je Mandant und Status (TBTCO): heute beendet oder abgebrochen,"
        " dazu gerade aktive und bereite",
    )
    abap = Family(
        "portal_sap_abap_entries",
        "Einträge im ABAP-System, eintrag = shortdumps (heute), updates_old (Verbuchung älter als"
        " eine Stunde), trfc (hängend), idoc_errors (sieben Tage)",
    )
    disk_used = Family(
        "portal_sap_disk_used_ratio",
        "Belegung des Dateisystems für Data und Log (0 bis 1), usage = DATA oder LOG (seit 3.67.0)",
    )
    disk_days = Family(
        "portal_sap_disk_forecast_days",
        "Tage, bis Data oder Log bei gleichem Wachstum voll sind; nur mit Prognose (seit 3.67.0)",
    )
    for system in systems:
        for database in system.databases:
            labels = _labels(system, database)
            for disk in database.disks:
                where = {**labels, "usage": disk.usage, "path": disk.path}
                disk_used.add(round(disk.used / disk.total, 4), **where)
                if disk.forecast.days is not None:
                    disk_days.add(
                        disk.forecast.days,
                        **where,
                        uncertain=str(disk.forecast.uncertain).lower(),
                    )
            is_stale = database.stale(now, rules)
            current = database.level(now, rules)
            level.add(LEVEL_VALUES.get(current, 0), **labels)
            stale.add(int(is_stale), **labels)
            age.add(max(0, int((now - database.reported_at).total_seconds())), **labels)
            if not is_stale:
                for check in database.problems(now, rules):
                    problem.add(1, **labels, check=check.key, title=check.title, level=check.level)
            if database.blocked is not None:
                blocked.add(database.blocked, **labels)
            if database.locks is not None:
                locks.add(database.locks, **labels)
            for kind, wanted in (("data", "is_data"), ("log", "is_log")):
                newest = max(
                    (
                        b.last_success_at
                        for b in database.backups
                        if getattr(b, wanted) and b.last_success_at
                    ),
                    default=None,
                )
                if newest is not None:
                    backup.add(max(0, int((now - newest).total_seconds())), **labels, type=kind)
            if database.reachable and database.kind == "system":
                counts: dict[int, int] = {}
                for item in database.alerts:
                    counts[item.rating] = counts.get(item.rating, 0) + 1
                for rating in range(1, 6):
                    alerts.add(counts.get(rating, 0), **labels, rating=rating)
            _extra(database, labels, now, rules, certificate, size, duration, jobs, abap)
    return [
        level,
        problem,
        stale,
        age,
        backup,
        blocked,
        locks,
        alerts,
        certificate,
        size,
        duration,
        jobs,
        abap,
        disk_used,
        disk_days,
    ]


def _extra(
    database: SapDatabase,
    labels: dict[str, str],
    now: datetime,
    rules: SapSettings,
    certificate: Family,
    size: Family,
    duration: Family,
    jobs: Family,
    abap: Family,
) -> None:
    """Werte der Abfragen seit Skript-Version 2; fehlt eine Abfrage, fehlt ihre Reihe."""
    for item in database.certificates:
        if item.valid_until is not None:
            certificate.add(
                int((item.valid_until - now).total_seconds()),
                **labels,
                pse=item.pse,
                subject=item.subject,
            )
    latest = next((b for b in database.backup_sizes if b.size is not None), None)
    if latest is not None:
        size.add(latest.size or 0, **labels)
        if latest.seconds is not None:
            duration.add(latest.seconds, **labels)
    for client, status, count in database.rows(Q_JOBS):
        jobs.add(_int(count), **labels, mandant=client, status=status)
    today = now.strftime("%Y%m%d")
    counts: dict[tuple[str, str], int] = {}

    def bump(kind: str, client: str, value: int) -> None:
        counts[(kind, client)] = counts.get((kind, client), 0) + value

    if Q_DUMPS in database.extra:
        for client, day, count in database.rows(Q_DUMPS):
            bump("shortdumps", client, _int(count) if day == today else 0)
    for client, _count, old in database.rows(Q_UPDATES):
        bump("updates_old", client, _int(old))
    for _dest, _state, count, _oldest in database.rows(Q_TRFC):
        bump("trfc", "", _int(count))
    wrong = set(rules.idoc_error_status)
    if Q_IDOCS in database.extra:
        for client, _direct, status, _type, count in database.rows(Q_IDOCS):
            bump("idoc_errors", client, _int(count) if status.zfill(2) in wrong else 0)
    for (kind, client), value in sorted(counts.items()):
        # tRFC kennt keinen Mandanten: dort fehlt das Label.
        abap.add(value, **labels, eintrag=kind, **({"mandant": client} if client else {}))


def _int(text: str) -> int:
    try:
        return int(str(text).strip())
    except ValueError:
        return 0

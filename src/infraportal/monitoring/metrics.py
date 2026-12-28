"""Messwerte des Portals im Textformat von Prometheus (seit 3.0.0).

Prometheus fragt sie unter ``/api/v1/monitoring/metrics`` ab. Sie kommen aus denselben
Auswertungen wie die Liste der Server und die Monitoring-API: Prüfungen, Laufwerke samt Prognose,
Patch-Stand, Zertifikatsinventar und Überwachung der Adressen. Die Alarmregeln dazu erzeugt
``rules.py``. Jede Reihe trägt die Labels, die eine Regel und eine Meldung brauchen.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from .. import __version__
from ..audit import lost_entries
from ..integrations.prometheus.exposition import Family, render
from ..lists import label_list
from ..systems.checks import SUPPORT_ENDED, SUPPORT_ENDING
from ..systems.models import INVENTORY_AUTO, INVENTORY_NONE

CHECK_SERVICE = "service"
CHECK_CERT_EXPIRED = "cert_expired"
CHECK_CERT_EXPIRING = "cert_expiring"
CHECK_DEFENDER_REALTIME = "defender_realtime"
CHECK_DEFENDER = "defender"
CHECK_TASK = "task"
CHECK_RESTART = "restart"
CHECK_SUPPORT = "support"
# Seit 3.72.0: Laufzeiten (PHP, Java, .NET), systems/runtime_checks.py.
CHECK_RUNTIME_ENDED = "runtime_ended"
CHECK_RUNTIME_ENDING = "runtime_ending"
DEFENDER_REALTIME_TEXT = "Echtzeitschutz aus"
"""Grund aus ``systems.checks.defender_problems``, der als kritisch gilt."""
STALE_DAYS = 7
"""Wie die Monitoring-API (``systems/api.py``): ab so vielen Tagen ohne Meldung veraltet."""


@dataclass(frozen=True)
class CertificateDue:
    """Ein Zertifikat des Inventars in einer Stufe der Benachrichtigung."""

    id: int
    name: str
    days_left: int
    """Tage bis zum Ablauf; negativ = abgelaufen. Die Stufe ist bewusst kein Label (3.0.3)."""
    system: str = ""
    team: str = ""
    """Sachgebiet des Zertifikats (seit 3.44.0), als Label ``sachgebiet``."""
    tenants: tuple[str, ...] = ()
    """Mandanten des Zertifikats (seit 3.44.0), als Label ``mandanten``."""
    renewal: str = ""
    """Erneuerung (seit 3.68.0): ACME, ADCS, manuell oder leer."""


@dataclass(frozen=True)
class EndpointVerdict:
    """Urteil der Überwachung einer Adresse: passt oder nicht (nur mit Urteil)."""

    endpoint: str
    mismatch: bool
    result: str
    """ok, other (anderes Inventar-Zertifikat) oder unknown (nicht im Inventar)."""
    served: str = ""
    team: str = ""
    """Sachgebiet der Adresse (seit 3.45.0), vom zugeordneten bzw. ausgelieferten Zertifikat."""
    judged: bool = True
    """False: Adresse ohne Urteil (nicht erreichbar, pausiert); zählt nur für ihr Sachgebiet."""


def system_families(view: object, now: datetime) -> list[Family]:
    """Reihen je Server aus der Auswertung der Liste (``systems.web.common.ListView``)."""
    info = Family("portal_system_info", "Server im Portal; 1 je Server")
    stale = Family("portal_system_report_stale", "1 = seit 7 Tagen keine Meldung oder Abfrage")
    failed = Family("portal_system_inventory_failed", "1 = die Abfrage durch das Portal scheitert")
    finding = Family("portal_system_finding", "Befund einer Prüfung je Server; 1 = schlägt an")
    free = Family("portal_system_disk_free_ratio", "Freier Anteil je Laufwerk (0 bis 1)")
    forecast = Family("portal_system_disk_forecast_days", "Tage, bis das Laufwerk voll ist")
    task = Family(
        "portal_system_task_failed",
        "Fehlgeschlagene geplante Aufgabe; Wert = letzte Ausführung (Unixzeit), 1 = unbekannt",
    )
    patch = Family("portal_system_patch_missing", "1 = der letzte Patchday fehlt")
    reboot = Family("portal_system_reboot_pending", "1 = ein Neustart steht aus")
    # Seit 3.4.0: Angaben für die Tabellen der Grafana-Dashboards. Zeitpunkte und Größen sind
    # Werte, keine Labels; Texte stehen als Labels an Reihen mit dem Wert 1.
    boot = Family("portal_system_boot_timestamp_seconds", "Letzter Start des Servers (Unixzeit)")
    reported = Family(
        "portal_system_last_report_timestamp_seconds",
        "Letzte volle Abfrage oder Meldung des Servers (Unixzeit)",
    )
    support = Family(
        "portal_system_support_end_timestamp_seconds",
        "Letzter Patchday des Betriebssystems (Unixzeit), soweit bekannt",
    )
    size = Family("portal_system_disk_size_bytes", "Größe je Laufwerk in Byte")
    free_bytes = Family("portal_system_disk_free_bytes", "Frei je Laufwerk in Byte")
    growth = Family(
        "portal_system_disk_growth_bytes_per_day",
        "Wachstum der Belegung je Laufwerk in Byte je Tag",
    )
    folder_size = Family("portal_system_folder_size_bytes", "Größe eines Ordners in Byte")
    folder_files = Family("portal_system_folder_files", "Zahl der Dateien eines Ordners")
    folder_complete = Family(
        "portal_system_folder_complete", "1 = vollständig gezählt, 0 = Mindestwert"
    )
    service = Family(
        "portal_system_service_stopped", "Dienst mit Start „automatisch“, der steht; 1 je Dienst"
    )
    restart = Family(
        "portal_system_restart_timestamp_seconds",
        "Zeitpunkt des jüngsten unerwarteten Neustarts (Ereignis 41/6008), der nicht als geklärt"
        " markiert ist; ohne Reihe gibt es keinen",
    )

    systems = getattr(view, "systems", [])
    health = getattr(view, "health", {})
    findings = getattr(view, "findings", {})
    failed_ids = getattr(view, "failed_ids", set())
    missing_ids = getattr(view, "missing_ids", set())
    tags = getattr(view, "tags", {})
    for system in systems:
        # Seit 3.44.0 mit Sachgebiet und Mandanten des Servers: daran filtern Abonnements.
        tag = tags.get(system.id)
        base = {
            "server": system.name,
            "server_id": system.id,
            "sachgebiet": tag.team if tag else "",
            "mandanten": label_list(tag.tenants) if tag else "",
        }
        system_health = health.get(system.id)
        patch_state = getattr(getattr(system_health, "patch", None), "title", "")
        info.add(
            1,
            os_family=system.os_family,
            inventory=system.inventory,
            # Seit 3.4.0, für die Tabelle der Server in Grafana.
            os=getattr(system, "os_label", "") if system.has_report else "",
            build=getattr(system, "build_label", ""),
            last_update=getattr(system, "last_update", ""),
            patch=patch_state,
            **base,
        )
        if system.inventory == INVENTORY_NONE:
            # Auf „keine“ prüft niemand (seit 3.1.0): Der gespeicherte Stand altert nur noch,
            # und ein Alarm daraus ginge nie wieder weg.
            continue
        age_days = (now - system.last_report_at).days if system.has_report else None
        stale.add(int(age_days is not None and age_days >= STALE_DAYS), **base)
        if system.has_report:
            reported.add(int(system.last_report_at.timestamp()), **base)
        last_boot = getattr(system, "last_boot", None)
        if last_boot is not None:
            boot.add(int(last_boot.timestamp()), **base)
        for folder in getattr(system, "folders", ()):
            if not folder.exists:
                continue
            where = {"path": folder.path, **base}
            folder_size.add(folder.size_bytes, **where)
            folder_files.add(folder.file_count, **where)
            folder_complete.add(int(bool(folder.complete)), **where)
        # Nur „automatisch“ fragt das Portal ab; ein altes Ergebnis aus der Zeit davor zählt nicht.
        failed.add(int(system.inventory == INVENTORY_AUTO and system.id in failed_ids), **base)
        patch.add(int(system.id in missing_ids), **base)
        reboot.add(int(bool(system.reboot_pending)), **base)
        for disk in system.disks:
            if disk.size_bytes > 0:
                free.add(round(disk.free_bytes / disk.size_bytes, 4), disk=disk.name, **base)
                size.add(disk.size_bytes, disk=disk.name, **base)
                free_bytes.add(disk.free_bytes, disk=disk.name, **base)
        if system_health is not None:
            for disk_name, item in system_health.forecasts.items():
                rate = getattr(item, "growth_per_day", None)
                if rate is not None:
                    growth.add(round(rate), disk=disk_name, **base)
                if item.days is not None:
                    forecast.add(
                        item.days,
                        disk=disk_name,
                        uncertain=str(bool(item.uncertain)).lower(),
                        **base,
                    )
        found = findings.get(system.id)
        if found is None:
            continue
        for check, hit in _checks(found, now):
            if hit:
                finding.add(1, check=check, **base)
        for stopped in getattr(found, "stopped_services", ()):
            name = getattr(stopped, "name", None)
            if name:
                service.add(1, service=name, **base)
        ends = getattr(getattr(found, "support", None), "ends", None)
        if ends is not None:
            moment = datetime(ends.year, ends.month, ends.day, tzinfo=now.tzinfo)
            support.add(int(moment.timestamp()), **base)
        # Seit 3.1.0 je Aufgabe eine Reihe, damit der Alarm sie nennt und einzeln entwarnt. Der
        # Zeitpunkt ist der Wert, kein Label: Sonst wäre jeder neue Fehllauf ein neuer Alarm.
        # Seit 3.63.0: Der Alarm nennt, wann es geschah, statt wann die Überwachung es bemerkte.
        moments = [e.occurred_at for e in getattr(found, "restarts", ())]
        if moments:
            restart.add(int(max(moments).timestamp()), **base)
        for item in getattr(found, "failed_tasks", ()):
            last_run = getattr(item, "last_run", None)
            task.add(
                int(last_run.timestamp()) if last_run else 1,
                task=item.path,
                result=item.result_hex,
                result_text=item.result_title,
                **base,
            )
    return [
        info,
        stale,
        failed,
        finding,
        task,
        free,
        forecast,
        patch,
        reboot,
        boot,
        reported,
        support,
        size,
        free_bytes,
        growth,
        folder_size,
        folder_files,
        folder_complete,
        service,
        restart,
    ]


def _checks(found: object, now: datetime) -> list[tuple[str, bool]]:
    certificates = getattr(found, "expiring_certificates", ())
    expired = [c for c in certificates if c.not_after is not None and c.not_after <= now]
    problems = tuple(getattr(found, "defender_problems", ()))
    support_state = getattr(found, "support_state", "")
    return [
        (CHECK_SERVICE, bool(getattr(found, "stopped_services", ()))),
        (CHECK_CERT_EXPIRED, bool(expired)),
        (CHECK_CERT_EXPIRING, len(certificates) > len(expired)),
        (CHECK_DEFENDER_REALTIME, DEFENDER_REALTIME_TEXT in problems),
        (CHECK_DEFENDER, any(p != DEFENDER_REALTIME_TEXT for p in problems)),
        (CHECK_TASK, bool(getattr(found, "failed_tasks", ()))),
        (CHECK_RESTART, bool(getattr(found, "restarts", ()))),
        (CHECK_SUPPORT, support_state in (SUPPORT_ENDED, SUPPORT_ENDING)),
        (CHECK_RUNTIME_ENDED, bool(getattr(found, "runtime_ended", False))),
        (CHECK_RUNTIME_ENDING, bool(getattr(found, "runtime_ending", False))),
    ]


def certificate_family(items: Sequence[CertificateDue]) -> Family:
    due = Family(
        "portal_certificate_due",
        "Tage bis zum Ablauf je Zertifikat in einer Stufe; negativ = abgelaufen",
    )
    for item in items:
        due.add(
            item.days_left,
            certificate=item.name,
            certificate_id=item.id,
            system=item.system,
            sachgebiet=item.team,
            mandanten=label_list(item.tenants),
        )
    return due


def renewal_family(items: Sequence[CertificateDue]) -> Family:
    """Seit 3.68.0: Zertifikate mit automatischer Erneuerung, die kurz vor Ablauf noch stehen."""
    missing = Family(
        "portal_certificate_renewal_missing",
        "Automatische Erneuerung (ACME, ADCS) ausgeblieben: Tage bis zum Ablauf",
    )
    for item in items:
        missing.add(
            item.days_left,
            certificate=item.name,
            certificate_id=item.id,
            erneuerung=item.renewal,
            system=item.system,
            sachgebiet=item.team,
            mandanten=label_list(item.tenants),
        )
    return missing


def endpoint_family(items: Sequence[EndpointVerdict]) -> Family:
    # Nur ``endpoint`` als Label: Die Regel liest den letzten Wert über ``last_over_time``, damit
    # eine Adresse ohne Urteil (nicht erreichbar, pausiert) keine falsche Entwarnung auslöst.
    # Ein Label mit dem Ergebnis ließe beim Wechsel die alte Reihe tagelang weiter anschlagen.
    mismatch = Family(
        "portal_endpoint_certificate_mismatch",
        "Überwachte Adresse liefert ein anderes oder unbekanntes Zertifikat; 1 = ja",
    )
    for item in items:
        if item.judged:
            mismatch.add(int(item.mismatch), endpoint=item.endpoint)
    return mismatch


def endpoint_team_family(items: Sequence[EndpointVerdict]) -> Family:
    """Sachgebiet je überwachter Adresse (seit 3.45.0), auch ohne Urteil.

    Eigene Reihe statt eines Labels an ``portal_endpoint_certificate_mismatch``: Die Regel
    verbindet beide, so bleibt die Reihe mit ``last_over_time`` beim Wechsel des Sachgebiets
    dieselbe und schlägt nicht tagelang doppelt an.
    """
    team = Family(
        "portal_endpoint_team",
        "Sachgebiet einer überwachten Adresse; 1 je Adresse mit Sachgebiet",
    )
    for item in items:
        if item.team:
            team.add(1, endpoint=item.endpoint, sachgebiet=item.team)
    return team


def certificate_inventory_family(rows: Sequence[object]) -> Family:
    """Alle aktiven Zertifikate des Inventars mit ihrem Ablauf (seit 3.4.0, für Grafana).

    ``rows`` sind die Zeilen der Lese-API (``CertificateItem``): dieselbe Auswahl, also ohne
    archivierte und ohne solche mit ausgenommenem Status.
    """
    expiry = Family(
        "portal_certificate_expiry_timestamp_seconds",
        "Ablauf je Zertifikat des Inventars (Unixzeit)",
    )
    for row in rows:
        expiry.add(
            int(row.not_after.timestamp()),  # type: ignore[attr-defined]
            certificate=row.name,  # type: ignore[attr-defined]
            certificate_id=row.id,  # type: ignore[attr-defined]
            status=getattr(row, "status", ""),
            team=getattr(row, "team", ""),
            systems=getattr(row, "systems", ""),
            ticket=getattr(row, "ticket_id", None) or "",
        )
    return expiry


def endpoint_state_families(rows: Sequence[object]) -> list[Family]:
    """Zustand jeder überwachten Adresse (seit 3.4.0, für Grafana).

    Der Status ist hier ein Label: Diese Reihen sind für Tabellen und Zählungen gedacht, nicht
    für Alarme (dafür bleibt ``portal_endpoint_certificate_mismatch`` mit festem Label).
    """
    info = Family("portal_endpoint_info", "Überwachte Adresse mit ihrem Status; 1 je Adresse")
    served = Family(
        "portal_endpoint_served_expiry_timestamp_seconds",
        "Ablauf des ausgelieferten Zertifikats (Unixzeit)",
    )
    checked = Family(
        "portal_endpoint_last_check_timestamp_seconds", "Letzte Prüfung der Adresse (Unixzeit)"
    )
    for row in rows:
        endpoint = f"{row.host}:{row.port}"  # type: ignore[attr-defined]
        info.add(
            1,
            endpoint=endpoint,
            status=getattr(row, "status", ""),
            origin=getattr(row, "origin", ""),
        )
        not_after = getattr(row, "served_not_after", None)
        if not_after is not None:
            served.add(int(not_after.timestamp()), endpoint=endpoint)
        last_check = getattr(row, "last_check_at", None)
        if last_check is not None:
            checked.add(int(last_check.timestamp()), endpoint=endpoint)
    return [info, served, checked]


def software_update_family(rows: Sequence[object]) -> Family:
    """Server mit einer älteren Version als der verfügbaren (seit 3.4.0, für Grafana)."""
    update = Family(
        "portal_software_update_available",
        "Auf dem Server ist eine ältere Version installiert als verfügbar; 1 je Fund",
    )
    for row in rows:
        update.add(
            1,
            server=row.system,  # type: ignore[attr-defined]
            server_id=row.system_id,  # type: ignore[attr-defined]
            product=row.product,  # type: ignore[attr-defined]
            installed=row.installed,  # type: ignore[attr-defined]
            available=row.available,  # type: ignore[attr-defined]
        )
    return update


VULNERABILITY_SEVERITIES = {4: "critical", 3: "high", 2: "medium", 1: "low"}


@dataclass(frozen=True)
class VulnerabilityRows:
    """Stand der Anwendung „Schwachstellen“ für die Messwerte (seit 3.6.0)."""

    open: Sequence[object]
    """Offene Funde (``vulnerabilities.repository.Finding``)."""
    fixed: Sequence[object]
    last_success: datetime | None
    limit: int
    """So viele Funde höchstens als einzelne Reihe (0 = keine einzelnen Reihen)."""
    fetch_since: datetime | None = None
    """Seit wann kein Abruf gelang (seit 3.8.0): der letzte Erfolg, ohne Erfolg der erste
    Versuch. None, wenn der Abruf nicht eingerichtet ist oder noch nie lief: kein Alarm."""
    changes: Mapping[int, tuple[int, int]] = field(default_factory=dict)
    """Heute je Schweregrad (neu, geschlossen) aus den Abrufen des Tages (seit 3.7.0)."""


def vulnerability_families(rows: VulnerabilityRows, now: datetime) -> list[Family]:
    """Schwachstellen je Server und je Fund (seit 3.6.0), für Grafana und spätere Alarme.

    Die Zählungen sind vollständig. Einzelne Funde gibt es nur bis zur Grenze, die dringendsten
    zuerst: Jede Reihe kostet Prometheus Speicher, und eine Tabelle mit zehntausenden Zeilen
    liest niemand.
    """
    count = Family(
        "portal_system_vulnerabilities",
        "Offene Schwachstellen je Server, Schweregrad und Behebung (auto, manual); jeder Fund"
        " zählt einzeln",
    )
    overdue = Family(
        "portal_system_vulnerabilities_overdue",
        "Offene Schwachstellen je Server nach Ablauf der Frist",
    )
    fixed = Family(
        "portal_vulnerabilities_fixed",
        "Behobene Schwachstellen im aufbewahrten Zeitraum je Schweregrad und Behebung",
    )
    due = Family(
        "portal_vulnerability_due_timestamp_seconds",
        "Frist eines offenen Fundes als Unixzeit; eine Reihe je Fund bis zur eingestellten Grenze",
    )
    done = Family(
        "portal_vulnerability_fixed_timestamp_seconds",
        "Zeitpunkt, zu dem ein Fund behoben war; eine Reihe je Fund bis zur eingestellten Grenze",
    )
    listed = Family(
        "portal_vulnerabilities_listed",
        "Funde mit eigener Reihe je Zustand; kleiner als die Zählung, wenn die Grenze greift",
    )
    today = Family(
        "portal_vulnerabilities_today",
        "Funde des laufenden Tages je Schweregrad: new (ein Abruf hat sie neu gebracht), closed"
        " (ein Abruf führt sie nicht mehr als offen), unchanged (offen und nicht neu)",
    )
    age = Family(
        "portal_vulnerabilities_fetch_age_seconds",
        "Sekunden seit dem letzten erfolgreichen Abruf (ohne Erfolg: seit dem ersten Versuch);"
        " nur wenn der Abruf eingerichtet ist",
    )
    if rows.fetch_since is not None:
        age.add(max(int((now - rows.fetch_since).total_seconds()), 0))
    success = Family(
        "portal_vulnerabilities_last_success_timestamp_seconds",
        "Letzter erfolgreicher Abruf aus dem Security Center als Unixzeit",
    )

    def remediation(item: object) -> str:
        return "auto" if item.automatic else "manual"  # type: ignore[attr-defined]

    def severity(item: object) -> str:
        level = item.severity  # type: ignore[attr-defined]
        return VULNERABILITY_SEVERITIES.get(level, str(level))

    def day(value: datetime | None) -> str:
        return value.strftime("%Y-%m-%d") if value else ""

    def labels(item: object) -> dict[str, object]:
        return {
            "server": item.host,  # type: ignore[attr-defined]
            "server_id": item.system_id or "",  # type: ignore[attr-defined]
            "host_id": item.host_id,  # type: ignore[attr-defined]
            "plugin_id": item.plugin_id,  # type: ignore[attr-defined]
            "plugin": item.plugin_name,  # type: ignore[attr-defined]
            "port": item.port,  # type: ignore[attr-defined]
            "protocol": item.protocol,  # type: ignore[attr-defined]
            "severity": severity(item),
            "remediation": remediation(item),
            "exploit": "1" if item.exploit else "0",  # type: ignore[attr-defined]
            "external": "1" if item.external else "0",  # type: ignore[attr-defined]
            "first_seen": day(item.first_seen),  # type: ignore[attr-defined]
        }

    counts: dict[tuple[str, object, str, str], int] = {}
    late: dict[tuple[str, object, str, str], int] = {}
    for item in rows.open:
        key = (item.host, item.system_id or "", severity(item), remediation(item))  # type: ignore[attr-defined]
        counts[key] = counts.get(key, 0) + 1
        if item.overdue(now):  # type: ignore[attr-defined]
            late[key] = late.get(key, 0) + 1
    for target, source in ((count, counts), (overdue, late)):
        for (server, server_id, level, kind), number in sorted(source.items(), key=str):
            target.add(number, server=server, server_id=server_id, severity=level, remediation=kind)

    fixed_counts: dict[tuple[str, str], int] = {}
    for item in rows.fixed:
        key2 = (severity(item), remediation(item))
        fixed_counts[key2] = fixed_counts.get(key2, 0) + 1
    for (level, kind), number in sorted(fixed_counts.items()):
        fixed.add(number, severity=level, remediation=kind)

    # Die dringendsten zuerst: höchster Schweregrad, dann früheste Frist.
    urgent = sorted(
        (item for item in rows.open if item.due is not None),  # type: ignore[attr-defined]
        key=lambda item: (-item.severity, item.due),  # type: ignore[attr-defined]
    )[: rows.limit]
    for item in urgent:
        due.add(int(item.due.timestamp()), **labels(item))  # type: ignore[attr-defined]
    recent = sorted(
        (item for item in rows.fixed if item.fixed_at is not None),  # type: ignore[attr-defined]
        key=lambda item: item.fixed_at,  # type: ignore[attr-defined]
        reverse=True,
    )[: rows.limit]
    for item in recent:
        done.add(int(item.fixed_at.timestamp()), **labels(item))  # type: ignore[attr-defined]
    open_by_level: dict[int, int] = {}
    for item in rows.open:
        level = item.severity  # type: ignore[attr-defined]
        open_by_level[level] = open_by_level.get(level, 0) + 1
    for level, name in VULNERABILITY_SEVERITIES.items():
        new, closed = rows.changes.get(level, (0, 0))
        today.add(new, severity=name, change="new")
        today.add(closed, severity=name, change="closed")
        today.add(max(open_by_level.get(level, 0) - new, 0), severity=name, change="unchanged")
    listed.add(len(urgent), state="open")
    listed.add(len(recent), state="fixed")
    if rows.last_success is not None:
        success.add(int(rows.last_success.timestamp()))
    return [count, overdue, fixed, due, done, listed, today, age, success]


@dataclass(frozen=True)
class ExternalRows:
    """Ergebnisse der Zulieferer (Modus „extern“, seit 3.10.0)."""

    results: Sequence[object]
    """``monitoring.external.ExternalResult``; veraltete sind schon ausgesiebt."""
    collectors: Sequence[object]
    tags: Mapping[int, object] = field(default_factory=dict)
    """Sachgebiet und Mandanten je Server (seit 3.44.0, ``systems.models.ServerTags``)."""


def external_probe_families(rows: ExternalRows) -> list[Family]:
    """Dieselben Angaben wie der Blackbox Exporter, für Server auf „extern“.

    Eigene Namen mit ``portal_`` davor: Die Reihen kommen aus dem Portal, nicht von einer Sonde.
    Die Labels sind dieselben, dazu ``collector``; die Regeln verbinden beide mit ``or``.
    """
    success = Family(
        "portal_probe_success",
        "Ergebnis einer Prüfung der Erreichbarkeit durch einen Zulieferer; 1 = erreichbar",
    )
    duration = Family(
        "portal_probe_duration_seconds", "Dauer der Prüfung durch den Zulieferer in Sekunden"
    )
    seen = Family(
        "portal_collector_last_seen_timestamp_seconds",
        "Letztes Lebenszeichen eines Zulieferers (Heartbeat-Lauf) als Unixzeit",
    )
    for item in rows.results:
        labels = {
            "server": item.server,  # type: ignore[attr-defined]
            "server_id": item.system_id,  # type: ignore[attr-defined]
            "check": item.check,  # type: ignore[attr-defined]
            "probe": item.probe,  # type: ignore[attr-defined]
            "collector": item.collector,  # type: ignore[attr-defined]
        }
        tag = rows.tags.get(item.system_id)  # type: ignore[attr-defined]
        if tag is not None and tag.team:  # type: ignore[attr-defined]
            labels["sachgebiet"] = tag.team  # type: ignore[attr-defined]
        if tag is not None and tag.tenants:  # type: ignore[attr-defined]
            labels["mandanten"] = label_list(tag.tenants)  # type: ignore[attr-defined]
        if item.parent:  # type: ignore[attr-defined]
            labels["parent"] = item.parent  # type: ignore[attr-defined]
        success.add(1 if item.success else 0, **labels)  # type: ignore[attr-defined]
        if item.duration is not None:  # type: ignore[attr-defined]
            duration.add(item.duration, **labels)  # type: ignore[attr-defined]
    for collector in rows.collectors:
        seen.add(
            int(collector.last_seen.timestamp()),  # type: ignore[attr-defined]
            collector=collector.name,  # type: ignore[attr-defined]
        )
    return [success, duration, seen]


def maintenance_family(servers: Sequence[str]) -> Family:
    """Server in Wartung (seit 3.11.0): Der Bericht in Grafana rechnet sie heraus."""
    family = Family("portal_maintenance", "Der Server ist gerade in Wartung; 1 je Server")
    for server in servers:
        family.add(1, server=server)
    return family


def build_info(base_url: str = "") -> Family:
    family = Family("portal_build_info", "Version des Portals")
    # Seit 3.4.0 mit der Adresse des Portals (BASE_URL): Die Dashboards bauen daraus ihre Links.
    family.add(1, version=__version__, base_url=base_url)
    return family


def audit_family() -> Family:
    """Seit 3.70.2: Protokolleinträge, die nicht geschrieben werden konnten.

    Die Hash-Kette zeigt einen nie geschriebenen Eintrag nicht als Lücke; dieser Zähler schon.
    """
    family = Family(
        "portal_audit_entries_lost",
        "Einträge des Änderungsprotokolls, die dieser Prozess seit dem Start nicht schreiben"
        " konnte",
    )
    family.add(lost_entries())
    return family


@dataclass(frozen=True)
class AdGroupWatch:
    """Eine beobachtete AD-Gruppe für die Messwerte (seit 3.25.0); ohne Personen."""

    domain: str
    group: str
    changes: int
    """Hinzugekommene und entfernte Mitglieder im Fenster der Warnung."""
    failed: bool
    """Die letzte Prüfung der Gruppe ist gescheitert."""
    members: int | None = None
    """Mitglieder beim letzten gelesenen Stand (seit 3.29.0); None vor dem Ausgangsstand."""
    team: str = ""
    """Sachgebiet der Gruppe (seit 3.45.0), als Label ``sachgebiet``."""
    last_change: datetime | None = None
    """Jüngste gezählte Änderung (seit 3.63.0); der Alarm nimmt sie als Zeitpunkt."""


def ad_group_families(rows: Sequence[AdGroupWatch]) -> list[Family]:
    changes = Family(
        "portal_ad_group_changes",
        "Hinzugekommene und entfernte Mitglieder einer beobachteten AD-Gruppe im Fenster der"
        " Warnung (ADWATCH_ALERT_HOURS)",
    )
    failed = Family(
        "portal_ad_group_check_failed",
        "1 = die letzte Prüfung der beobachteten AD-Gruppe ist gescheitert",
    )
    members = Family(
        "portal_ad_group_members",
        "Mitglieder einer beobachteten AD-Gruppe beim letzten gelesenen Stand",
    )
    latest = Family(
        "portal_ad_group_last_change_timestamp_seconds",
        "Jüngste Änderung einer beobachteten AD-Gruppe im Fenster der Warnung, die nicht als"
        " geklärt markiert ist (Unixzeit)",
    )
    for row in rows:
        labels = {"domain": row.domain, "group": row.group, "sachgebiet": row.team}
        changes.add(row.changes, **labels)
        if row.changes and row.last_change is not None:
            latest.add(int(row.last_change.timestamp()), domain=row.domain, group=row.group)
        failed.add(int(row.failed), **labels)
        if row.members is not None:
            members.add(row.members, **labels)
    return [changes, failed, members, latest]


@dataclass(frozen=True)
class MetricSources:
    """Woher die Messwerte kommen; was fehlt (Anwendung aus), liefert keine Reihen."""

    list_view: Callable[[], object] | None = None
    certificates_due: Callable[[datetime], Sequence[CertificateDue]] | None = None
    certificate_renewals: Callable[[datetime], Sequence[CertificateDue]] | None = None
    """Seit 3.68.0: Zertifikate mit ausgebliebener automatischer Erneuerung."""
    endpoints: Callable[[], Sequence[EndpointVerdict]] | None = None
    # Seit 3.4.0: Zeilen der Lese-API, für die Tabellen der Grafana-Dashboards.
    certificate_rows: Callable[[], Sequence[object]] | None = None
    monitor_rows: Callable[[], Sequence[object] | None] | None = None
    software_updates: Callable[[], Sequence[object]] | None = None
    vulnerabilities: Callable[[], VulnerabilityRows] | None = None
    ad_groups: Callable[[datetime], Sequence[AdGroupWatch]] | None = None
    """Seit 3.25.0: beobachtete AD-Gruppen; nur wenn der Wächter Änderungen melden soll."""
    maintenance: Callable[[datetime], Sequence[str]] | None = None
    external_probes: Callable[[], ExternalRows] | None = None
    """Seit 3.10.0: Ergebnisse der Zulieferer für Server auf „extern“."""
    """Seit 3.6.0: Stand der Anwendung „Schwachstellen“."""
    extra: tuple[Callable[[datetime], Sequence[Family]], ...] = ()
    """Seit 3.29.0: weitere Reihen, die eine Anwendung selbst zusammenstellt (Ticket-Übersicht,
    Reifegrad; siehe metrics_extra.py)."""
    base_url: str = ""
    """Adresse des Portals (BASE_URL) für die Links der Dashboards; leer, wenn nicht gesetzt."""


def collect(sources: MetricSources, now: datetime) -> str:
    families = [build_info(sources.base_url), audit_family()]
    if sources.list_view is not None:
        families.extend(system_families(sources.list_view(), now))
    if sources.certificates_due is not None:
        families.append(certificate_family(sources.certificates_due(now)))
    if sources.certificate_renewals is not None:
        families.append(renewal_family(sources.certificate_renewals(now)))
    if sources.endpoints is not None:
        verdicts = sources.endpoints()
        families.append(endpoint_family(verdicts))
        families.append(endpoint_team_family(verdicts))
    if sources.certificate_rows is not None:
        families.append(certificate_inventory_family(sources.certificate_rows()))
    if sources.monitor_rows is not None:
        rows = sources.monitor_rows()
        if rows is not None:
            families.extend(endpoint_state_families(rows))
    if sources.software_updates is not None:
        families.append(software_update_family(sources.software_updates()))
    if sources.maintenance is not None:
        families.append(maintenance_family(sources.maintenance(now)))
    if sources.external_probes is not None:
        families.extend(external_probe_families(sources.external_probes()))
    if sources.vulnerabilities is not None:
        families.extend(vulnerability_families(sources.vulnerabilities(), now))
    if sources.ad_groups is not None:
        families.extend(ad_group_families(sources.ad_groups(now)))
    for build in sources.extra:
        families.extend(build(now))
    return render(families)

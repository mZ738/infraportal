"""Schreiben der Meldungen: volle Meldung (``store_report``) und kurzer Lauf
(``store_state``), samt Verlauf der Software und Prüfungen.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from ...db import inserted_id, to_db_timestamp, utc_now
from ...hostnames import short_name
from ..load import store_load
from ..models import (
    CHANGE_ADDED,
    CHANGE_OS,
    CHANGE_REMOVED,
    CHANGE_VERSION,
    INVENTORY_EXTERN,
    Disk,
    Report,
    ReportResult,
    RestartEvent,
    ScheduledTask,
    Service,
    Software,
    StateReport,
    TaskRun,
)
from ._base import RepositoryBase
from .installed_runtimes import store_runtimes
from .systems import find_system_id, rename_system_row


def _runs_to_db(runs: tuple[TaskRun, ...] | None) -> str | None:
    if runs is None:
        return None
    return json.dumps([[to_db_timestamp(run.at), run.result] for run in runs])


def _write_disks(conn: sqlite3.Connection, system_id: int, disks: tuple[Disk, ...]) -> None:
    conn.execute("DELETE FROM system_disks WHERE system_id = ?", (system_id,))
    conn.executemany(
        "INSERT INTO system_disks (system_id, position, name, label, filesystem,"
        " size_bytes, free_bytes) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (system_id, position, d.name, d.label, d.filesystem, d.size_bytes, d.free_bytes)
            for position, d in enumerate(disks)
        ],
    )


def _write_services(
    conn: sqlite3.Connection, system_id: int, services: tuple[Service, ...]
) -> None:
    conn.execute("DELETE FROM system_services WHERE system_id = ?", (system_id,))
    conn.executemany(
        "INSERT INTO system_services (system_id, name, display_name, status, start_type,"
        " account, image_path, trigger_start) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                system_id,
                s.name,
                s.display_name,
                s.status,
                s.start_type,
                s.account,
                s.image_path,
                int(s.trigger_start),
            )
            for s in services
        ],
    )


def _write_tasks(
    conn: sqlite3.Connection, system_id: int, tasks: tuple[ScheduledTask, ...]
) -> None:
    conn.execute("DELETE FROM system_tasks WHERE system_id = ?", (system_id,))
    conn.executemany(
        "INSERT INTO system_tasks (system_id, path, enabled, state, last_run, last_result,"
        " next_run, missed_runs, account, runs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                system_id,
                t.path,
                int(t.enabled),
                t.state,
                to_db_timestamp(t.last_run) if t.last_run else None,
                t.last_result,
                to_db_timestamp(t.next_run) if t.next_run else None,
                t.missed_runs,
                t.account,
                _runs_to_db(t.runs),
            )
            for t in tasks
        ],
    )


def _write_events(
    conn: sqlite3.Connection, system_id: int, events: tuple[RestartEvent, ...]
) -> None:
    conn.execute("DELETE FROM system_events WHERE system_id = ?", (system_id,))
    conn.executemany(
        "INSERT INTO system_events (system_id, occurred_at, event_id, source) VALUES (?, ?, ?, ?)",
        [(system_id, to_db_timestamp(e.occurred_at), e.event_id, e.source) for e in events],
    )


def _software_changes(
    old: list[Software], new: tuple[Software, ...]
) -> list[tuple[str, str, str, str]]:
    """(Art, Name, alte Version, neue Version) je Unterschied, nach Name sortiert.

    Steht ein Name auf beiden Seiten mit genau einer Version, ist es ein Versionswechsel.
    Mehrere Versionen desselben Namens nebeneinander gelten als eigene Einträge.
    """
    before: dict[str, dict[str, Software]] = {}
    after: dict[str, dict[str, Software]] = {}
    for item in old:
        before.setdefault(item.name.casefold(), {})[item.version] = item
    for item in new:
        after.setdefault(item.name.casefold(), {})[item.version] = item
    changes: list[tuple[str, str, str, str]] = []
    for key in sorted(before.keys() | after.keys()):
        was, now = before.get(key, {}), after.get(key, {})
        gone = [v for v in was if v not in now]
        came = [v for v in now if v not in was]
        if len(gone) == 1 and len(came) == 1 and len(was) == 1 and len(now) == 1:
            changes.append((CHANGE_VERSION, now[came[0]].name, gone[0], came[0]))
            continue
        changes.extend((CHANGE_REMOVED, was[v].name, v, "") for v in sorted(gone))
        changes.extend((CHANGE_ADDED, now[v].name, "", v) for v in sorted(came))
    return changes


class ReportsMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Meldungen speichern."""

    # -- Schreiben --

    def store_report(
        self,
        report: Report,
        *,
        now: datetime | None = None,
        history_days: int | None = None,
        inventory: str = INVENTORY_EXTERN,
        system_id: int | None = None,
    ) -> ReportResult:
        """Speichert die Meldung; mit ``history_days`` fällt älterer Verlauf aller Systeme weg.

        Eine Meldung über die API macht das System „extern“. Die Abfrage durch das Portal
        (systems/inventory.py) übergibt ``inventory=auto`` und die Nummer des Systems.
        """
        moment = now or utc_now()
        stamp = to_db_timestamp(moment)
        boot = to_db_timestamp(report.last_boot) if report.last_boot else None
        with self._db.transaction() as conn:
            select = (
                "SELECT id, os_name, os_version, os_build, os_revision, report_count FROM systems"
            )
            found = system_id if system_id is not None else find_system_id(conn, report.name)
            if found is None and "." in report.name:
                # Ein älterer Eintrag mit dem Kurznamen desselben Rechners wird übernommen.
                short = short_name(report.name)
                legacy = [
                    r["id"]
                    for r in conn.execute("SELECT id, name FROM systems")
                    if "." not in r["name"] and r["name"].casefold() == short
                ]
                if len(legacy) == 1:
                    found = rename_system_row(conn, legacy[0], report.name)
            row = (
                conn.execute(select + " WHERE id = ?", (found,)).fetchone()
                if found is not None
                else None
            )
            changes: list[tuple[str, str, str, str]] = []
            if row is None:
                system_id = inserted_id(
                    conn.execute(
                        "INSERT INTO systems (name, fqdn, os_family, os_name, os_version, os_build,"
                        " last_boot, last_update, first_report_at, last_report_at, report_count,"
                        " inventory, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'report')",
                        (
                            report.name,
                            report.fqdn,
                            report.os_family,
                            report.os_name,
                            report.os_version,
                            report.os_build,
                            boot,
                            report.last_update,
                            stamp,
                            stamp,
                            inventory,
                        ),
                    )
                )
                created = True
            else:
                system_id = int(row["id"])
                # Ein System ohne Meldung (angelegt im Firewall-Management) bekommt hier seine
                # ersten Daten: kein Verlauf, und der Zeitpunkt zählt als erste Meldung.
                first = row["report_count"] == 0
                created = False
                # Die Revision (Patchstand) zählt erst, wenn sie schon einmal gemeldet war;
                # sonst brächte die erste Meldung nach 1.37.0 einen Eintrag ohne Änderung.
                revision = report.os_revision if row["os_revision"] else ""
                old_os = " ".join(
                    p
                    for p in (
                        row["os_name"],
                        row["os_version"],
                        row["os_build"],
                        row["os_revision"],
                    )
                    if p
                )
                new_os = " ".join(
                    p for p in (report.os_name, report.os_version, report.os_build, revision) if p
                )
                if old_os != new_os and not first:
                    changes.append((CHANGE_OS, "Betriebssystem", old_os, new_os))
                old_software = [
                    Software(r["name"], r["version"], r["publisher"], r["installed"])
                    for r in conn.execute(
                        "SELECT name, version, publisher, installed FROM system_software"
                        " WHERE system_id = ?",
                        (system_id,),
                    )
                ]
                if not first:
                    changes.extend(_software_changes(old_software, report.software))
                else:
                    conn.execute(
                        "UPDATE systems SET first_report_at = ? WHERE id = ?", (stamp, system_id)
                    )
                # Wer meldet, wird extern inventarisiert.
                conn.execute(
                    "UPDATE servers SET name = ? WHERE system_id = ?", (report.name, system_id)
                )
                conn.execute(
                    "UPDATE systems SET name = ?, fqdn = ?, os_family = ?, os_name = ?,"
                    " os_version = ?, os_build = ?, last_boot = ?, last_update = ?,"
                    " last_report_at = ?, report_count = report_count + 1, inventory = ?"
                    " WHERE id = ?",
                    (
                        report.name,
                        report.fqdn,
                        report.os_family,
                        report.os_name,
                        report.os_version,
                        report.os_build,
                        boot,
                        report.last_update,
                        stamp,
                        inventory,
                        system_id,
                    ),
                )
                conn.execute("DELETE FROM system_addresses WHERE system_id = ?", (system_id,))
                conn.execute("DELETE FROM system_software WHERE system_id = ?", (system_id,))
            conn.executemany(
                "INSERT INTO system_addresses (system_id, position, ip_address, prefix, network)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (system_id, position, a.ip, a.prefix, a.network)
                    for position, a in enumerate(report.addresses)
                ],
            )
            conn.executemany(
                "INSERT INTO system_software (system_id, name, version, publisher, installed,"
                " uninstall_key, upgrade_code) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        system_id,
                        s.name,
                        s.version,
                        s.publisher,
                        s.installed,
                        s.uninstall_key,
                        s.upgrade_code,
                    )
                    for s in report.software
                ],
            )
            hardware = report.hardware
            conn.execute(
                "UPDATE systems SET cpu_name = ?, cpu_cores = ?, cpu_logical = ?, memory_bytes = ?,"
                " os_display_version = ?, os_revision = ?, reboot_pending = ? WHERE id = ?",
                (
                    hardware.cpu_name,
                    hardware.cpu_cores,
                    hardware.cpu_logical,
                    hardware.memory_bytes,
                    report.os_display_version,
                    report.os_revision,
                    None if report.reboot_pending is None else int(report.reboot_pending),
                    system_id,
                ),
            )
            if report.os_build and report.os_revision:
                conn.execute(
                    "INSERT OR IGNORE INTO os_revisions (build, revision, first_seen)"
                    " VALUES (?, ?, ?)",
                    (report.os_build, report.os_revision, stamp),
                )
            conn.execute("DELETE FROM system_folders WHERE system_id = ?", (system_id,))
            conn.executemany(
                "INSERT INTO system_folders (system_id, position, path, present, size_bytes,"
                " file_count, complete, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        system_id,
                        position,
                        f.path,
                        int(f.exists),
                        f.size_bytes,
                        f.file_count,
                        int(f.complete),
                        f.reason,
                    )
                    for position, f in enumerate(report.folders)
                ],
            )
            store_load(conn, system_id, report.load, moment)
            _write_disks(conn, system_id, report.disks)
            conn.executemany(
                "INSERT INTO system_disk_samples (system_id, name, sampled_at, size_bytes,"
                " free_bytes) VALUES (?, ?, ?, ?, ?)",
                [(system_id, d.name, stamp, d.size_bytes, d.free_bytes) for d in report.disks],
            )
            _write_services(conn, system_id, report.services)
            conn.execute("DELETE FROM system_certificates WHERE system_id = ?", (system_id,))
            conn.executemany(
                "INSERT INTO system_certificates (system_id, store, fingerprint_sha256, subject,"
                " issuer, not_before, not_after, serial, friendly_name, private_key, dns_names,"
                " thumbprint, der) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        system_id,
                        c.store,
                        c.fingerprint_sha256,
                        c.subject,
                        c.issuer,
                        to_db_timestamp(c.not_before) if c.not_before else None,
                        to_db_timestamp(c.not_after) if c.not_after else None,
                        c.serial,
                        c.friendly_name,
                        int(c.private_key),
                        ", ".join(c.dns_names),
                        c.thumbprint,
                        c.der,
                    )
                    for c in report.certificates
                ],
            )
            self._store_checks(conn, system_id, report)
            store_runtimes(conn, system_id, report, stamp)
            conn.executemany(
                "INSERT INTO system_changes (system_id, changed_at, kind, name, old_version,"
                " new_version) VALUES (?, ?, ?, ?, ?, ?)",
                [(system_id, stamp, kind, name, old, new) for kind, name, old, new in changes],
            )
            if history_days is not None:
                cutoff = to_db_timestamp(moment - timedelta(days=history_days))
                conn.execute("DELETE FROM system_changes WHERE changed_at < ?", (cutoff,))
                conn.execute("DELETE FROM system_disk_samples WHERE sampled_at < ?", (cutoff,))
        return ReportResult(system_id, created, len(changes))

    def store_state(
        self,
        state: StateReport,
        *,
        system_id: int | None = None,
        now: datetime | None = None,
    ) -> int | None:
        """Übernimmt einen kurzen Lauf (seit 3.2.0) in ein bekanntes System.

        Ersetzt nur, was der Lauf gelesen hat: Neustart, Laufwerke, Dienste, geplante Aufgaben
        und unerwartete Neustarts. Kein Eintrag im Verlauf, kein Messpunkt der Laufwerke (die
        Prognose rechnet weiter mit dem einen Punkt je voller Abfrage), keine Änderung an
        Inventarisierung, Meldungszähler oder „letzte Meldung“. Was nicht lesbar war (None oder
        leer), bleibt stehen. Liefert die Nummer des Systems oder None, wenn es unbekannt ist.
        """
        stamp = to_db_timestamp(now or utc_now())
        with self._db.transaction() as conn:
            found = system_id if system_id is not None else find_system_id(conn, state.name)
            if found is None:
                return None
            if conn.execute("SELECT 1 FROM systems WHERE id = ?", (found,)).fetchone() is None:
                return None
            conn.execute("UPDATE systems SET state_checked_at = ? WHERE id = ?", (stamp, found))
            if state.last_boot is not None:
                conn.execute(
                    "UPDATE systems SET last_boot = ? WHERE id = ?",
                    (to_db_timestamp(state.last_boot), found),
                )
            if state.reboot_pending is not None:
                conn.execute(
                    "UPDATE systems SET reboot_pending = ? WHERE id = ?",
                    (int(state.reboot_pending), found),
                )
            store_load(conn, found, state.load, now or utc_now())
            if state.disks:
                _write_disks(conn, found, state.disks)
            if state.services:
                _write_services(conn, found, state.services)
            if state.tasks is not None:
                conn.execute("UPDATE systems SET tasks_reported = 1 WHERE id = ?", (found,))
                _write_tasks(conn, found, state.tasks)
            if state.events is not None:
                conn.execute("UPDATE systems SET events_reported = 1 WHERE id = ?", (found,))
                _write_events(conn, found, state.events)
        return found

    @staticmethod
    def _store_checks(conn: sqlite3.Connection, system_id: int, report: Report) -> None:
        """Aufgaben, Neustarts, IIS und Defender (seit 2.15.0); ersetzt den bisherigen Stand."""
        defender = report.defender
        conn.execute(
            "UPDATE systems SET tasks_reported = ?, events_reported = ?, iis_reported = ?,"
            " updates_reported = ?, patches_reported = ?, hotfixes_reported = ?,"
            " defender_state = ?, defender_mode = ?, defender_realtime = ?,"
            " defender_signature_at = ?, defender_source = ?, missing = ? WHERE id = ?",
            (
                int(report.tasks is not None),
                int(report.events is not None),
                int(report.iis is not None),
                int(report.updates is not None),
                int(report.patches is not None),
                int(report.hotfixes is not None),
                defender.state if defender else "",
                defender.mode if defender else "",
                None if defender is None or defender.realtime is None else int(defender.realtime),
                to_db_timestamp(defender.signature_at)
                if defender and defender.signature_at
                else None,
                defender.source if defender else "",
                ", ".join(report.missing),
                system_id,
            ),
        )
        _write_tasks(conn, system_id, report.tasks or ())
        _write_events(conn, system_id, report.events or ())
        conn.execute("DELETE FROM system_iis_bindings WHERE system_id = ?", (system_id,))
        conn.executemany(
            "INSERT INTO system_iis_bindings (system_id, position, site, site_state, protocol,"
            " binding, host, thumbprint, store) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    system_id,
                    position,
                    b.site,
                    b.site_state,
                    b.protocol,
                    b.binding,
                    b.host,
                    b.thumbprint,
                    b.store,
                )
                for position, b in enumerate(report.iis or ())
            ],
        )
        conn.execute("DELETE FROM system_updates WHERE system_id = ?", (system_id,))
        conn.executemany(
            "INSERT INTO system_updates (system_id, position, update_id, article, name, state,"
            " deadline, available_at, restart_deadline, error_code, percent, url)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    system_id,
                    position,
                    u.update_id,
                    u.article,
                    u.name,
                    u.state,
                    to_db_timestamp(u.deadline) if u.deadline else None,
                    to_db_timestamp(u.available_at) if u.available_at else None,
                    to_db_timestamp(u.restart_deadline) if u.restart_deadline else None,
                    u.error_code,
                    u.percent,
                    u.url,
                )
                for position, u in enumerate(report.updates or ())
            ],
        )
        conn.execute("DELETE FROM system_patches WHERE system_id = ?", (system_id,))
        conn.executemany(
            "INSERT INTO system_patches (system_id, source, article, title, installed,"
            " installed_on, scanned_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    system_id,
                    p.source,
                    p.article,
                    p.title,
                    int(p.installed),
                    p.installed_on,
                    to_db_timestamp(p.scanned_at) if p.scanned_at else None,
                )
                for p in (*(report.patches or ()), *(report.hotfixes or ()))
            ],
        )

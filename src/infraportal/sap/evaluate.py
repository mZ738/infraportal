"""SAP: Prüf- und Bewertungslogik einer HANA-Datenbank aus dem letzten Bericht.

``SapDatabase`` trägt den gespeicherten Stand und bewertet ihn (``checks``, ``level``,
``problems``) gegen die Grenzwerte aus ``SapSettings``. Aus
``repository.py`` herausgelöst; die Modelle stehen in ``models.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import disks as disk_states
from .config import SapSettings
from .models import (
    LEVEL_BAD,
    LEVEL_NONE,
    LEVEL_OK,
    LEVEL_STALE,
    LEVEL_WARN,
    Alert,
    Backup,
    BackupSize,
    Certificate,
    Check,
    License,
    Replica,
    Service,
    _number,
    _true,
    _utc,
    worst,
)
from .report import (
    KIND_SYSTEM,
    KIND_TITLES,
    Q_ALERTS,
    Q_BACKUP_SIZES,
    Q_BACKUP_SUCCESS,
    Q_BACKUPS,
    Q_BLOCKED,
    Q_CERTIFICATES,
    Q_CHECKERS,
    Q_DATABASES,
    Q_DISKS,
    Q_DUMPS,
    Q_IDENTITY,
    Q_IDOCS,
    Q_JOB_FAILURES,
    Q_JOBS,
    Q_LICENSE,
    Q_LOCKS,
    Q_QRFC,
    Q_REPLICATION,
    Q_SECURITY,
    Q_SERVICES,
    Q_TRFC,
    Q_UPDATES,
    QUERY_TITLES,
)

CHECKER_OFF = "disabled"
"""Zustand eines Prüfers, den der Statistikdienst nach Fehlern selbst abgeschaltet hat."""
TRFC_BAD = frozenset({"SYSFAIL", "ANORETRY", "VBERROR"})
"""tRFC: Zustände, die ohne Eingriff nicht weiterlaufen (SM58); die übrigen gelten als Warnung."""
QRFC_BAD = frozenset({"SYSFAIL", "ANORETRY", "VBERROR"})
QRFC_WARN = frozenset({"STOP", "CPICERR"})
"""qRFC (SMQ1): angehaltene Queue und Verbindungsfehler; alles andere läuft."""
UPDATE_OLD = "über eine Stunde"
ABAP_CLIENT_COLUMN = {Q_JOBS: 0, Q_JOB_FAILURES: 0, Q_DUMPS: 0, Q_UPDATES: 0, Q_QRFC: 0, Q_IDOCS: 0}
"""Spalte des Mandanten je Abfrage des ABAP-Systems; tRFC (ARFCSSTATE) hat keinen."""


def _span(delta: timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    if minutes < 120:
        return f"{minutes} Minuten"
    if minutes < 72 * 60:
        return f"{minutes // 60} Stunden"
    return f"{minutes // 1440} Tagen"


@dataclass(frozen=True)
class SapDatabase:
    id: int
    kind: str
    label: str
    collector: str
    method: str
    reported_at: datetime
    reachable: bool
    reached_at: datetime | None
    db_name: str
    host: str
    version: str
    started_at: datetime | None
    active: str
    replication: tuple[tuple[str, int], ...]
    """Zustand der Replikation und Zahl der Dienste damit; leer = keine Replikation."""
    blocked: int | None
    locks: int | None
    errors: dict[str, str]
    backups: tuple[Backup, ...] = ()
    alerts: tuple[Alert, ...] = ()
    services: tuple[Service, ...] = ()
    licenses: tuple[License, ...] = ()
    replicas: tuple[Replica, ...] = ()
    checkers: tuple[tuple[str, int], ...] = ()
    """Zustand der Prüfer des Statistikdienstes und ihre Zahl (nur System-DB)."""
    tenants: tuple[tuple[str, str], ...] = ()
    """Alle Datenbanken, die diese System-DB kennt: Name und Zustand."""
    extra: dict[str, list[list[str]]] = field(default_factory=dict)
    """Zeilen der Abfragen seit Skript-Version 2 (seit 3.45.0); fehlt eine, lief sie nicht."""
    disks: tuple[disk_states.DiskState, ...] = ()
    """Data und Log mit Prognose (seit 3.67.0, Skript-Version 3)."""

    @property
    def kind_title(self) -> str:
        return KIND_TITLES[self.kind]

    def rows(self, query: str, client: str = "") -> list[list[str]]:
        """Zeilen einer Abfrage seit Version 2; mit ``client`` nur die dieses Mandanten."""
        found = self.extra.get(query, [])
        column = ABAP_CLIENT_COLUMN.get(query)
        if client and column is not None:
            return [row for row in found if row[column] == client]
        return found

    @property
    def clients(self) -> list[str]:
        """Mandanten, die in den Abfragen des ABAP-Systems vorkommen."""
        return sorted(
            {
                row[column]
                for query, column in ABAP_CLIENT_COLUMN.items()
                for row in self.extra.get(query, [])
            }
        )

    @property
    def has_abap(self) -> bool:
        return any(query in self.extra or query in self.errors for query in ABAP_CLIENT_COLUMN)

    @property
    def certificates(self) -> list[Certificate]:
        return [
            Certificate(pse, subject, issuer, _utc(until), serial, fingerprint)
            for pse, subject, issuer, until, serial, fingerprint in self.rows(Q_CERTIFICATES)
        ]

    @property
    def security(self) -> dict[str, list[tuple[str, str]]]:
        """Sicherheitsstand: Schlüssel → (Wert, Ebene der Einstellung)."""
        found: dict[str, list[tuple[str, str]]] = {}
        for key, value, layer in self.rows(Q_SECURITY):
            found.setdefault(key, []).append((value, layer))
        return found

    @property
    def password_policy(self) -> list[tuple[str, str]]:
        return sorted(
            (key.removeprefix("pw:"), values[0][0])
            for key, values in self.security.items()
            if key.startswith("pw:")
        )

    @property
    def backup_sizes(self) -> list[BackupSize]:
        return [
            BackupSize(_utc(started), _number(seconds), _number(size), state)
            for started, seconds, size, state in self.rows(Q_BACKUP_SIZES)
        ]

    def stale(self, now: datetime, rules: SapSettings) -> bool:
        return now - self.reported_at > rules.stale_after

    def checks(self, now: datetime, rules: SapSettings) -> list[Check]:
        """Bewertung aus dem letzten Bericht, ohne Blick auf dessen Alter."""
        if not self.reachable:
            reason = self.errors.get(Q_IDENTITY, "")
            return [Check("Verbindung", LEVEL_BAD, f"nicht erreichbar ({reason})", Q_IDENTITY)]
        found = [Check("Verbindung", LEVEL_OK, "erreichbar", Q_IDENTITY)]

        def add(query: str, title: str, level: str, text: str) -> None:
            if query in self.errors:
                found.append(
                    Check(title, LEVEL_WARN, f"Abfrage gescheitert: {self.errors[query]}", query)
                )
            else:
                found.append(Check(title, level, text, query))

        if self.active == "YES":
            add(Q_DATABASES, "DB aktiv", LEVEL_OK, "ja")
        else:
            add(Q_DATABASES, "DB aktiv", LEVEL_BAD, self.active or "kein Wert")
        self._services(add)
        self._replication(add)
        for query, title, value in (
            (Q_BLOCKED, "Blockierte Transaktionen über 60 s", self.blocked),
            (Q_LOCKS, "Tabellensperren über 60 s", self.locks),
        ):
            if value is None:
                add(query, title, LEVEL_NONE, "kein Wert")
            else:
                add(query, title, LEVEL_BAD if value else LEVEL_OK, str(value))
        self._backups(add, now, rules)
        self._license(add, now, rules)
        if self.kind == KIND_SYSTEM:
            level = worst([alert.level for alert in self.alerts]) if self.alerts else LEVEL_OK
            add(Q_ALERTS, "Meldungen", level, f"{len(self.alerts)} offen")
            self._checkers(add)
        self._certificates(add, now, rules)
        self._security(add)
        self._disks(add)
        self._abap(add, now, rules)
        return found

    def _disks(self, add) -> None:
        """Seit 3.67.0: Data und Log, voll in weniger als 30 (Warnung) oder 7 Tagen (Fehler)."""
        if not self._present(Q_DISKS):
            return
        title = "Data und Log"
        if not self.disks:
            add(Q_DISKS, title, LEVEL_NONE, "keine Werte")
            return
        parts = []
        for disk in self.disks:
            days = disk.forecast.days
            when = (
                f"voll in etwa {days} Tagen{' (unsicher)' if disk.forecast.uncertain else ''}"
                if days is not None
                else disk.forecast.reason_title
            )
            parts.append(f"{disk.title} {disk.used_percent} % belegt, {when}")
        add(Q_DISKS, title, worst([d.level for d in self.disks]), "; ".join(parts))

    def _present(self, query: str) -> bool:
        return query in self.extra or query in self.errors

    def _certificates(self, add, now: datetime, rules: SapSettings) -> None:
        if not self._present(Q_CERTIFICATES):
            return
        title = "Zertifikate der HANA"
        certificates = [c for c in self.certificates if c.valid_until is not None]
        if not certificates:
            add(Q_CERTIFICATES, title, LEVEL_NONE, "keine eigenen Zertifikate sichtbar")
            return
        levels = [c.level(now, rules.certificate_warn_days) for c in certificates]
        late = [
            f"{c.subject or c.pse} ({c.valid_until:%d.%m.%Y})"
            for c, level in zip(certificates, levels, strict=True)
            if level in (LEVEL_BAD, LEVEL_WARN) and c.valid_until
        ]
        first = min(c.valid_until for c in certificates if c.valid_until)
        text = (
            ("läuft ab oder abgelaufen: " + ", ".join(late))
            if late
            else f"{len(certificates)} gültig, das erste bis {first:%d.%m.%Y}"
        )
        add(Q_CERTIFICATES, title, worst(levels), text)

    def _security(self, add) -> None:
        if not self._present(Q_SECURITY):
            return
        security = self.security
        found: list[str] = []
        deactivated = security.get("system_deactivated")
        if deactivated and not _true(deactivated[0][0]):
            found.append("Benutzer SYSTEM ist aktiv")
        if not any(_true(value) for value, _layer in security.get("auditing", [])):
            found.append("Auditing aus")
        policies = security.get("audit_policies")
        if policies and not _number(policies[0][0]):
            found.append("keine aktive Audit-Policy")
        if found:
            add(Q_SECURITY, "Sicherheitsstand", LEVEL_WARN, ", ".join(found))
        else:
            add(Q_SECURITY, "Sicherheitsstand", LEVEL_OK, "SYSTEM gesperrt, Auditing an")

    def _abap(self, add, now: datetime, rules: SapSettings) -> None:
        if self._present(Q_JOB_FAILURES):
            failed = self.rows(Q_JOB_FAILURES)
            level = LEVEL_WARN if failed else LEVEL_OK
            add(Q_JOB_FAILURES, "Abgebrochene Jobs", level, f"{len(failed)} seit gestern")
        if self._present(Q_DUMPS):
            today = now.strftime("%Y%m%d")
            counts = {
                client: _number(count) or 0
                for client, day, count in self.rows(Q_DUMPS)
                if day == today
            }
            many = sorted(
                f"Mandant {client}: {count}"
                for client, count in counts.items()
                if rules.shortdumps_warn and count >= rules.shortdumps_warn
            )
            if many:
                add(Q_DUMPS, "Kurzdumps heute", LEVEL_WARN, ", ".join(many))
            else:
                add(Q_DUMPS, "Kurzdumps heute", LEVEL_OK, str(sum(counts.values())))
        if self._present(Q_UPDATES):
            old = sorted(
                f"Mandant {client}: {_number(stuck) or 0}"
                for client, _count, stuck in self.rows(Q_UPDATES)
                if _number(stuck)
            )
            total = sum(_number(count) or 0 for _client, count, _old in self.rows(Q_UPDATES))
            if old:
                add(Q_UPDATES, "Verbuchung", LEVEL_WARN, f"{UPDATE_OLD} offen: " + ", ".join(old))
            else:
                add(Q_UPDATES, "Verbuchung", LEVEL_OK, f"{total} offen")
        self._rfc(add)
        if self._present(Q_IDOCS):
            wrong = set(rules.idoc_error_status)
            errors = sum(
                _number(count) or 0
                for _client, _direct, status, _type, count in self.rows(Q_IDOCS)
                if status.strip().zfill(2) in wrong
            )
            level = LEVEL_WARN if errors else LEVEL_OK
            add(Q_IDOCS, "IDocs mit Fehler", level, f"{errors} in sieben Tagen")

    def _rfc(self, add) -> None:
        if self._present(Q_TRFC):
            states: dict[str, int] = {}
            for _dest, state, count, _oldest in self.rows(Q_TRFC):
                states[state] = states.get(state, 0) + (_number(count) or 0)
            text = ", ".join(f"{state} ({count})" for state, count in sorted(states.items()))
            if set(states) & TRFC_BAD:
                add(Q_TRFC, "tRFC", LEVEL_BAD, text)
            else:
                add(Q_TRFC, "tRFC", LEVEL_WARN if states else LEVEL_OK, text or "nichts hängt")
        if self._present(Q_QRFC):
            states = {}
            for _client, _queue, _dest, state, count, _oldest in self.rows(Q_QRFC):
                states[state] = states.get(state, 0) + (_number(count) or 0)
            bad = {s: n for s, n in states.items() if s in QRFC_BAD | QRFC_WARN}
            text = ", ".join(f"{state} ({count})" for state, count in sorted(bad.items()))
            if set(bad) & QRFC_BAD:
                add(Q_QRFC, "qRFC", LEVEL_BAD, text)
            elif bad:
                add(Q_QRFC, "qRFC", LEVEL_WARN, text)
            else:
                add(Q_QRFC, "qRFC", LEVEL_OK, f"{sum(states.values())} Einträge, keiner hängt")

    def _services(self, add) -> None:
        if not self.services and Q_SERVICES not in self.errors:
            return
        down = [s.name for s in self.services if s.level == LEVEL_BAD]
        other = [f"{s.name} ({s.status})" for s in self.services if s.level == LEVEL_WARN]
        if down:
            add(Q_SERVICES, "Dienste", LEVEL_BAD, "nicht aktiv: " + ", ".join(down + other))
        elif other:
            add(Q_SERVICES, "Dienste", LEVEL_WARN, ", ".join(other))
        else:
            add(Q_SERVICES, "Dienste", LEVEL_OK, f"{len(self.services)} aktiv")

    def _replication(self, add) -> None:
        states = {state.upper() for state, _count in self.replication}
        text = ", ".join(f"{state} ({count})" for state, count in self.replication)
        reasons = sorted({r.details for r in self.replicas if r.details})
        if reasons and states - {"ACTIVE"}:
            text += ": " + "; ".join(reasons)
        if not states:
            add(Q_REPLICATION, "Replikation", LEVEL_NONE, "keine eingerichtet")
        elif "ERROR" in states:
            add(Q_REPLICATION, "Replikation", LEVEL_BAD, text)
        else:
            add(
                Q_REPLICATION, "Replikation", LEVEL_OK if states == {"ACTIVE"} else LEVEL_WARN, text
            )

    def _backups(self, add, now: datetime, rules: SapSettings) -> None:
        shown = [backup for backup in self.backups if backup.state]
        if shown:
            failed = [b.entry_type for b in shown if b.level == LEVEL_BAD]
            text = ("gescheitert: " + ", ".join(failed)) if failed else "letzte Läufe ohne Fehler"
            add(Q_BACKUPS, "Backups", worst([b.level for b in shown]), text)
        else:
            add(Q_BACKUPS, "Backups", LEVEL_WARN, "kein Eintrag im Backup-Katalog")
        if Q_BACKUP_SUCCESS in self.errors:
            add(Q_BACKUP_SUCCESS, "Alter der Backups", LEVEL_WARN, "")
            return
        parts: list[tuple[str, str]] = []
        data = max(
            (b.last_success_at for b in self.backups if b.is_data and b.last_success_at),
            default=None,
        )
        if rules.backup_data_max_hours:
            limit = timedelta(hours=rules.backup_data_max_hours)
            if data is None:
                parts.append((LEVEL_BAD, "kein erfolgreiches Daten-Backup"))
            else:
                level = LEVEL_BAD if now - data > limit else LEVEL_OK
                parts.append((level, f"Daten vor {_span(now - data)}"))
        log = max(
            (b.last_success_at for b in self.backups if b.is_log and b.last_success_at),
            default=None,
        )
        if rules.backup_log_max_minutes and log is not None:
            limit = timedelta(minutes=rules.backup_log_max_minutes)
            level = LEVEL_BAD if now - log > limit else LEVEL_OK
            parts.append((level, f"Log vor {_span(now - log)}"))
        if parts:
            add(
                Q_BACKUP_SUCCESS,
                "Alter der Backups",
                worst([level for level, _text in parts]),
                ", ".join(text for _level, text in parts),
            )

    def _license(self, add, now: datetime, rules: SapSettings) -> None:
        if not self.licenses and Q_LICENSE not in self.errors:
            return
        results = [item.check(now, rules.license_warn_days) for item in self.licenses]
        add(
            Q_LICENSE,
            "Lizenz",
            worst([level for level, _text in results]),
            "; ".join(text for _level, text in results),
        )

    def _checkers(self, add) -> None:
        if not self.checkers and Q_CHECKERS not in self.errors:
            return
        text = ", ".join(f"{state} ({count})" for state, count in self.checkers)
        off = sum(count for state, count in self.checkers if state.casefold() == CHECKER_OFF)
        if off:
            add(
                Q_CHECKERS,
                "Prüfer des Statistikdienstes",
                LEVEL_WARN,
                f"{off} abgeschaltet: {text}",
            )
        else:
            add(Q_CHECKERS, "Prüfer des Statistikdienstes", LEVEL_OK, text)

    def level(self, now: datetime, rules: SapSettings) -> str:
        if self.stale(now, rules):
            return LEVEL_STALE
        levels = [c.level for c in self.checks(now, rules) if c.level != LEVEL_NONE]
        return worst(levels)

    def problems(self, now: datetime, rules: SapSettings) -> list[Check]:
        return [c for c in self.checks(now, rules) if c.level in (LEVEL_BAD, LEVEL_WARN)]

    @property
    def failed_queries(self) -> list[tuple[str, str]]:
        return [(QUERY_TITLES.get(name, name), text) for name, text in self.errors.items()]

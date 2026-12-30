"""Kalender des Portals: die Einträge aus den Anwendungen (Zertifikate, Lizenzen und Zugänge,
Wartung, Aufgaben).

Die Anwendungen kennen einander nicht (``pyproject.toml``, Vertrag „anwendungen“); dieses Modul
der Oberfläche liest ihre Speicher und macht aus jedem Datum einen :class:`Entry`. Die Seite
(``calendar_all.py``) und das Abo (``calendar_feed.py``) zeigen dieselben Einträge.

Eine Quelle gibt es für einen Benutzer nur, wenn ihre Anwendung eingeschaltet ist und er sie
öffnen darf. Die Einschränkung auf Sachgebiete kommt aus der Datenbankverbindung
(``teamscope``), wie in den Anwendungen selbst; einzig die gespiegelten Wartungen haben keine
Spalte dafür und werden hier nach der Regel der Seite „Wartung“ gefiltert.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .. import teamscope
from ..calendarfeed import AllDayEvent
from ..certificates.calendar import expiry_day
from ..certificates.repository import Repository as CertificateRepository
from ..config import CERTIFICATES_APP, LICENSES_APP, MONITORING_APP, TASKS_APP, Settings
from ..db import Database
from ..licenses.repository import LicenseRepository
from ..monitoring.availability import AvailabilityRepository
from ..monitoring.maintenance_scope import SCOPE_ALL, SCOPE_SERVER, SCOPE_TEAM, Scope
from ..monitoring.plans import PlanRepository
from ..repository import User
from ..scope import CALENDAR_APPS
from ..tasklinks import RefNames
from ..tasks.repository import TaskRepository
from ..team_term import TERM

KIND_CERTIFICATE = "Zertifikat"
KIND_LICENSE = "Lizenz"
KIND_CREDENTIAL = "Zugang"
KIND_PLAN = "Wartungsfenster"
KIND_MAINTENANCE = "Wartung"
KIND_TASK = "Aufgabe"

_SUMMARY = {
    KIND_CERTIFICATE: "Zertifikat läuft ab",
    KIND_LICENSE: "Lizenz läuft ab",
    KIND_CREDENTIAL: "Zugang läuft ab",
    KIND_TASK: "Aufgabe fällig",
}

FEED_BACK = timedelta(days=90)
"""Das Abo zeigt Einträge, die höchstens so lange zurückliegen (wie das Abo der Zertifikate)."""
FEED_AHEAD = timedelta(days=730)
PLAN_BACK = timedelta(days=7)
PLAN_AHEAD = timedelta(days=90)
"""Wartungsfenster wiederholen sich ohne Ende: Das Abo rechnet ihre Termine so weit voraus."""


@dataclass(frozen=True)
class Source:
    key: str
    """Kennung in der Adresse (``?aus=``)."""
    app: str
    title: str
    kinds: tuple[str, ...]
    """Arten von Einträgen dieser Quelle, für die Legende."""


SOURCES = (
    Source("zertifikate", CERTIFICATES_APP, "Zertifikate", (KIND_CERTIFICATE,)),
    Source("lizenzen", LICENSES_APP, "Lizenzen und Zugänge", (KIND_LICENSE, KIND_CREDENTIAL)),
    Source("wartung", MONITORING_APP, "Wartung", (KIND_PLAN, KIND_MAINTENANCE)),
    Source("aufgaben", TASKS_APP, "Aufgaben", (KIND_TASK,)),
)
if tuple(source.app for source in SOURCES) != CALENDAR_APPS:  # pragma: no cover
    raise RuntimeError("scope.CALENDAR_APPS und die Quellen des Kalenders passen nicht zusammen")


@dataclass(frozen=True)
class Entry:
    """Ein Eintrag des Kalenders: ein Datum eines Objekts einer Anwendung."""

    source: Source
    day: date
    kind: str
    title: str
    href: str
    """Pfad im Portal, der zum Objekt führt."""
    uid: str
    team: str = ""
    every_team: bool = False
    """Wartung für alle Server: gehört zu jedem Sachgebiet."""
    clock: str = ""
    """Uhrzeit einer Wartung (22:00 bis 00:00); Abläufe und Fälligkeiten gelten für den Tag."""
    lines: tuple[str, ...] = ()
    """Weitere Angaben für die Beschreibung im Abo."""

    @property
    def summary(self) -> str:
        if self.clock:
            return f"{self.kind} {self.clock}: {self.title}"
        return f"{_SUMMARY[self.kind]}: {self.title}"

    def in_team(self, team: str) -> bool:
        return self.every_team or self.team.strip().casefold() == team.strip().casefold()


_DASH = "\N{EN DASH}"


def _clock(start: datetime, end: datetime, tz: ZoneInfo) -> str:
    """Beginn und Ende in der Zeitzone der Anzeige; ein Ende an einem anderen Tag mit Datum."""
    first, last = start.astimezone(tz), end.astimezone(tz)
    if last.date() == first.date() or last - first <= timedelta(hours=24):
        return f"{first:%H:%M}{_DASH}{last:%H:%M}"
    return f"{first:%H:%M}{_DASH}{last:%d.%m. %H:%M}"


def _short(text: str) -> str:
    """Kurzer, fester Prüfwert eines Namens für die UID eines Termins."""
    return hashlib.sha256(text.casefold().encode("utf-8")).hexdigest()[:12]


def _target_title(target: Scope) -> str:
    return "Alle Server" if target.kind == SCOPE_ALL else target.title


class CalendarSources:
    """Liest die Einträge eines Zeitraums. Jede Methode öffnet ihre eigenen Verbindungen; die
    Einschränkung auf Sachgebiete der laufenden Anfrage (oder des Abos) gilt dabei."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        certificates: CertificateRepository,
    ) -> None:
        self._db = database
        self._settings = settings
        self._certificates = certificates
        self._zone = settings.display_timezone

    def available(self, user: User) -> tuple[Source, ...]:
        """Quellen dieses Benutzers: Anwendung eingeschaltet und für ihn freigeschaltet."""
        return tuple(
            source
            for source in SOURCES
            if self._settings.is_enabled(source.app) and user.can_use(source.app)
        )

    def entries(
        self,
        user: User,
        sources: Iterable[Source],
        first: date,
        last: date,
        *,
        plans: tuple[date, date] | None = None,
        mine: bool = False,
    ) -> list[Entry]:
        """Einträge von ``first`` bis ``last`` (beide eingeschlossen), nach Tag sortiert.

        ``plans`` begrenzt die vorausberechneten Termine der Wartungsfenster enger (Abo).
        ``mine`` lässt von den Aufgaben nur die, für die ``user`` verantwortlich ist oder an
        denen er mitwirkt; die anderen Quellen kennen keine Zuordnung und bleiben gleich."""
        readers: dict[str, Callable[[], list[Entry]]] = {
            CERTIFICATES_APP: lambda: self._certificate_entries(first, last),
            LICENSES_APP: lambda: self._license_entries(first, last),
            MONITORING_APP: lambda: self._maintenance_entries(first, last, plans or (first, last)),
            TASKS_APP: lambda: self._task_entries(user, first, last, mine),
        }
        allowed = {source.app for source in self.available(user)}
        found: list[Entry] = []
        for source in sources:
            if source.app in allowed:
                found += readers[source.app]()
        order = {source.key: index for index, source in enumerate(SOURCES)}
        found.sort(key=lambda e: (e.day, order[e.source.key], e.clock, e.title.casefold(), e.uid))
        return found

    # --- Zertifikate ---------------------------------------------------------------------------

    def _certificate_entries(self, first: date, last: date) -> list[Entry]:
        source = SOURCES[0]
        found = []
        # Ohne archivierte, wie der Kalender der Anwendung (certificates/calendar.py).
        for certificate in self._certificates.list_certificates():
            day = expiry_day(certificate, self._zone)
            if not first <= day <= last:
                continue
            meta = certificate.metadata
            lines = [f"Läuft ab: {certificate.not_after.astimezone(self._zone):%d.%m.%Y %H:%M}"]
            if meta.system:
                lines.append(f"Server / System: {meta.system}")
            found.append(
                Entry(
                    source,
                    day,
                    KIND_CERTIFICATE,
                    certificate.display_name,
                    f"/{CERTIFICATES_APP}/certificates/{certificate.id}",
                    f"zertifikat-{certificate.id}-{certificate.fingerprint_sha256[:16]}",
                    team=meta.team,
                    lines=tuple(lines),
                )
            )
        return found

    # --- Lizenzen und Zugänge ------------------------------------------------------------------

    def _license_entries(self, first: date, last: date) -> list[Entry]:
        source = SOURCES[1]
        repository = LicenseRepository(self._db)
        found = []
        for item in repository.licenses():
            if item.ends_on is None or not first <= item.ends_on <= last:
                continue
            found.append(
                Entry(
                    source,
                    item.ends_on,
                    KIND_LICENSE,
                    item.label,
                    f"/{LICENSES_APP}/licenses/{item.id}",
                    f"lizenz-{item.id}-{item.ends_on:%Y%m%d}",
                    team=item.team,
                    lines=(f"Art: {item.kind_title}",),
                )
            )
        for entry in repository.credentials():
            # Deaktivierte und verschwundene Konten melden auch in der Anwendung nichts mehr.
            if entry.expires_on is None or entry.disabled or entry.missing:
                continue
            if not first <= entry.expires_on <= last:
                continue
            lines = [f"Art: {entry.kind_title}"]
            if entry.service:
                lines.append(f"Dienst: {entry.service}")
            found.append(
                Entry(
                    source,
                    entry.expires_on,
                    KIND_CREDENTIAL,
                    entry.name,
                    f"/{LICENSES_APP}/credentials/{entry.id}",
                    f"zugang-{entry.id}-{entry.expires_on:%Y%m%d}",
                    team=entry.team,
                    lines=tuple(lines),
                )
            )
        return found

    # --- Wartung --------------------------------------------------------------------------------

    def _maintenance_entries(
        self, first: date, last: date, plans: tuple[date, date]
    ) -> list[Entry]:
        source = SOURCES[2]
        zone = self._zone
        availability = AvailabilityRepository(self._db)
        servers = availability.servers()
        team_of_id = {system_id: team for system_id, (_, team) in servers.items()}
        team_of_name = {name.casefold(): team for name, team in servers.values()}
        page = f"/{MONITORING_APP}/silences"
        found: list[Entry] = []
        planned: list[tuple[str, datetime, datetime]] = []
        # Wartungsfenster eines fremden Servers filtert die Verbindung; die für alle Server oder
        # ein Sachgebiet sieht jeder mit Zugang (monitoring/web/plans.py).
        for plan in PlanRepository(self._db).list():
            target = plan.target
            team = (
                plan.team if plan.scope == SCOPE_TEAM else team_of_id.get(plan.system_id or 0, "")
            )
            for day in plan.occurrences(max(first, plans[0]), min(last, plans[1])):
                start, end = plan.window(day, zone)
                planned.append((target.choice, start, end))
                found.append(
                    Entry(
                        source,
                        day,
                        KIND_PLAN,
                        _target_title(target),
                        f"{page}?tab=wartungsfenster",
                        f"wartungsfenster-{plan.id}-{day:%Y%m%d}",
                        team=team,
                        every_team=plan.scope == SCOPE_ALL,
                        clock=_clock(start, end, zone),
                        lines=(plan.describe, f"Grund: {plan.comment}"),
                    )
                )
        begin = datetime.combine(first, time(), zone)
        finish = datetime.combine(last + timedelta(days=1), time(), zone)
        scope = teamscope.current()
        for window in availability.one_off(begin, finish):
            target = Scope(window.scope, server=window.server, team=window.team)
            # Die Zuordnung Termin → Stummschaltung hält das Monitoring nur 40 Tage: Eine
            # ältere Wartung aus einem Wartungsfenster steht sonst doppelt da.
            if any(
                choice == target.choice and start <= window.starts_at < end
                for choice, start, end in planned
            ):
                continue
            known = window.server.casefold() in team_of_name
            if scope is not None and window.scope == SCOPE_SERVER and not known:
                continue  # Server eines fremden Sachgebiets (monitoring/web/silences.py)
            team = (
                window.team
                if window.scope == SCOPE_TEAM
                else team_of_name.get(window.server.casefold(), "")
            )
            day = window.starts_at.astimezone(zone).date()
            found.append(
                Entry(
                    source,
                    day,
                    KIND_MAINTENANCE,
                    _target_title(target),
                    page,
                    f"wartung-{window.starts_at:%Y%m%dT%H%M%S}-{_short(target.choice)}",
                    team=team,
                    every_team=window.scope == SCOPE_ALL,
                    clock=_clock(window.starts_at, window.ends_at, zone),
                    lines=(f"Bis: {window.ends_at.astimezone(zone):%d.%m.%Y %H:%M}",),
                )
            )
        return found

    # --- Aufgaben -------------------------------------------------------------------------------

    def _task_entries(self, user: User, first: date, last: date, mine: bool) -> list[Entry]:
        source = SOURCES[3]
        settings = self._settings
        # Verweise im Titel als Namen, nur für Anwendungen, die dieser Benutzer öffnen darf.
        names = RefNames(self._db, lambda app: settings.is_enabled(app) and user.can_use(app))
        found = []
        for task in TaskRepository(self._db).due_between(first, last):
            if task.due_on is None or (mine and not task.involves(user.id)):
                continue
            lines = [f"Status: {task.status_title}"]
            if task.assignee_name:
                lines.append(f"Verantwortlich: {task.assignee_name}")
            found.append(
                Entry(
                    source,
                    task.due_on,
                    KIND_TASK,
                    names.plain(task.title),
                    f"/{TASKS_APP}/{task.id}",
                    f"aufgabe-{task.id}-{task.due_on:%Y%m%d}",
                    team=task.team,
                    lines=tuple(lines),
                )
            )
        return found


def feed_events(entries: Sequence[Entry], link: str, host: str) -> list[AllDayEvent]:
    """Ganztägige Termine für das Abo; ``link`` ist der absolute Anfang der Adressen."""
    result = []
    for entry in entries:
        lines = list(entry.lines)
        if entry.every_team:
            lines.append(f"Gilt für alle {TERM.many}")
        elif entry.team:
            lines.append(f"{TERM.one}: {entry.team}")
        result.append(
            AllDayEvent(
                uid=f"{entry.uid}@{host}",
                day=entry.day,
                summary=entry.summary,
                description="\n".join(lines),
                url=f"{link}{entry.href}" if link else "",
            )
        )
    return result


def feed_range(today: date) -> tuple[date, date, tuple[date, date]]:
    """Zeitraum des Abos: Einträge mit Datum und, enger, die Termine der Wartungsfenster."""
    return today - FEED_BACK, today + FEED_AHEAD, (today - PLAN_BACK, today + PLAN_AHEAD)

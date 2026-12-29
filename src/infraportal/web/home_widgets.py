"""Eigene Startseite (seit 4.10.0): die Bausteine im Block „Für mich“ und was sie zeigen.

Die Anwendungen kennen einander nicht (``pyproject.toml``, Vertrag „anwendungen“); dieses Modul
der Oberfläche liest ihre Speicher, wie der Kalender (``calendar_sources.py``). Jeder Baustein
steht in :data:`WIDGETS`: Schlüssel, Titel, Symbol, die Anwendungen, von denen der Benutzer eine
öffnen dürfen muss, die Lade-Funktion und eine Zeitgrenze. Ein weiterer Baustein ist ein
weiterer Eintrag dort; die Tabelle ``user_home_widgets`` und die Konto-Seite brauchen dafür
keine Änderung.

- Das Recht wird bei jedem Rendern geprüft (:meth:`HomeWidgets.allowed`), nicht nur beim
  Speichern der Anordnung.
- Die Einschränkung auf Sachgebiete kommt aus der Datenbankverbindung der Anfrage
  (``teamscope``), wie in den Anwendungen. Die Alarme liest das Portal für alle gemeinsam und
  filtert sie je Benutzer selbst (:func:`_alerts`).
- Ein Fehler in einem Baustein kippt die Startseite nicht: Er steht im Log, der Baustein nennt
  nur den Typ (:meth:`HomeWidgets.views`).
- Die Alarme kommen aus einem Zwischenspeicher im Prozess (:class:`AlertBoard`): Der Aufruf
  der Startseite wartet höchstens ``ALERT_TIMEOUT`` Sekunden auf den Alertmanager und fragt ihn
  höchstens alle ``ALERT_TTL`` Sekunden. Die Seiten des Monitorings fragen weiter selbst.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import teamscope
from ..alertgone import without_gone
from ..certificates.calendar import WEEKDAYS
from ..config import (
    CERTIFICATES_APP,
    LICENSES_APP,
    MONITORING_APP,
    TASKS_APP,
    Settings,
)
from ..db import Database, utc_now
from ..monitoring.alertmanager import Alert, AlertmanagerClient, BundleError
from ..monitoring.maintenance_scope import TEAM_LABEL
from ..monitoring.rules import TEST_ALERT, WATCHDOG
from ..repository import User
from ..scope import CALENDAR_PAGE
from ..systems.owners import OwnerStore
from ..tasklinks import RefNames
from ..tasks.due import due_key
from ..tasks.repository import TaskRepository
from ..team_term import TERM
from .calendar_sources import SOURCES, CalendarSources, Entry
from .common import logger
from .home_layout import HomeLayoutStore, Placement

ALERT_TIMEOUT = 2.0
"""So lange wartet die Startseite höchstens auf den Alertmanager (Sekunden je Verbindung)."""
ALERT_TTL = 60.0
"""So lange gilt ein gelesener Stand der Alarme; auch ein Fehlversuch wird so lange gemerkt."""
MAINTENANCE_AHEAD = timedelta(days=90)
"""So weit voraus sucht „Wartung heute“ den nächsten Termin."""
SERVER_ID_LABEL = "server_id"
"""Label, über das ein Alarm zu einem Server gehört: die Nummer des Systems. Dasselbe Label
nutzt das Portal für die Zustellung an Person und Vertretung (``notifications/routing.py``)."""

TONE_OVERDUE = "exp"
TONE_SOON = "warn"
TONE_PLAIN = ""

_SEVERITY = {"critical": ("kritisch", TONE_OVERDUE, 0), "warning": ("Warnung", TONE_SOON, 1)}


@dataclass(frozen=True)
class Item:
    """Eine Zeile eines Bausteins: Marke, Titel mit Ziel, eine Zeile Angaben."""

    chip: str
    tone: str
    title: str
    href: str
    meta: str = ""


@dataclass(frozen=True)
class Content:
    """Was ein Baustein zeigt. Ohne ``items`` steht ``empty`` da (Satz und Zusatz)."""

    count: int | None = None
    count_text: str = ""
    """Wofür die Zahl steht („offene Aufgaben“); steht unsichtbar neben der Zahl."""
    hot: bool = False
    sums: tuple[tuple[str, str], ...] = ()
    """Zähler-Marken (Text, Ton), z. B. „2 überfällig“."""
    items: tuple[Item, ...] = ()
    more: int = 0
    empty: tuple[str, str] = ("", "")
    note: str = ""
    """Hinweis über der Liste, wenn die Quelle gerade nicht antwortet; nie die Rohmeldung."""
    link: tuple[str, str] = ("", "")
    stamp: str = ""


@dataclass(frozen=True)
class Widget:
    key: str
    """Kennung in der Datenbank und in der Adresse (``#baustein-<key>``)."""
    title: str
    icon: str
    """Anwendung, deren Symbol und Farbton der Baustein trägt."""
    apps: tuple[str, ...]
    """Der Benutzer muss eine davon öffnen dürfen, und sie muss eingeschaltet sein."""
    load: Callable[[HomeWidgets, User, Placement, datetime], Content]
    budget: float
    """Zeitgrenze in Sekunden. Der Baustein der Alarme bricht danach ab (Zeitlimit der
    Verbindung); bei den übrigen, die nur die Datenbank lesen, steht eine Überschreitung im Log."""
    has_days: bool = False
    """Der Zeitraum (7, 14 oder 30 Tage) ist je Benutzer einstellbar."""
    ready: Callable[[Settings], bool] = lambda settings: True
    symbol: str = ""
    """Eigenes Symbol aus ``_icons.html`` (``ui_icon``) statt des Symbols der Anwendung."""
    """Weitere Voraussetzung der Installation (Monitoring-Bündel eingerichtet)."""


@dataclass(frozen=True)
class WidgetView:
    widget: Widget
    placement: Placement
    content: Content
    failed: bool = False


@dataclass(frozen=True)
class OrderRow:
    """Eine Zeile der Baustein-Verwaltung im Konto."""

    widget: Widget
    placement: Placement
    first: bool
    last: bool


@dataclass(frozen=True)
class OrderView:
    rows: tuple[OrderRow, ...]
    addable: tuple[Widget, ...]
    customized: bool

    @property
    def any(self) -> bool:
        """Gibt es für diesen Benutzer überhaupt einen Baustein?"""
        return bool(self.rows or self.addable)


# --- Alarme: Zwischenspeicher ---------------------------------------------------------------------


@dataclass(frozen=True)
class AlertState:
    alerts: tuple[Alert, ...]
    """Der letzte gelesene Stand (ohne Watchdog und Testalarm), für alle Sachgebiete."""
    read_at: datetime | None
    """Wann dieser Stand gelesen wurde; None, solange noch kein Versuch gelang."""
    error: str
    """Leer, oder warum der letzte Versuch scheiterte: Art und HTTP-Status, nie die Rohmeldung."""


class AlertBoard:
    """Hält die Alarme für alle Aufrufe der Startseite, damit keiner lange wartet.

    Gefragt wird höchstens alle ``ttl`` Sekunden, auch nach einem Fehlversuch: Ein ausgefallener
    Alertmanager bremst dann einen Aufruf je Minute um das Zeitlimit, nicht jeden. Scheitert ein
    Versuch, bleibt der letzte gelesene Stand mit seiner Uhrzeit stehen.

    Die Seiten rendern im Threadpool. Fragt gerade ein anderer Thread, nimmt ein Aufruf den
    bisherigen Stand, statt zu warten; nur der allererste wartet auf das erste Ergebnis.
    """

    def __init__(
        self,
        fetch: Callable[[], Sequence[Alert]],
        *,
        ttl: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._ttl = ALERT_TTL if ttl is None else ttl
        self._clock = clock
        self._state: AlertState | None = None
        self._tried_at = 0.0
        self._lock = threading.Lock()

    def state(self) -> AlertState:
        known = self._state
        if known is not None and self._clock() - self._tried_at < self._ttl:
            return known
        if not self._lock.acquire(blocking=known is None):
            return known  # type: ignore[return-value] - nur ohne Stand wird gewartet
        try:
            known = self._state
            if known is not None and self._clock() - self._tried_at < self._ttl:
                return known
            try:
                alerts = tuple(a for a in self._fetch() if a.name not in (WATCHDOG, TEST_ALERT))
                fresh = AlertState(alerts, utc_now(), "")
            except BundleError as exc:
                # Die Texte des Clients nennen nur Art und HTTP-Status (alertmanager.py).
                fresh = AlertState(
                    known.alerts if known else (), known.read_at if known else None, str(exc)
                )
            self._state = fresh
            self._tried_at = self._clock()
            return fresh
        finally:
            self._lock.release()


def _all_alerts(settings: Settings) -> Callable[[], Sequence[Alert]]:
    client = AlertmanagerClient(settings.monitoring.alertmanager_url, timeout=ALERT_TIMEOUT)

    def fetch() -> Sequence[Alert]:
        # Der Stand gilt für alle: ohne die Einschränkung des Benutzers, der ihn gerade auslöst.
        with teamscope.unrestricted():
            return client.alerts()

    return fetch


# --- Texte ----------------------------------------------------------------------------------------


def _day(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}., {day:%d.%m.}"


def _ahead(day: date, today: date) -> tuple[str, str]:
    """Marke und Ton für einen Tag ab heute."""
    days = (day - today).days
    if days <= 0:
        return "heute", TONE_OVERDUE
    text = "morgen" if days == 1 else f"in {days} Tagen"
    return text, TONE_SOON if days <= 7 else TONE_PLAIN


def _clock(moment: datetime, now: datetime) -> str:
    """Uhrzeit, an einem anderen Tag mit Datum; beide in der Zeitzone der Anzeige."""
    if moment.date() == now.date():
        return f"{moment:%H:%M} Uhr"
    return f"{moment:%d.%m.} {moment:%H:%M} Uhr"


def _split(items: Sequence[Item], placement: Placement, half: int) -> tuple[tuple[Item, ...], int]:
    """So viele Zeilen passen: in ganzer Breite doppelt so viele (zwei Spalten)."""
    limit = half * 2 if placement.full else half
    return tuple(items[:limit]), max(0, len(items) - limit)


# --- Lade-Funktionen ------------------------------------------------------------------------------


def _tasks(home: HomeWidgets, user: User, placement: Placement, now: datetime) -> Content:
    today = now.date()
    link = ("Alle meine Aufgaben", f"/{TASKS_APP}/")
    tasks = TaskRepository(home.database).for_assignee(user.id)
    if not tasks:
        return Content(
            count=0,
            count_text="offene Aufgaben",
            empty=("Nichts fällig.", "Dir ist keine offene Aufgabe zugewiesen."),
            link=link,
        )
    names = RefNames(home.database, lambda app: home.may_open(user, app))
    keys = [due_key(task.due_on, today) for task in tasks]
    sums = tuple(
        (f"{keys.count(key)} {text}", tone)
        for key, text, tone in (
            ("overdue", "überfällig", TONE_OVERDUE),
            ("today", "heute", TONE_SOON),
            ("week", "diese Woche", TONE_PLAIN),
        )
        if keys.count(key)
    )
    items = []
    for task, key in zip(tasks, keys, strict=True):
        parts = []
        if key == "overdue" and task.due_on is not None:
            late = (today - task.due_on).days
            parts.append("fällig seit gestern" if late == 1 else f"fällig seit {late} Tagen")
            chip, tone = "überfällig", TONE_OVERDUE
        elif key == "today":
            chip, tone = "heute", TONE_SOON
        elif task.due_on is not None:
            chip, tone = _day(task.due_on), TONE_PLAIN
        else:
            chip, tone = "ohne Datum", TONE_PLAIN
        parts.append("blockiert" if task.blocked else task.status_title)
        if task.high:
            parts.append("Priorität hoch")
        if task.team:
            parts.append(f"{TERM.one} {task.team}")
        items.append(
            Item(chip, tone, names.plain(task.title), f"/{TASKS_APP}/{task.id}", " · ".join(parts))
        )
    shown, more = _split(items, placement, 3)
    return Content(
        count=len(tasks),
        count_text="offene Aufgaben",
        hot="overdue" in keys,
        sums=sums,
        items=shown,
        more=more,
        link=link,
    )


def _expiring(home: HomeWidgets, user: User, placement: Placement, now: datetime) -> Content:
    today = now.date()
    days = placement.days
    wanted = tuple(s for s in SOURCES if s.app in (CERTIFICATES_APP, LICENSES_APP))
    entries = home.calendar.entries(user, wanted, today, today + timedelta(days=days))
    off = [s.key for s in home.calendar.available(user) if s not in wanted]
    link = ("Im Kalender ansehen", CALENDAR_PAGE + (f"?aus={','.join(off)}" if off else ""))
    own = f", meine {TERM.many}" if teamscope.current() is not None else ""
    stamp = f"nächste {days} Tage{own}"
    if not entries:
        return Content(
            count=0,
            count_text="Abläufe",
            empty=("Nichts läuft ab.", f"In den nächsten {days} Tagen ist nichts eingetragen."),
            link=link,
            stamp=stamp,
        )
    items = [_entry_item(entry, *_ahead(entry.day, today)) for entry in entries]
    shown, more = _split(items, placement, 4)
    return Content(
        count=len(entries),
        count_text="Abläufe",
        hot=any((entry.day - today).days <= 7 for entry in entries),
        items=shown,
        more=more,
        link=link,
        stamp=stamp,
    )


def _entry_item(entry: Entry, chip: str, tone: str) -> Item:
    if entry.every_team:
        team = f"alle {TERM.many}"
    else:
        team = f"{TERM.one} {entry.team}" if entry.team else ""
    if team and team.casefold() in entry.title.casefold():
        team = ""  # Wartung für ein Sachgebiet: Der Titel nennt es schon.
    return Item(chip, tone, entry.title, entry.href, " · ".join(p for p in (entry.kind, team) if p))


def _maintenance(home: HomeWidgets, user: User, placement: Placement, now: datetime) -> Content:
    today = now.date()
    wanted = tuple(s for s in SOURCES if s.app == MONITORING_APP)
    entries = home.calendar.entries(user, wanted, today, today + MAINTENANCE_AHEAD)
    link = ("Wartung", f"/{MONITORING_APP}/silences")
    current = [entry for entry in entries if entry.day == today]
    if current:
        items = [_entry_item(entry, entry.clock or "heute", TONE_PLAIN) for entry in current]
        shown, more = _split(items, placement, 4)
        return Content(
            count=len(current), count_text="Wartungen heute", items=shown, more=more, link=link
        )
    following = next((entry for entry in entries if entry.day > today), None)
    if following is None:
        days = MAINTENANCE_AHEAD.days
        later = f"In den nächsten {days} Tagen ist auch keine eingetragen."
    else:
        clock = f", {following.clock} Uhr" if following.clock else ""
        later = f"Nächste: {_day(following.day)}{clock}, {following.title}"
    return Content(
        count=0,
        count_text="Wartungen heute",
        empty=("Heute ist keine Wartung geplant.", later),
        link=link,
    )


def _alerts(home: HomeWidgets, user: User, placement: Placement, now: datetime) -> Content:
    """Offene Alarme der Server, bei denen der Benutzer Person oder Vertretung ist.

    Ein Alarm gehört über das Label ``server_id`` zu einem Server. Für einen auf Sachgebiete
    Eingeschränkten gilt zusätzlich die Regel der Anwendung Monitoring: nur Alarme mit dem
    Label eines eigenen Sachgebiets (``AlertmanagerClient.alerts``)."""
    zone = home.settings.display_timezone
    link = ("Alle Alarme", f"/{MONITORING_APP}/")
    state = home.alerts.state()
    read = state.read_at.astimezone(zone) if state.read_at else None
    stamp = f"Stand {_clock(read, now)}" if read else ""
    if state.error and read is None:
        return Content(note=f"Die Alarme lassen sich gerade nicht lesen: {state.error}.", link=link)
    note = (
        f"{state.error}. Gezeigt wird der Stand von {_clock(read, now)}."
        if state.error and read
        else ""
    )
    mine = {str(number) for number in OwnerStore(home.database).systems_of(user.id)}
    scope = teamscope.current()
    found = [
        alert
        for alert in without_gone(home.database, state.alerts)
        if alert.labels.get(SERVER_ID_LABEL, "") in mine
        and not alert.acknowledged
        and not alert.inhibited_by
        and (scope is None or scope.allows(alert.labels.get(TEAM_LABEL, "")))
    ]
    if not found:
        if mine:
            empty = ("Keine offenen Alarme.", "Für deine Server liegt gerade nichts vor.")
        else:
            empty = (
                "Keine offenen Alarme.",
                "Du bist bei keinem Server als verantwortliche Person oder Vertretung eingetragen.",
            )
        return Content(
            count=0, count_text="offene Alarme", empty=empty, note=note, link=link, stamp=stamp
        )
    earliest = datetime.min.replace(tzinfo=now.tzinfo)
    found.sort(
        key=lambda a: (_SEVERITY.get(a.severity, ("", "", 9))[2], a.since or earliest, a.name)
    )
    items = []
    for alert in found:
        chip, tone, _ = _SEVERITY.get(alert.severity, (alert.severity or "Alarm", TONE_PLAIN, 9))
        server = alert.labels.get("server", "")
        title = alert.summary
        if server and server.casefold() not in title.casefold():
            title = f"{server}: {title}"
        since = alert.since
        meta = f"seit {_clock(since.astimezone(zone), now)}" if since else ""
        items.append(Item(chip, tone, title, link[1], meta))
    shown, more = _split(items, placement, 4)
    return Content(
        count=len(found),
        count_text="offene Alarme",
        hot=True,
        items=shown,
        more=more,
        note=note,
        link=link,
        stamp=stamp,
    )


WIDGETS: tuple[Widget, ...] = (
    Widget("aufgaben", "Meine Aufgaben", TASKS_APP, (TASKS_APP,), _tasks, 1.0),
    Widget(
        "ablauf",
        "Läuft bald ab",
        CERTIFICATES_APP,
        (CERTIFICATES_APP, LICENSES_APP),
        _expiring,
        1.0,
        has_days=True,
    ),
    Widget(
        "alarme",
        "Alarme meiner Server",
        MONITORING_APP,
        (MONITORING_APP,),
        _alerts,
        ALERT_TIMEOUT,
        ready=lambda settings: settings.monitoring.enabled,
    ),
    Widget(
        "wartung",
        "Wartung heute",
        MONITORING_APP,
        (MONITORING_APP,),
        _maintenance,
        1.0,
        symbol="calendar",
    ),
)
"""Die Bausteine in der Reihenfolge der Vorgabe. Der Schlüssel steht in der Datenbank und
ändert sich nicht mehr."""


class HomeWidgets:
    """Die Bausteine eines Benutzers: für die Startseite (:meth:`views`) und für die Verwaltung
    im Konto (:meth:`order`)."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        calendar: CalendarSources,
        *,
        alerts: AlertBoard | None = None,
        widgets: Sequence[Widget] = WIDGETS,
    ) -> None:
        self.database = database
        self.settings = settings
        self.calendar = calendar
        self.alerts = alerts or AlertBoard(_all_alerts(settings))
        self._widgets = tuple(widgets)
        self.layout = HomeLayoutStore(database, [widget.key for widget in self._widgets])

    def may_open(self, user: User, app: str) -> bool:
        return self.settings.is_enabled(app) and user.can_use(app)

    def allowed(self, user: User) -> dict[str, Widget]:
        """Bausteine, die dieser Benutzer jetzt haben darf, nach Schlüssel."""
        return {
            widget.key: widget
            for widget in self._widgets
            if widget.ready(self.settings) and any(self.may_open(user, app) for app in widget.apps)
        }

    def order(self, user: User) -> OrderView:
        allowed = self.allowed(user)
        stored, customized = self.layout.read(user.id)
        placements = [p for p in stored if p.key in allowed]
        shown = [p for p in placements if not p.hidden]
        return OrderView(
            rows=tuple(
                OrderRow(allowed[p.key], p, index == 0, index == len(shown) - 1)
                for index, p in enumerate(shown)
            ),
            addable=tuple(allowed[p.key] for p in placements if p.hidden),
            customized=customized,
        )

    def views(self, user: User) -> list[WidgetView]:
        """Die Bausteine der Startseite mit Inhalt. Jeder ist einzeln abgesichert."""
        now = utc_now().astimezone(self.settings.display_timezone)
        found = []
        for row in self.order(user).rows:
            widget = row.widget
            started = time.perf_counter()
            try:
                content = widget.load(self, user, row.placement, now)
                view = WidgetView(widget, row.placement, content)
            except Exception as exc:  # ein Baustein darf die Seite nicht kippen
                logger.warning(
                    "Startseite: Baustein %s scheitert (%s)",
                    widget.key,
                    type(exc).__name__,
                    exc_info=True,
                )
                note = f"Dieser Baustein lässt sich gerade nicht laden ({type(exc).__name__})."
                view = WidgetView(widget, row.placement, Content(note=note), failed=True)
            took = time.perf_counter() - started
            if took > widget.budget + 0.5:
                logger.warning("Startseite: Baustein %s brauchte %.1f s", widget.key, took)
            found.append(view)
        return found

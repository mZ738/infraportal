"""Standardseite je Konto (seit 4.7.0): wohin die Anmeldung führt, wenn kein Ziel verlangt war.

Jeder wählt sie unter „Konto“ selbst, in zwei Feldern: die Anwendung, die er öffnen darf, und
eine ihrer Unterseiten aus der Kopfzeile der Anwendung (:func:`start_selection`). Gespeichert wird
ein Pfad aus dieser Liste (``users.start_page``), nie eine frei eingegebene Adresse. Geprüft
wird zweimal gegen die Liste des Benutzers: beim Speichern (``web/account.py``) und bei der
Anmeldung (``web/auth.py``). Darf er die Seite nicht mehr öffnen oder gibt es sie nicht mehr,
führt die Anmeldung zur Startseite.

Die Unterseiten stehen sonst nur als Knöpfe in der ``base.html`` jeder Anwendung, mit Bedingungen,
die erst die Anwendung kennt. :data:`SUB_PAGES` nennt deshalb die Knöpfe, die ohne weitere
Einrichtung für eine Rolle immer da sind; ``tests/kern/test_standardseite.py`` hält die Liste an
den Vorlagen fest (jeder Eintrag steht dort so, jeder Knopf dort ist eingetragen oder begründet
ausgenommen) und öffnet jede angebotene Seite mit jeder Rolle.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..config import (
    AD_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    LICENSES_APP,
    MONITORING_APP,
    REPORTS_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
    AppConfig,
)
from ..repository import User
from ..team_term import filled

READ = "read"
"""Wer die Anwendung öffnen darf, auch „Nur-Lesen“."""
WRITE = "write"
"""Nur mit der Rolle „Benutzer“ in der Anwendung (oder als Admin)."""
ADMIN = "admin"
"""Nur Admins."""


@filled("title")
@dataclass(frozen=True)
class SubPage:
    """Eine Unterseite einer Anwendung, wie sie in deren Kopfzeile steht."""

    path: str
    """Pfad unter der Anwendung, z. B. ``/special``."""
    title: str
    need: str = READ
    with_app: str = ""
    """Weitere Anwendung, die der Benutzer dafür öffnen dürfen muss (Berichte)."""


SUB_PAGES: dict[str, tuple[SubPage, ...]] = {
    CERTIFICATES_APP: (
        SubPage("/kalender", "Kalender"),
        SubPage("/laufzeiten", "Laufzeiten"),
        SubPage("/csr", "CSR-Vorlage"),
    ),
    FIREWALL_APP: (SubPage("/matrix", "Matrix"), SubPage("/regelcheck", "Regel-Check")),
    AD_APP: (SubPage("/orders", "Aufträge"),),
    SYSTEMS_APP: (
        SubPage("/patches", "Patches"),
        SubPage("/reifegrad", "Reifegrad"),
        SubPage("/software", "Anwendung suchen"),
        SubPage("/runtimes", "Laufzeiten"),
        SubPage("/dependencies", "Abhängigkeiten"),
        SubPage("/connections", "Verbindungen"),
        SubPage("/vergleich", "Server vergleichen"),
    ),
    SOFTWARE_APP: (
        SubPage("/updates", "Verfügbare Updates"),
        SubPage("/soll", "Soll/Ist"),
        SubPage("/jobs", "Installationen"),
    ),
    MONITORING_APP: (
        SubPage("/acknowledged", "Quittiert"),
        SubPage("/probes", "Erreichbarkeit"),
        SubPage("/push", "Gemeldete Prüfungen"),
        SubPage("/availability", "Verfügbarkeit"),
        SubPage("/statistics", "Alarmstatistik"),
        SubPage("/silences", "Wartung"),
        SubPage("/runbooks", "Runbooks"),
        SubPage("/receivers", "Ziele"),
        SubPage("/status", "Zustand"),
    ),
    VULNERABILITIES_APP: (
        SubPage("/findings", "Funde"),
        SubPage("/hosts", "Server"),
        SubPage("/plugins", "Schwachstellen"),
        SubPage("/runs", "Abrufe"),
    ),
    SAP_APP: (
        SubPage("/tagescheck", "Tagescheck"),
        SubPage("/softwarestand", "Softwarestand"),
        SubPage("/alerts", "Meldungen"),
        SubPage("/reports", "Berichte"),
    ),
    TICKETS_APP: (
        SubPage("/orders", "Angelegt"),
        SubPage("/templates", "Formularvorlagen"),
        SubPage("/special", "Spezialfunktionen", WRITE),
        SubPage("/check", "Epics und Prüfung", ADMIN),
    ),
    # Die Reiter der Berichte (reports/web/app.py, tabs); „Übersicht“ ist die Anwendung selbst.
    REPORTS_APP: (
        SubPage("/zusammenfassung", "Management-Summary"),
        SubPage("/schwachstellen", "Schwachstellen", with_app=VULNERABILITIES_APP),
        SubPage("/tickets", "Tickets", with_app=TICKETBOARD_APP),
    ),
    AUTOMIC_APP: (
        SubPage("/runs", "Läufe"),
        SubPage("/jobs", "Jobs"),
        SubPage("/ranglisten", "Ranglisten"),
        SubPage("/start", "Starten"),
        SubPage("/fetches", "Abrufe"),
    ),
    LICENSES_APP: (
        SubPage("/licenses", "Lizenzen"),
        SubPage("/pools", "Pools"),
        SubPage("/credentials", "Zugänge"),
        SubPage("/konten", "Konten ohne Zugang", with_app=SYSTEMS_APP),
        SubPage("/fetches", "Abrufe"),
    ),
    # „Meine Aufgaben“ ist die Anwendung selbst.
    TASKS_APP: (
        SubPage("/board", "{TERM.one}"),
        SubPage("/templates", "Vorlagen"),
        SubPage("/archive", "Archiv"),
    ),
    DOCS_APP: (SubPage("/produkte", "Produkte"),),
    GIT_APP: (SubPage("/tokens", "Meine Token"),),
    SAPPACKAGES_APP: (SubPage("/lists", "Listen"), SubPage("/systems", "Systeme")),
}
"""Unterseiten je Anwendung, in der Reihenfolge der Kopfzeile. Nicht hier: Knöpfe, die etwas
anlegen, die das Portal verlassen (Grafana, AWI) oder die es nur mit einer eingerichteten
Anbindung gibt (Überwachung und Tickets im Zertifikatsinventar, Portprüfung)."""

MAX_START_PAGE = 200


@dataclass(frozen=True)
class StartChoice:
    path: str
    """Wert der Auswahl und Ziel der Weiterleitung, z. B. ``/tickets/special``."""
    title: str


@dataclass(frozen=True)
class StartGroup:
    """Eine Anwendung in der Auswahl: zuerst sie selbst, dann ihre Unterseiten."""

    title: str
    choices: tuple[StartChoice, ...]

    @property
    def path(self) -> str:
        """Die Anwendung selbst, z. B. ``/tickets/``: Wert im Feld „Anwendung“."""
        return self.choices[0].path

    @property
    def pages(self) -> tuple[StartChoice, ...]:
        """Die Unterseiten: Auswahl im Feld „Unterseite“."""
        return self.choices[1:]


def _may_open(user: User, app_id: str, page: SubPage, visible: frozenset[str]) -> bool:
    if page.with_app and page.with_app not in visible:
        return False
    if page.need == ADMIN:
        return user.is_admin
    if page.need == WRITE:
        return user.within(app_id).can_write
    return True


def start_choices(user: User, apps: Iterable[AppConfig]) -> tuple[StartGroup, ...]:
    """Was dieser Benutzer als Standardseite wählen kann. ``apps`` sind die eingeschalteten
    Anwendungen (``Settings.apps``); eine ausgeschaltete oder nicht freigegebene fehlt ganz."""
    allowed = tuple(app for app in apps if user.can_use(app.id))
    visible = frozenset(app.id for app in allowed)
    groups = []
    for app in allowed:
        pages = (
            StartChoice(app.path + page.path, page.title)
            for page in SUB_PAGES.get(app.id, ())
            if _may_open(user, app.id, page, visible)
        )
        groups.append(StartGroup(app.title, (StartChoice(app.path + "/", app.title), *pages)))
    return tuple(groups)


def start_title(user: User, apps: Iterable[AppConfig], path: str) -> str | None:
    """Beschriftung der gewählten Seite („Tickets: Spezialfunktionen“); None, wenn ``path``
    nicht in der Auswahl dieses Benutzers steht. Leer ist immer erlaubt: die Startseite."""
    if not path:
        return "Startseite"
    for group in start_choices(user, apps):
        for choice in group.choices:
            if choice.path == path:
                own = choice.title == group.title
                return group.title if own else f"{group.title}: {choice.title}"
    return None


INVALID = "start_page_invalid"
MISMATCH = "start_page_mismatch"


def start_selection(
    user: User, apps: Iterable[AppConfig], app: str, page: str
) -> tuple[str, str | None]:
    """Setzt die beiden Felder der Konto-Seite zu einem Pfad zusammen: ``app`` ist der Pfad
    der Anwendung (leer: Startseite), ``page`` der Pfad einer ihrer Unterseiten (leer: die
    Anwendung selbst). Liefert ``(Pfad, None)`` oder ``("", Meldung)``: :data:`MISMATCH`, wenn
    beide Werte für sich zur Auswahl stehen, aber nicht zusammengehören (ohne JavaScript zeigt
    das zweite Feld die Unterseiten aller Anwendungen), sonst :data:`INVALID`."""
    if not app and not page:
        return "", None
    groups = start_choices(user, apps)
    own = next((group for group in groups if group.path == app), None)
    if app and own is None:
        return "", INVALID
    if own is not None and not page:
        return own.path, None
    if own is not None and any(choice.path == page for choice in own.pages):
        return page, None
    known = any(choice.path == page for group in groups for choice in group.pages)
    return "", MISMATCH if known else INVALID


def start_target(user: User, apps: Iterable[AppConfig], stored: str) -> str | None:
    """Ziel nach der Anmeldung: die gespeicherte Seite, wenn der Benutzer sie heute wählen
    könnte, sonst None (Startseite)."""
    if not stored or start_title(user, apps, stored) is None:
        return None
    return stored

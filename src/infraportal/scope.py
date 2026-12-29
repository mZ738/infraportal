"""Was die Anmeldung des Portals an die Module weitergibt (im ASGI-Scope)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .config import CERTIFICATES_APP, LICENSES_APP, MONITORING_APP, TASKS_APP

SESSION_SCOPE_KEY = "portal.session"
NAV_SCOPE_KEY = "portal.nav"


@dataclass(frozen=True)
class NavApp:
    title: str
    href: str
    id: str = ""
    group: str = ""


@dataclass(frozen=True)
class NavGroup:
    name: str
    apps: tuple[NavApp, ...]


CALENDAR_PAGE = "/calendar"
CALENDAR_APPS = (CERTIFICATES_APP, LICENSES_APP, MONITORING_APP, TASKS_APP)
"""Anwendungen, aus denen der Kalender des Portals seine Einträge nimmt, in der
Reihenfolge der Knöpfe dort (web/calendar_sources.py)."""

FLAT_NAV_LIMIT = 4
"""Bis zu so vielen Anwendungen stehen sie einzeln in der Leiste, darüber nach Gruppen."""


@dataclass(frozen=True)
class PortalNav:
    """Tab-Leiste oberhalb aller Seiten."""

    home: str
    logout: str
    suggestions: str
    api: str
    info: str
    account: str
    version: str
    admin: str | None
    can_write: bool
    csrf_token: str
    apps: tuple[NavApp, ...]
    logo: str = "/-/static/favicon.svg"
    asset_version: str = ""
    about: str | None = None
    """Offene Seite „Hinweise“ (seit 3.1.0); None, solange dort nichts hinterlegt ist."""
    environment: str = ""
    """Kennzeichen der Umgebung für die Fußzeile (seit 3.1.0)."""
    theme: str = ""
    """Design des Kontos (seit 3.16.0): light, grey, dark; leer = dem System folgen."""
    accent: str = ""
    """Akzentfarbe des Kontos (seit 4.10.0, appearance.py); leer = Blau. Steht als data-accent
    am <html>."""
    motion: str = ""
    """Bewegung (seit 4.10.0): off schaltet Einblenden und Anheben ab (data-motion am <html>)."""
    background: str = ""
    """Designs mit Hintergrundbild für dieses Konto, durch Leerzeichen getrennt (seit 3.53.0);
    leer = keins. Steht als data-bg am <html>, base.css wählt danach das Bild."""
    background_source: str = ""
    """Wahl im Konto: leer = Bild der Verwaltung, bundled = mitgeliefertes Bild (data-bg-src)."""
    notifications: str | None = None
    """Mein Konto → Benachrichtigungen (seit 3.44.0); None ohne die Anwendung Monitoring."""
    subscription_count: int = 0
    """Eigene eingeschaltete Abonnements, für die Glocke in der Kopfzeile."""
    notification_hint: Callable[[str], object] | None = None
    """Hinweis der Anwendung auf fehlende Abonnements (web/notification_nav.py) oder None.
    Eine Funktion, weil nur die Startseite einer Anwendung fragt; sie bekommt den Wert von
    ``?abo=`` der Adresse."""
    bells: frozenset[str] = frozenset()
    """Mit der Glocke abonnierte Einträge als ``Bereich:Art:Kennung`` (Abonnement mit genau
    diesem einen Eintrag; die Glocke meldet es wieder ab)."""
    bell_covered: frozenset[str] = frozenset()
    """Einträge, die ein Abonnement mit mehreren Einträgen trifft (Glocke gefüllt, ohne Knopf)."""
    news: str = "/news"
    """Neuigkeiten des Portals: Ziel des runden Knopfs links in der Leiste."""
    news_unread: int = 0
    """Beiträge, die der Benutzer sehen darf und noch nicht gesehen hat (news.py)."""
    team_requests: str = "/account/anfragen"
    """Seite „Anfragen“: offene Anfragen auf ein Sachgebiet (web/team_requests.py)."""
    team_requests_open: int = 0
    """Offene Anfragen, über die der Benutzer entscheiden darf; die Leiste zeigt den Einstieg
    nur, solange es welche gibt."""
    update_notice: str = ""
    """Ankündigung des automatischen Updates, Streifen unter der Leiste (web/auto_update.py)."""
    bell_areas: frozenset[str] = frozenset()
    """Bereiche, die ein Abonnement ohne Auswahl und Filter ganz trifft (Glocke gefüllt, ohne
    Abmelden am Eintrag)."""

    @property
    def calendar(self) -> str | None:
        """Kalender des Portals: Ziel des Symbols in der Leiste; None, wenn der Benutzer
        keine der Anwendungen öffnen darf, aus denen er sich speist."""
        return CALENDAR_PAGE if any(app.id in CALENDAR_APPS for app in self.apps) else None

    @property
    def groups(self) -> tuple[NavGroup, ...]:
        """Die Anwendungen nach Gruppe (seit 3.16.0), Gruppen in der Reihenfolge der Leiste."""
        found: dict[str, tuple[str, list[NavApp]]] = {}
        for app in self.apps:
            found.setdefault(app.group.casefold(), (app.group, []))[1].append(app)
        return tuple(NavGroup(name, tuple(members)) for name, members in found.values())

    @property
    def grouped(self) -> bool:
        """Aufklappmenüs statt einzelner Einträge: erst, wenn es sich lohnt."""
        return len(self.apps) > FLAT_NAV_LIMIT and len(self.groups) > 1

"""Reiter „Was bekomme ich?“: je Anwendung, was ankommt, warum, wohin und wie oft.

Eine Zeile je Anwendung, die die Person öffnen darf, dazu eine für Konto und Portal. Die Texte
stehen ohne Anrede, denn Admins sehen denselben Reiter bei einem Benutzer. Alarme und Ereignisse
beschreibt ``reception.py``; Nachrichten der Anwendungen Aufgaben, Dokumentation und Git, die das
Portal selbst an das Standardziel schickt, zählt diese Datei auf. **Verschickt eine Anwendung eine
neue Art Nachricht, gehört sie hierher.** Was in keinem Zweig von ``_app`` steht, verschickt keine.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..config import (
    AUTOMIC_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    GIT_APP,
    REPORTS_APP,
    SYSTEMS_APP,
    TASKS_APP,
)
from ..db import utc_now
from ..devopsaccounts import DevopsAccount
from ..monitoring.rules import AREA_AUTOMIC
from ..team_term import TERM
from .areas import AREAS, Area
from .owner_levels import LEVEL_CRITICAL, LEVEL_OFF
from .quickchoice import HiddenHints, QuickChoice, quick_choice
from .reception import SERVER_APPS, Reception
from .report_abo import ReportAbo
from .store import MODE_NOW, Subscription, UserReceiver

OWN_SERVERS = {
    SYSTEMS_APP: "Alarme {servers}",
    CERTIFICATES_APP: "Alarme zu Zertifikaten auf {servers}",
    AUTOMIC_APP: "Alarme zu Automic auf {servers}",
}


@dataclass(frozen=True)
class PersonalSources:
    """Was andere Teile des Portals über eine Person wissen; None, wenn es das nicht gibt."""

    watched_docs: Callable[[int], int] | None = None
    watched_repos: Callable[[int], int] | None = None
    devops_token: Callable[[int], DevopsAccount | None] | None = None
    """Eigenes Zugriffstoken für Azure DevOps; nur gesetzt, wenn an den Ablauf erinnert wird."""


@dataclass(frozen=True)
class Link:
    text: str
    href: str


@dataclass(frozen=True)
class Message:
    """Eine Art Nachricht, die ankommt."""

    what: str
    reason: str
    target: str
    rhythm: str
    link: Link | None = None


@dataclass(frozen=True)
class Missing:
    """Etwas, das nicht ankommt, und warum."""

    text: str
    link: Link | None = None


@dataclass(frozen=True)
class AppRow:
    key: str
    title: str
    href: str = ""
    messages: tuple[Message, ...] = ()
    missing: tuple[Missing, ...] = ()
    quick: QuickChoice | None = None
    hidden: bool = False
    """Der Hinweis auf der Startseite der Anwendung ist ausgeblendet."""

    @property
    def silent(self) -> bool:
        """Die Anwendung verschickt keine persönlichen Nachrichten."""
        return not self.messages and not self.missing


@dataclass
class _Row:
    messages: list[Message] = field(default_factory=list)
    missing: list[Missing] = field(default_factory=list)
    quick: QuickChoice | None = None


def target_text(receiver: UserReceiver) -> str:
    return f"„{receiver.name}“ ({receiver.kind_title})"


def target_problem(reception: Reception) -> str:
    """Was am Standardziel fehlt, als Satz; leer, wenn es zustellt."""
    found = reception.default
    if not reception.receivers:
        return "Es gibt noch kein Ziel. Bis eines angelegt ist, kommt nichts an."
    if found is None:
        rest = "Nachrichten ohne Abonnement kommen nicht an."
        return f"Kein Ziel ist als Standard gewählt. {rest}"
    if not found.enabled:
        rest = "Was dorthin geht, kommt nicht an."
        return f"Das Standardziel „{found.name}“ ist ausgeschaltet. {rest}"
    return ""


def subscription_text(item: Subscription) -> str:
    """„Zertifikate, nur kritisch, nur Team Basis“."""
    area = AREAS[item.area]
    parts = [area.title]
    if not area.event:
        parts.append(item.severity_title)
    if item.objects:
        count = len(item.objects)
        parts.append("nur ein ausgewählter Eintrag" if count == 1 else f"nur {count} Einträge")
    if item.tenants:
        parts.append(f"nur Mandanten {', '.join(item.tenants)}")
    if item.team:
        parts.append(f"nur {TERM.one} {item.team}")
    elif item.owner_teams is not None:
        parts.append(f"nur eigene {TERM.many} ({', '.join(item.owner_teams) or 'keine'})")
    return ", ".join(parts)


class Overview:
    """Baut die Zeilen für eine Person."""

    def __init__(
        self,
        reception: Reception,
        hidden: HiddenHints,
        personal: PersonalSources,
        *,
        base: str,
        weekly: str,
        task_prefs: Any,
        task_tickets: bool,
        report_abos: Sequence[ReportAbo] | None,
    ) -> None:
        self.reception = reception
        self.hidden = hidden.of(reception.user_id)
        self.personal = personal
        self.base = base
        self.weekly = weekly
        self.task_prefs = task_prefs
        self.task_tickets = task_tickets
        self.report_abos = report_abos

    def rows(self) -> list[AppRow]:
        settings = self.reception.settings
        rows = [
            self._app(app.id, app.title, app.path + "/")
            for app in settings.apps
            if self.reception.recipient.can_see(app.id)
        ]
        account = self._account()
        if account is not None:
            rows.append(account)
        return sorted(rows, key=lambda row: row.silent)

    # -- je Anwendung ---------------------------------------------------------------------------

    def _app(self, app_id: str, title: str, href: str) -> AppRow:
        row = _Row()
        areas = self.reception.areas(app_id)
        if app_id in SERVER_APPS:
            self._servers(row, app_id)
        self._areas(row, app_id, areas)
        if app_id == TASKS_APP:
            self._tasks(row)
        elif app_id == DOCS_APP:
            self._docs(row)
        elif app_id == GIT_APP:
            self._git(row)
        elif app_id == REPORTS_APP:
            self._reports(row)
        return AppRow(
            key=app_id,
            title=title,
            href=href,
            messages=tuple(row.messages),
            missing=tuple(row.missing),
            quick=row.quick,
            hidden=app_id in self.hidden and bool(areas),
        )

    def _areas(self, row: _Row, app_id: str, areas: Iterable[Area]) -> None:
        reception = self.reception
        fresh: list[Area] = []
        for area in areas:
            items = reception.of([area])
            for item in items:
                text = subscription_text(item)
                link = Link("Ändern", f"{self.base}/subscriptions/{item.id}")
                obstacle = reception.obstacle(item)
                if obstacle:
                    row.missing.append(Missing(f"{text}: {obstacle}", link))
                    continue
                receiver = next(r for r in reception.receivers if r.id == item.user_receiver_id)
                row.messages.append(
                    Message(
                        text, "Abonnement", target_text(receiver), self._rhythm(item, area), link
                    )
                )
            if items:
                continue
            if area.key in reception.reporting:
                fresh.append(area)
                row.missing.append(Missing(f"{area.title}: nicht abonniert"))
            else:
                row.missing.append(
                    Missing(f"{area.title}: meldet in dieser Installation derzeit nichts")
                )
        if fresh:
            row.quick = quick_choice(reception, app_id, fresh)

    def _rhythm(self, item: Subscription, area: Area) -> str:
        if area.event:
            return "sofort, eine Nachricht je Abruf mit neuen Funden"
        if item.mode != MODE_NOW:
            return f"wöchentlich gesammelt ({self.weekly})"
        return self._alarm_rhythm(critical_only=item.min_severity == "critical")

    def _alarm_rhythm(self, *, critical_only: bool) -> str:
        config = self.reception.settings.monitoring
        text = f"sofort; solange offen: kritisch alle {config.repeat_critical_minutes} Minuten"
        return (
            text if critical_only else f"{text}, Warnung alle {config.repeat_warning_hours} Stunden"
        )

    def _servers(self, row: _Row, app_id: str) -> None:
        """Alarme der Server, für die die Person verantwortlich ist."""
        reception = self.reception
        link = Link("Stufe ändern", f"{self.base}#meine-server")
        if reception.level == LEVEL_OFF:
            if app_id == SYSTEMS_APP:
                row.missing.append(Missing("Alarme eigener Server: ausgeschaltet", link))
            return
        count = reception.servers
        if not count or not any(
            area.key in reception.reporting for area in reception.areas(app_id)
        ):
            return
        servers = "eines eigenen Servers" if count == 1 else f"{count} eigener Server"
        if app_id != SYSTEMS_APP:
            servers = "einem eigenen Server" if count == 1 else f"{count} eigenen Servern"
        critical = reception.level == LEVEL_CRITICAL
        what = OWN_SERVERS[app_id].format(servers=servers)
        if app_id == SYSTEMS_APP and AREA_AUTOMIC in reception.reporting:
            what += " und der Automic-Läufe darauf"
        if critical:
            what += ", nur kritisch"
        self._personal(
            row,
            what,
            "verantwortlich für den Server (Person oder Vertretung)",
            self._alarm_rhythm(critical_only=critical),
            link,
        )

    def _personal(
        self, row: _Row, what: str, reason: str, rhythm: str, link: Link | None = None
    ) -> None:
        """Nachricht an das Standardziel; ohne kommt sie nicht an."""
        target = self.reception.target
        if target is None:
            goal = Link("Ziele", f"{self.base}#ziele")
            row.missing.append(Missing(f"{what}: kein eingeschaltetes Standardziel", goal))
        else:
            row.messages.append(Message(what, reason, target_text(target), rhythm, link))

    def _tasks(self, row: _Row) -> None:
        prefs = self.task_prefs
        if prefs is None:
            return
        link = Link("Einstellen", f"{self.base}#aufgaben")
        time = self.reception.settings.tasks_daily_time
        daily = "Tagesübersicht der eigenen Aufgaben"
        assign = "Zuweisung, Mitwirkung oder Erwähnung in einer Aufgabe"
        tickets = "Eigene Tickets aus Azure DevOps in der Tagesübersicht"
        if prefs.daily:
            self._personal(
                row, daily, "automatisch, wenn etwas ansteht", f"werktags um {time} Uhr", link
            )
        else:
            row.missing.append(Missing(f"{daily}: ausgeschaltet", link))
        if prefs.assign:
            self._personal(row, assign, "automatisch", "sofort", link)
        else:
            row.missing.append(Missing(f"{assign}: ausgeschaltet", link))
        if self.task_tickets:
            if prefs.tickets and prefs.daily:
                self._personal(
                    row,
                    tickets,
                    "eingeschaltet, mit eigenem Zugriffstoken",
                    f"werktags um {time} Uhr",
                    link,
                )
            else:
                row.missing.append(Missing(f"{tickets}: ausgeschaltet", link))

    def _docs(self, row: _Row) -> None:
        if self.personal.watched_docs is None:
            return
        count = self.personal.watched_docs(self.reception.user_id)
        if count:
            what = "einem beobachteten Dokument" if count == 1 else f"{count} beobachteten"
            text = f"Änderungen an {what}" + ("" if count == 1 else " Dokumenten")
            self._personal(row, text, "Dokument beobachtet", "sofort")
        else:
            row.missing.append(
                Missing(
                    "Änderungen an Dokumenten: keines beobachtet (Knopf „Beobachten“ im Dokument)"
                )
            )
        self._personal(
            row,
            "Gemeldete Fehler und Änderungsanträge",
            f"automatisch, je nachdem: zuständig für das Dokument, Leitung des {TERM.genitive}"
            " oder selbst einen Antrag gestellt",
            "sofort",
        )

    def _git(self, row: _Row) -> None:
        if self.personal.watched_repos is None:
            return
        count = self.personal.watched_repos(self.reception.user_id)
        if count:
            where = "einem Repository" if count == 1 else f"{count} Repositorys"
            self._personal(
                row,
                f"Neue Stände und Merge Requests in {where}",
                "Repository beobachtet",
                "sofort",
            )
        else:
            row.missing.append(
                Missing(
                    "Neue Stände und Merge Requests: kein Repository beobachtet"
                    " (Knopf „Beobachten“ im Repository)"
                )
            )

    def _reports(self, row: _Row) -> None:
        if self.report_abos is None:
            return
        link = Link("Ändern", f"{self.base}#berichte")
        for abo in self.report_abos:
            receiver = next((r for r in self.reception.receivers if r.id == abo.receiver_id), None)
            text = abo.report_title + (f", nur {TERM.one} {abo.team}" if abo.team else "")
            if not abo.enabled:
                row.missing.append(Missing(f"{text}: Das Abo ist ausgeschaltet.", link))
            elif receiver is None or not receiver.enabled:
                row.missing.append(
                    Missing(f"{text}: Das Ziel „{abo.receiver_name}“ ist ausgeschaltet.", link)
                )
            else:
                row.messages.append(
                    Message(
                        text, "Abo eines Berichts", target_text(receiver), abo.cadence_title, link
                    )
                )
        if not self.report_abos:
            row.missing.append(Missing("Berichte: keiner abonniert", Link("Abonnieren", link.href)))

    # -- Konto und Portal -----------------------------------------------------------------------

    def _account(self) -> AppRow | None:
        row = _Row()
        if self.personal.devops_token is not None:
            token = self.personal.devops_token(self.reception.user_id)
            what = "Ablauf des eigenen Zugriffstokens für Azure DevOps"
            if token is not None:
                self._token(row, what, token.expires_on)
        if self.reception.recipient.is_admin and self.reception.settings.auto_update.available:
            self._personal(
                row,
                "Ergebnis eines automatischen Updates",
                "automatisch für alle Admins",
                "nach jedem Update",
            )
        if not row.messages and not row.missing:
            return None
        return AppRow("konto", "Konto und Portal", "", tuple(row.messages), tuple(row.missing))

    def _token(self, row: _Row, what: str, expires_on: date | None) -> None:
        if expires_on is None:
            row.missing.append(Missing(f"{what}: kein Ablaufdatum hinterlegt"))
            return
        if expires_on < utc_now().astimezone(self.reception.settings.display_timezone).date():
            row.missing.append(Missing(f"{what}: am {expires_on:%d.%m.%Y} abgelaufen"))
            return
        self._personal(
            row,
            what,
            f"eigenes Zugriffstoken, läuft am {expires_on:%d.%m.%Y} ab",
            "14 und 3 Tage vorher und am Ablauftag",
        )

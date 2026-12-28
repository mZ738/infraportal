"""Konstanten und Hilfsfunktionen, die mehrere Module der Portal-Oberfläche brauchen."""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from fastapi import Request

from ..config import (
    DOCS_APP,
    GIT_APP,
    KNOWN_APPS,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    Settings,
)
from ..dates import parse_day
from ..repository import APP_ROLE_NONE, ROLE_ADMIN, Repository, UserRow
from ..runtime_settings import MAX_LIST_LENGTH
from ..setup_code import clear_code, ensure_code
from ..team_term import Titles

# Ein Name für alle Module der Oberfläche: Protokolle und Tests kennen ihn seit jeher so.
logger = logging.getLogger("infraportal.web")


_PACKAGE_DIR = Path(__file__).parent.parent


_SESSION_COOKIE = "portal_session"
_SECURE_SESSION_COOKIE = "__Host-portal_session"


def session_cookie_name(secure: bool) -> str:
    """Name des Sitzungs-Cookies; über HTTPS mit dem Vorsatz ``__Host-`` (seit 2.10.0).

    Den Vorsatz nimmt der Browser nur mit ``Secure``, ``Path=/`` und ohne ``Domain`` an: Eine
    andere Anwendung unter derselben Domäne kann das Cookie dann nicht überschreiben. Ohne
    HTTPS (``COOKIE_SECURE=false``) geht der Vorsatz nicht, dort bleibt der alte Name.
    """
    return _SECURE_SESSION_COOKIE if secure else _SESSION_COOKIE


_SESSION_STATE_KEY = "portal_session"


# Ein Listenfeld der Einstellungen darf MAX_LIST_LENGTH Zeichen haben. Gezählt wird das Feld im
# Formular kodiert: ein Umlaut als 6 Bytes (%C3%A4), ein Zeilenumbruch als 6 (%0D%0A), im
# äußersten Fall 12 je Zeichen. Bis 1.44 lag die Grenze bei 4096 Bytes, lange Listen scheiterten.
_SETTINGS_PART_BYTES = 12 * MAX_LIST_LENGTH + 1024


_LOGIN_CSRF_COOKIE = "portal_login_csrf"


_STATIC_PREFIX = "/-/static"


# Aus der Liste der Anwendungen abgeleitet: eine neue Anwendung braucht hier keinen Eintrag.
_STATIC_PATHS = (_STATIC_PREFIX + "/", *(f"{app.path}/static/" for app in KNOWN_APPS))


_MAX_NEXT_LENGTH = 2000


_MAX_PARALLEL_PASSWORD_CHECKS = 4


_MAX_ADD_FORM_BYTES = 64 * 1024


_AUDIT_PAGE_SIZE = 200


_USERS_PAGE_SIZE = 20


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# Diese Wege dürfen alle Rollen, und sie schreiben genauere Einträge selbst.
_SELF_AUDITED_PATHS = frozenset(
    {"/login", "/logout", "/account/password", "/account/sessions/end", "/setup"}
)


# POST nur, weil die Eingabe nicht in die Adresse gehört; ändert nichts, ohne Protokoll.
# Wer die Anwendung nicht nutzen darf, scheitert trotzdem an ihrer Anmeldung (SessionGate).
# /news/panel liefert die Leiste der Neuigkeiten und merkt nur beim Aufrufer selbst, dass er
# sie gesehen hat (web/news.py): für jede Rolle, ohne Zeile im Protokoll je Öffnen.
_READ_ONLY_POSTS = frozenset({"/adperm/resolve", "/news/panel"})


# Seit 3.47.0: An Aufgaben, für die er verantwortlich ist, darf
# „Nur-Lesen“ den Status ändern; dort und an Aufgaben, an denen er mitwirkt, Punkte abhaken,
# kommentieren und den Fortschritt setzen. Der AccessGuard lässt genau diese Wege mit Nur-Lesen
# durch (Zugriff auf die Anwendung braucht es weiter, das Protokoll bleibt); ob er verantwortlich
# ist oder mitwirkt, prüft die Anwendung (tasks/web/actions.py).
_ASSIGNEE_POSTS = tuple(
    re.compile(f"/{TASKS_APP}/[0-9]+/{rest}")
    for rest in (
        "status",
        "progress",
        "checklist/[0-9]+/toggle",
        "comments",
        "comments/[0-9]+/delete",
        # Seit 3.51.0: Ticketnummern von Hand vermerken und den Vermerk entfernen.
        "tickets",
        "tickets/[0-9]+/delete",
        # Seit 3.65.0: blockieren wie den Status ändern (verantwortliche Person).
        "blocked",
    )
)


def assignee_post(path: str) -> bool:
    return any(pattern.fullmatch(path) for pattern in _ASSIGNEE_POSTS)


def leader_post(path: str, lead_teams: tuple[str, ...]) -> bool:
    """Seit 3.51.0: Wer ein Sachgebiet leitet, darf in Aufgaben auch mit „Nur-Lesen“ anlegen,
    zuweisen und bearbeiten. Der AccessGuard lässt dafür die Wege der Anwendung Aufgaben
    durch; ob es das eigene Sachgebiet ist, prüft die Anwendung (tasks/web)."""
    if not lead_teams:
        return False
    # Seit 3.52.0 auch in der Dokumentation: Ordner einstellen und über Anträge entscheiden.
    # Seit 4.4.0 in der Ticket-Übersicht: Personen abrufen (in Azure DevOps nur lesend).
    return path.startswith(f"/{TASKS_APP}/") or _LEAD_POSTS.fullmatch(path) is not None


_LEAD_POSTS = re.compile(
    f"/{DOCS_APP}/(settings|change/[0-9]+)|/{TICKETBOARD_APP}/(personen|export[.]csv)"
)
# Seit 3.52.0: Rückmeldung zu einem Dokument gibt jeder, der es lesen darf, auch „Nur-Lesen“:
# Fehler melden, „hilfreich?“ und Beobachten. Am Dokument ändert das nichts.
_READER_POSTS = re.compile(f"/{DOCS_APP}/(report|vote|watch)/[0-9]+")


# Seit 3.53.0 (Anwendung Git): Ein eigenes Token anlegen und widerrufen und ein Repository
# beobachten darf auch „Nur-Lesen“. Ein Token, das schreibt, bekommt er dort nicht (git/web.py).
_GIT_READER_POSTS = re.compile(
    f"/{GIT_APP}/(tokens/new|tokens/[0-9]+/revoke|r/[a-z0-9][a-z0-9._-]*/watch)"
)


# Seit 3.64.0: Das eigene Konto pflegt jede Rolle, auch „Nur-Lesen“: Darstellung, Abonnements,
# eigene Ziele und die Schalter der Aufgaben unter Mein Konto → Benachrichtigungen. Die Formulare
# waren dafür immer vorgesehen (Klasse ``keep-writable``), der AccessGuard wies sie aber ab.
# Diese Wege ändern nur Daten des angemeldeten Benutzers; fremde Konten pflegt /admin.
# Seit 3.68.0 auch der eigene Link eines Kalender-Abos (web/calendar_feed.py), seit 4.6.0 das
# eigene Konto in Azure DevOps (web/account_devops.py), seit 4.7.0 die eigene Standardseite
# (web/account.py), seit 4.10.0 die Bausteine der eigenen Startseite (web/home_page.py). Dazu
# das eigene Zugriffstoken für Azure DevOps: Das Konto dort liest das Portal nur noch mit dem
# Token, und zuweisen lässt sich auch, wer nur liest. Seit 4.10.0 der Einrichtungs-Dialog
# (web/setup_wizard.py): dieselben eigenen Angaben, Schritt für Schritt. Dazu die Anfrage auf
# ein Sachgebiet und die Entscheidung der Mitglieder darüber (web/team_requests.py).
_OWN_ACCOUNT_POSTS = re.compile(
    r"/account/(theme|start-page|startseite/[a-z]+|devops(-name)?|notifications/[A-Za-z0-9/_-]+"
    r"|kalender/[a-z]+(/loeschen)?|setup/[a-z]+|team/[a-z]+|anfragen/[a-z]+)"
)


def own_account_post(path: str) -> bool:
    return _OWN_ACCOUNT_POSTS.fullmatch(path) is not None


# Was „Meine Aufgaben“ zeigt (Aufgaben, Tickets aus Azure DevOps, beides), ist eine eigene
# Einstellung des angemeldeten Benutzers, wie die unter Mein Konto: auch für „Nur-Lesen“.
_TASK_READER_POSTS = frozenset({f"/{TASKS_APP}/content"})


def reader_post(path: str) -> bool:
    return (
        _READER_POSTS.fullmatch(path) is not None
        or _GIT_READER_POSTS.fullmatch(path) is not None
        or path in _TASK_READER_POSTS
    )


# Seit 3.51.0: Einen Dienst starten und den Server neu starten darf jeder Benutzer der
# Anwendung Server / Systeme anstoßen, auch „Nur-Lesen“. Beide Formulare verlangen ein
# Konto mit lokalen Administratorrechten auf dem Server und sein Passwort; ob jemand
# darf, entscheidet der Server daran. Das Protokoll bleibt (systems/web/control.py).
_CONTROL_POSTS = re.compile(f"/{SYSTEMS_APP}/systems/[0-9]+/control/(service|restart)")


def control_post(path: str) -> bool:
    return _CONTROL_POSTS.fullmatch(path) is not None


class SettingsHost(Protocol):
    """Was die Seite Einstellungen vom Programm braucht, siehe host.py."""

    @property
    def env(self) -> Mapping[str, str]: ...

    problem: str | None
    env_file: Path | None

    async def reload(self) -> None: ...

    # Ergebnis ist ein host.EnvFileCheck (Import hier wäre zirkulär).
    def check_env_file(self) -> Any: ...

    async def reload_env_file(self, fingerprint: str) -> Any: ...


_FLASH_MESSAGES: dict[str, tuple[str, str]] = {
    "logged_out": ("info", "Du wurdest abgemeldet."),
    # Kalender des Portals (web/calendar_feed.py): Abo „alle Termine“ beendet.
    "feed_revoked": ("success", "Das Kalender-Abo ist beendet; der Link liefert nichts mehr."),
    # Neuigkeiten (web/news.py).
    "news_published": ("success", "Der Beitrag ist veröffentlicht."),
    "news_draft": ("success", "Der Beitrag ist als Entwurf gespeichert."),
    "news_deleted": ("success", "Der Beitrag ist gelöscht."),
    "news_confirm": ("warning", "Zum Löschen bitte das Kästchen ankreuzen."),
    # Seit 4.0.0: API-Tokens je Client (api_tokens.py).
    "token_revoked": ("success", "Das Token ist gesperrt und gilt ab sofort nicht mehr."),
    "token_deleted": ("success", "Das Token ist gelöscht."),
    "token_confirm": ("warning", "Bitte zum Sperren oder Löschen das Kästchen ankreuzen."),
    "token_unreadable": (
        "error",
        "Das Token lässt sich nicht entschlüsseln: Die Schlüsseldatei passt nicht dazu.",
    ),
    # Seit 3.44.0: Benachrichtigungen (notifications/web/).
    "notif_receiver_added": ("success", "Das Ziel ist angelegt."),
    "notif_receiver_saved": ("success", "Das Ziel ist gespeichert."),
    "notif_receiver_deleted": ("success", "Das Ziel und seine Abonnements sind gelöscht."),
    "notif_confirm_delete": ("warning", "Zum Löschen bitte „Wirklich löschen“ ankreuzen."),
    "notif_default_set": ("success", "Die Glocke nutzt jetzt dieses Ziel."),
    "notif_tasks_saved": ("success", "Die Benachrichtigungen zu Aufgaben sind gespeichert."),
    "notif_servers_saved": ("success", "Die Alarme deiner Server sind gespeichert."),
    # Seit 3.68.0: Abos der Management-Summary.
    "notif_report_added": ("success", "Die Management-Summary ist abonniert."),
    "notif_report_deleted": ("success", "Das Abo der Management-Summary ist gelöscht."),
    "notif_report_on": ("success", "Das Abo der Management-Summary ist eingeschaltet."),
    "notif_report_off": ("success", "Das Abo der Management-Summary ist ausgeschaltet."),
    "notif_report_sent": ("success", "Die Management-Summary ist versendet."),
    "notif_report_failed": (
        "error",
        "Die Management-Summary ging nicht raus. Der Grund steht beim Abo.",
    ),
    "notif_test_sent": ("success", "Die Testnachricht ist an den Alertmanager übergeben."),
    "notif_test_failed": (
        "error",
        "Die Testnachricht ging nicht raus. Unter Monitoring → Zustand steht der Grund.",
    ),
    "notif_test_disabled": ("warning", "Das Ziel ist aus; erst einschalten, dann testen."),
    "notif_bundle_off": ("warning", "Prometheus und Alertmanager sind nicht eingerichtet."),
    "notif_sub_added": ("success", "Das Abonnement ist angelegt."),
    "notif_weekly_sent": (
        "success",
        "Die Wochenübersicht ist verschickt; das Ergebnis je Ziel steht in der Tabelle.",
    ),
    "notif_sub_saved": ("success", "Das Abonnement ist gespeichert."),
    "notif_sub_deleted": ("success", "Das Abonnement ist abgemeldet."),
    "notif_sub_on": ("success", "Das Abonnement ist eingeschaltet."),
    "notif_sub_off": ("success", "Das Abonnement ist ausgeschaltet."),
    "notif_need_receiver": (
        "warning",
        "Für die Glocke fehlt ein eigenes Ziel. Bitte zuerst unten ein Ziel anlegen.",
    ),
    "password_changed": ("success", "Das Passwort wurde geändert."),
    "password_change_required": (
        "warning",
        "Bitte zuerst das Passwort ändern. Das hat ein Admin für dieses Konto verlangt.",
    ),
    "must_change_set": ("success", "Die Passwortänderung bei der nächsten Anmeldung ist verlangt."),
    "must_change_cleared": ("success", "Die verlangte Passwortänderung ist aufgehoben."),
    "user_disabled": ("success", "Der Benutzer ist gesperrt, seine Sitzungen sind beendet."),
    "user_enabled": ("success", "Der Benutzer ist wieder freigegeben."),
    "sessions_ended": ("success", "Die Sitzungen wurden beendet."),
    "theme_saved": ("success", "Die Darstellung ist gespeichert."),
    "start_page_saved": (
        "success",
        "Deine Standardseite ist gespeichert. Sie öffnet sich nach der nächsten Anmeldung.",
    ),
    "start_page_removed": (
        "success",
        "Deine Standardseite ist entfernt. Nach der Anmeldung öffnet sich die Startseite.",
    ),
    "home_saved": ("success", "Die Bausteine deiner Startseite sind gespeichert."),
    "home_removed": (
        "success",
        "Der Baustein ist entfernt. Unter „Baustein hinzufügen“ holst du ihn zurück.",
    ),
    "home_reset": ("success", "Deine Startseite zeigt wieder die Vorgabe."),
    "home_invalid": (
        "error",
        "Nicht gespeichert: Dieser Baustein oder diese Auswahl steht für dein Konto nicht bereit.",
    ),
    "start_page_invalid": (
        "error",
        "Nicht gespeichert: Diese Seite steht für dein Konto nicht zur Auswahl.",
    ),
    "start_page_mismatch": (
        "error",
        "Nicht gespeichert: Die Unterseite gehört nicht zur gewählten Anwendung.",
    ),
    "devops_saved": (
        "success",
        "Dein Zugriffstoken für Azure DevOps ist gespeichert, und dein Konto dort ist aus Azure"
        " DevOps übernommen. Tickets legst du ab jetzt unter deinem Namen an.",
    ),
    "devops_day_saved": ("success", "Das Ablaufdatum deines Zugriffstokens ist gespeichert."),
    "devops_day": (
        "error",
        "Nicht gespeichert: Der Ablauf muss ein Datum als TT.MM.JJJJ sein, frühestens heute.",
    ),
    "devops_removed": (
        "success",
        "Dein Zugriffstoken ist entfernt. Ohne eigenes Token legst du im Portal kein Ticket an;"
        " dein Konto für „Zugewiesen an“ bleibt eingetragen.",
    ),
    "devops_invalid": (
        "error",
        "Nicht gespeichert: Ein Zugriffstoken besteht nur aus Buchstaben und Ziffern.",
    ),
    "devops_throttled": (
        "error",
        "Zu viele Versuche: Das Portal prüft für dich höchstens fünf Zugriffstoken in 15 Minuten"
        " gegen Azure DevOps. Bitte warte und versuche es dann noch einmal.",
    ),
    "devops_http": (
        "error",
        "Nicht gespeichert: Azure DevOps ist ohne https eingetragen. Ein persönliches"
        " Zugriffstoken ginge dann unverschlüsselt über das Netz; das Portal nimmt es deshalb"
        " nicht an. Bitte wende dich an einen Admin.",
    ),
    "devops_rejected": (
        "error",
        "Nicht gespeichert: Azure DevOps hat das Token nicht angenommen oder ist nicht"
        " erreichbar. Das Token braucht das Recht „Arbeitselemente: Lesen und Schreiben“; prüfe"
        " auch seinen Ablauf und versuche es noch einmal.",
    ),
    "devops_account_unread": (
        "error",
        "Nicht gespeichert: Azure DevOps hat das Token angenommen, aber kein Konto dazu genannt."
        " Das Portal speichert ein Token nur zusammen mit dem Konto, dem es gehört. Versuche es"
        " noch einmal; bleibt es dabei, wende dich an einen Admin.",
    ),
    "devops_account_plain": (
        "error",
        "Nicht gespeichert: Azure DevOps hat dein Konto ohne Domäne genannt; das Portal braucht"
        " es als DOMÄNE\\konto oder E-Mail-Adresse. Die Domäne nennt Azure DevOps über die"
        " Identität oder über ein Ticket, das dir zugewiesen ist: Erstelle das Token zusätzlich"
        " mit dem Recht „Identität: Lesen“ (Identity, Read) oder lass dir in Azure DevOps ein"
        " Ticket zuweisen, und speichere das Token dann noch einmal.",
    ),
    "devops_unsaved": (
        "error",
        "Nicht gespeichert: Das Portal konnte das Token nicht verschlüsseln. Bitte an einen Admin"
        " wenden.",
    ),
    "devops_name_read_plain": (
        "error",
        "Nicht übernommen: Azure DevOps hat dein Konto ohne Domäne genannt. Die Domäne nennt"
        " Azure DevOps über die Identität (Recht „Identität: Lesen“ am Token) oder über ein"
        " Ticket, das dir zugewiesen ist. Dein bisheriges Konto bleibt eingetragen.",
    ),
    "devops_name_read": ("success", "Dein Konto ist aus Azure DevOps übernommen."),
    "devops_name_manual": (
        "error",
        "Nicht gespeichert: Das Konto in Azure DevOps wird nicht mehr von Hand eingetragen. Das"
        " Portal liest es mit deinem Zugriffstoken.",
    ),
    "devops_name_no_token": (
        "error",
        "Nicht gelesen: Dafür muss dein eigenes Zugriffstoken hinterlegt sein.",
    ),
    "devops_name_unread": (
        "error",
        "Nicht gelesen: Azure DevOps hat kein Konto zu deinem Token genannt oder ist nicht"
        " erreichbar. Prüfe dein Token und versuche es noch einmal.",
    ),
    "background_saved": ("success", "Das Hintergrundbild ist gespeichert und gilt ab sofort."),
    "background_invalid": ("error", "Nicht gespeichert: Als Bild gehen nur PNG, JPEG oder WebP."),
    "background_too_large": ("error", "Nicht gespeichert: Ein Bild darf höchstens 5 MB groß sein."),
    "background_missing": (
        "error",
        "Nicht gespeichert: Für „Eigenes Bild“ fehlt die Datei.",
    ),
    "settings_saved": ("success", "Die Einstellungen wurden gespeichert und gelten ab sofort."),
    "settings_unchanged": ("info", "Es gab nichts zu speichern."),
    "ssh_key_created": (
        "success",
        "Der SSH-Schlüssel ist erzeugt. Den öffentlichen Teil auf den Linux-Servern eintragen.",
    ),
    "apps_saved": ("success", "Die Auswahl der Anwendungen gilt ab sofort."),
    "user_teams_set": ("success", "Die {TERM.many} des Benutzers gelten ab der nächsten Seite."),
    # Seit 4.6.0: Standard-Berechtigungen je Sachgebiet (teamdefaults.py).
    "user_teams_set_roles": (
        "success",
        "Die {TERM.many} des Benutzers gelten ab der nächsten Seite. Die Standard-Berechtigungen"
        " der neuen {TERM.many} sind bei ihm eingetragen.",
    ),
    # Seit 4.7.0: derselbe Fall bei einem Benutzer, der nicht eingeschränkt ist.
    "user_teams_set_roles_all": (
        "success",
        "Die {TERM.many} des Benutzers gelten ab der nächsten Seite. Die Standard-Berechtigungen"
        " der neuen {TERM.many} sind bei ihm eingetragen. Er ist nicht eingeschränkt und sieht in"
        " diesen Anwendungen die Einträge aller {TERM.many}.",
    ),
    "team_defaults_saved": ("success", "Die Standard-Berechtigungen sind gespeichert."),
    "team_defaults_unchanged": ("info", "Es wurde nichts geändert."),
    "team_defaults_applied": (
        "success",
        "Die Standard-Berechtigungen sind bei den Mitgliedern eingetragen und gelten ab sofort.",
    ),
    "team_defaults_nothing": ("info", "Kein Mitglied brauchte eine höhere Rolle."),
    # Seit 3.45.0: Verwaltung → Team fehlt.
    "teams_assigned": ("success", "Das {TERM.one} ist zugeordnet."),
    "teams_assigned_skipped": (
        "info",
        "Das {TERM.one} ist zugeordnet. Einige Einträge blieben aus, weil es nicht zum Pool"
        " bzw. zu dessen Lizenzen passt (Änderungsprotokoll nennt die Zahl).",
    ),
    "teams_rules": (
        "success",
        "Die Regeln sind angewendet; was jetzt noch fehlt, passt zu keiner Regel.",
    ),
    "template_saved": (
        "success",
        "Die Ticket-Vorlage gilt ab dem nächsten Ticket.",
    ),
    "template_reset": ("success", "Es gilt wieder die mitgelieferte Ticket-Vorlage."),
    "env_reloaded": ("success", "portal.env wurde neu eingelesen und gilt ab sofort."),
    "settings_saved_restart": (
        "warning",
        "Die Einstellungen wurden gespeichert, gelten aber erst nach einem Neustart des Portals.",
    ),
    "user_added": ("success", "Der Benutzer wurde angelegt."),
    "user_deleted": ("success", "Der Benutzer wurde gelöscht."),
    "role_changed": (
        "success",
        "Die Rolle wurde geändert, die Sitzungen des Benutzers sind beendet.",
    ),
    "user_password_set": ("success", "Das Passwort wurde gesetzt, die Sitzungen sind beendet."),
    "suggestion_added": ("success", "Die Liste wurde ergänzt."),
    "suggestion_deleted": (
        "success",
        "Vorschlag wurde entfernt. Bereits verwendete Werte bleiben unverändert.",
    ),
    "suggestion_renamed": ("success", "Vorschlag wurde umbenannt."),
    "app_role_changed": ("success", "Die Rolle in der Anwendung gilt ab sofort."),
    "permissions_saved": ("success", "Die Berechtigungen sind gespeichert und gelten ab sofort."),
    "permissions_unchanged": ("info", "Es wurde nichts geändert."),
    "ad_account_set": ("success", "Der AD-Kontoname wurde gespeichert."),
    "azdo_name_cleared": ("success", "Das Konto in Azure DevOps wurde geleert."),
    "saved": ("success", "Gespeichert."),
    "deleted": ("success", "Gelöscht."),
}


def _day_start(text: str, timezone: tzinfo) -> datetime | None:
    """Tagesbeginn eines Datums in der Anzeigezeitzone: TT.MM.JJJJ, für alte Links auch
    JJJJ-MM-TT (bis 3.41.0 aus <input type="date">)."""
    if not text:
        return None
    day = parse_day(text)  # ValueError „Datum als TT.MM.JJJJ“
    return datetime(day.year, day.month, day.day, tzinfo=timezone)


USER_GAPS = Titles(
    {
        "team": "ohne {TERM.one}",
        "berechtigung": "ohne Berechtigung",
        "beides": "ohne {TERM.one} und ohne Berechtigung",
        "eins": "ohne {TERM.one} oder ohne Berechtigung",
    }
)
"""Filter „Zeigen“ der Benutzerlisten in der Verwaltung (seit 4.6.0): wem etwas fehlt."""


def _user_filter(values: Mapping[str, str], prefix: str = "") -> tuple[str, str]:
    """Sachgebiet und „Zeigen“ aus Adresse oder Formular (Felder ``team`` und ``ohne``)."""
    team = " ".join(values.get(prefix + "team", "").split())[:200]
    # „sachgebiet“ hieß der Wert bis 4.x; Lesezeichen gelten weiter.
    gap = values.get(prefix + "ohne", "").replace("sachgebiet", "team")
    return team, gap if gap in USER_GAPS else ""


def _has_no_role(row: UserRow, apps: Collection[str] | None) -> bool:
    """Kein Admin und in keiner Anwendung eine Rolle; ``apps`` zählt nur die eingeschalteten."""
    if row.role == ROLE_ADMIN:
        return False
    return not any(
        role != APP_ROLE_NONE and (apps is None or app in apps) for app, role in row.app_roles
    )


def _filter_users(
    rows: list[UserRow],
    q: str,
    *,
    team: str = "",
    gap: str = "",
    apps: Collection[str] | None = None,
) -> list[UserRow]:
    """Alle Wörter der Suche müssen in Benutzername, Name oder AD-Konto vorkommen. Seit 4.6.0
    dazu: nur Mitglieder eines Sachgebiets (``team``) und nur, wem etwas fehlt (``gap``, ein
    Schlüssel aus USER_GAPS)."""
    words = q.casefold().split()
    key = team.casefold()
    found = []
    for row in rows:
        text = (
            f"{row.username} {row.display_name} {row.ad_label} {row.ad_account} {row.azdo_name}"
        ).casefold()
        if not all(word in text for word in words):
            continue
        if key and key not in {name.casefold() for name in row.member_teams}:
            continue
        if gap:
            no_team, no_role = not row.member_teams, _has_no_role(row, apps)
            matches = {
                "team": no_team,
                "berechtigung": no_role,
                "beides": no_team and no_role,
                "eins": no_team or no_role,
            }
            if not matches[gap]:
                continue
        found.append(row)
    return found


_untrusted_proxy_warned = False


def _client_ip(request: Request) -> str:
    """Client-IP für die Login-Drosselung; warnt einmalig bei nicht vertrautem Proxy.

    uvicorn ersetzt die Adresse nur bei vertrautem Absender (FORWARDED_ALLOW_IPS) durch die aus
    X-Forwarded-For. Kommt der Header von einer anderen Adresse, sehen alle Clients gleich aus.
    """
    global _untrusted_proxy_warned
    host = request.client.host if request.client else "unbekannt"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and not _untrusted_proxy_warned:
        senders = {part.strip() for part in forwarded.split(",")}
        if host not in senders:
            _untrusted_proxy_warned = True
            logger.warning(
                "X-Forwarded-For von %s wird ignoriert (nicht in FORWARDED_ALLOW_IPS): alle "
                "Clients erscheinen mit dieser IP, die Login-Drosselung trifft alle gemeinsam.",
                host,
            )
    return host


# Was ein Benutzer mit offener Passwortänderung noch aufrufen darf.
_PASSWORD_CHANGE_PATHS = frozenset(
    {"/account", "/account/password", "/logout", "/login", "/healthz"}
)


PASSWORD_CHANGE_TARGET = "/account?msg=password_change_required"  # noqa: S105 - Pfad


def safe_next_path(value: str | None) -> str | None:
    """Nur pfadabsolute Ziele derselben Herkunft (Schutz vor Open Redirect)."""
    if not value or len(value) > _MAX_NEXT_LENGTH:
        return None
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return None
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.path in {"/login", "/logout"}:
        return None
    return value


def _bootstrap_admin(repository: Repository, settings: Settings) -> None:
    if repository.count_users() > 0:
        return
    if settings.bootstrap_admin_username and settings.bootstrap_admin_password:
        repository.create_user(settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        logger.info("Erster Benutzer %r angelegt", settings.bootstrap_admin_username)
        return


def _prepare_setup(repository: Repository, setup_file: Path) -> None:
    """Offene Ersteinrichtung ankündigen; danach gibt es keinen Code mehr."""
    if repository.count_users() > 0:
        clear_code(setup_file)
        return
    logger.warning(
        "Ersteinrichtung offen: Portal im Browser öffnen und den ersten Admin anlegen. "
        "Einrichtungscode: %s",
        ensure_code(setup_file),
    )

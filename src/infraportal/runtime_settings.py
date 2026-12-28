"""Einstellungen, die ein Admin im Portal ändert (seit 1.19.0 fast alle).

In portal.env bzw. der Umgebung zählen nur noch die Start-Werte (START_KEYS). Alles andere
steht in der Datenbank; Secrets verschlüsselt (secretstore.py). Werte aus portal.env übernimmt
das Portal einmalig beim ersten Start von 1.19.0, danach werden sie ignoriert und gemeldet.

Bis 1.18 galt umgekehrt: Secrets und Installationswerte nur in portal.env, ein Wert dort gewann
und sperrte das Feld.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .config import (
    AD_APP,
    ADCOMPARE_APP,
    ADWATCH_APP,
    APPS_DISABLED_KEY,
    APPS_ORDER_KEY,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    KNOWN_APPS,
    LICENSES_APP,
    MAX_TILE_DESCRIPTION,
    MAX_TILE_TITLE,
    MONITORING_APP,
    SAP_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
    Settings,
    load_settings,
    parse_enabled_apps,
)
from .db import Database, to_db_timestamp, utc_now
from .env import ConfigError, env_str
from .secretstore import PREFIX, SecretBox, SecretError
from .setting_values import DEFAULT_AUTO_PATTERNS, MONITOR_NOTIFY_OLD
from .team_term import DEFAULT_TERM, TERMS, Titles, filled, written

logger = logging.getLogger(__name__)

MAX_VALUE_LENGTH = 500
MAX_LIST_LENGTH = 4000
"""Listen (kind="list") dürfen länger sein, etwa viele AD-Gruppen."""
SOURCE_PORTAL = "Portal"
SOURCE_DEFAULT = "Standard"


@filled("title", "help")
@dataclass(frozen=True)
class SettingDefinition:
    key: str
    title: str
    group: str
    default: str
    help: str = ""
    kind: str = "text"
    """text, int, bool, choice, secret oder list (ein Eintrag pro Zeile, gespeichert mit Komma)."""
    app: str | None = None
    choices: tuple[tuple[str, str], ...] = ()
    """Für kind="choice": (Wert, Anzeige)."""
    gui_only: bool = False
    """Nur im Portal: Ein Wert in portal.env oder der Umgebung zählt nicht."""
    generated: bool = False
    """Erzeugt das Portal selbst (seit 2.16.0, SSH-Schlüssel); im Formular nicht eingebbar."""
    hidden: bool = False
    """Steht auf keiner Seite der Einstellungen (seit 3.19.0): entweder pflegt eine andere Seite
    den Wert (Kacheln: Verwaltung → Anwendungen), oder er wirkt nicht mehr und bleibt nur für
    eine einmalige Übernahme lesbar."""


# Seiten des Portals (seit 3.19.0, bis dahin eine Seite „Portal“): siehe PORTAL_PAGES unten.
_GENERAL = "Allgemein"
_LOGIN_PAGE = "Anmeldeseite"
_SESSIONS = "Sitzungen und Konten"
_RETENTION = "Aufbewahrung"
_UPLOAD = "Hochladen"
_LOGIN = "Anmeldung mit dem AD-Konto"
_CERT_TICKETS = "Tickets für Zertifikate"
_FIREWALL_TICKETS = "Tickets für Firewall-Regeln"
_FIREWALL_PORTS = "Portprüfung"
_ADCOMPARE_TICKETS = "Tickets für fehlende AD-Gruppen"
_SYSTEMS = "Verlauf"
_PATCH = "Patch-Stand"
_FORECAST = "Speicherplatz-Prognose"
_CHECKS = "Prüfungen"
_INVENTORY = "Inventarisierung durch das Portal"
_INV_WINDOWS = "Zugang zu Windows-Servern"
_INV_LINUX = "Zugang zu Linux-Servern (SSH)"
_INV_FOLDERS = "Ordnergrößen"
_DNS = "Namen der Server"
_SOFTWARE = "Freigaben und Installation"
_SOFTWARE_ACCOUNT = "Lesekonto der Software-Freigaben"
_DOCS_ACCOUNT = "Konto der Dokumentations-Freigabe"
_VULN_CONN = "Verbindung zum Security Center"
_VULN = "Abruf aus dem Security Center"
_VULN_ALERT = "Alarm und Metriken"
_VULN_DUE = "Fristen und Behebung"
_SAP = "Berichte des Skripts"
_SAP_RULES = "Bewertung"
_TICKETS = "Hierarchie in Azure DevOps"
_TICKETS_TASK = "Neue Aufgabe"
_BOARD_SCOPE = "Welche Tickets"
_BOARD_DAYS = "Fristen je Priorität"
_BOARD_FETCH = "Abruf aus Azure DevOps"
_WATCH_GROUPS = "Beobachtete Gruppen"
_WATCH_CHECK = "Prüfung und Alarm"
_NOTIFY = "Benachrichtigungen"
_MAIL = "Mailserver"
_BACKUP = "Backup"
_MONITOR = "Überwachung der Adressen"
_AD = "Aufträge und Import"
_AD_ACCESS = "AD-Zugang"
_AZDO = "Azure DevOps"
_TILE = "Kachel auf der Startseite"
_MON_THRESHOLDS = "Schwellen der Alarme"
_MON_NOTIFY = "Benachrichtigung"
_MON_BUNDLE = "Dienste des Bündels"
_AUTOMIC_CONN = "Verbindung zu Automic"
_AUTOMIC_FETCH = "Abruf aus Automic"
_AUTOMIC_ALERT = "Alarme zu Läufen in Automic"
_AUTOMIC_START = "Objekte aus dem Portal starten"
_AUTOMIC_AGENT = "Agent und Server"
_LIC_ALERT = "Fristen und Alarme"
_LIC_FETCH = "Abruf der automatischen Quellen"
_LIC_AD = "Dienstkonten im AD"
_LIC_AZDO = "PAT der Azure-DevOps-Anbindung"
_TASKS_DAILY = "Tagesübersicht"
_TASKS_MINE = "Meine Aufgaben: Tickets aus Azure DevOps"
_TASKS_NUMBER = "Ticketnummer vermerken"
_TASKS_EXPIRY = "Aufgaben aus Abläufen"
_DOCS_STORE = "Ablage"
_DOCS_OCR = "Texterkennung aus Fotos"
_GIT_LIMITS = "Grenzen"


def _tile_definitions() -> tuple[SettingDefinition, ...]:
    """Titel und Beschreibung der Kachel je Anwendung (seit 1.35.0).

    Leer heißt Vorgabe. Der Titel gilt auch in der Leiste des Portals und unter Verwaltung.
    Gepflegt werden beide seit 3.19.0 unter Verwaltung → Anwendungen, zusammen mit Gruppe und
    Reihenfolge; auf der Seite der Anwendung stehen sie deshalb nicht mehr (``hidden``).
    """
    definitions: list[SettingDefinition] = []
    for app in KNOWN_APPS:
        definitions.append(
            SettingDefinition(
                app.title_key,
                "Titel",
                _TILE,
                "",
                f"Leer: „{app.title}“. Gilt auch in der Leiste oben. Höchstens"
                f" {MAX_TILE_TITLE} Zeichen.",
                app=app.id,
                gui_only=True,
                hidden=True,
            )
        )
        definitions.append(
            SettingDefinition(
                app.description_key,
                "Beschreibung",
                _TILE,
                "",
                f"Leer: „{written(app, 'description')}“. Höchstens {MAX_TILE_DESCRIPTION} Zeichen.",
                app=app.id,
                gui_only=True,
                hidden=True,
            )
        )
    return tuple(definitions)


def _automic_definitions() -> tuple[SettingDefinition, ...]:
    """Anwendung Automic (seit 3.40.0). Die Anbindung steht unter „Anbindungen“, der Rest in der
    Anwendung."""

    def number(key: str, title: str, group: str, default: str, text: str) -> SettingDefinition:
        return SettingDefinition(
            key, title, group, default, text, kind="int", app=AUTOMIC_APP, gui_only=True
        )

    return (
        SettingDefinition(
            "AUTOMIC_URL",
            "Adresse der REST API",
            _AUTOMIC_CONN,
            "",
            "Mit https:// bis einschließlich /ae/api/v1, z. B. https://awi.example.org/ae/api/v1."
            " Leer: kein Abruf.",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        number(
            "AUTOMIC_CLIENT",
            "Mandant",
            _AUTOMIC_CONN,
            "0",
            "Nummer des Mandanten, dessen Läufe das Portal liest und dessen Objekte es startet.",
        ),
        SettingDefinition(
            "AUTOMIC_TOKEN",
            "Token",
            _AUTOMIC_CONN,
            "",
            "Token eines Automic-Benutzers dieses Mandanten, gesendet als „Authorization:"
            " Bearer“. Rechte: Ausführungen lesen; für den Start zusätzlich Ausführen der"
            " freigegebenen Objekte.",
            kind="secret",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "AUTOMIC_VERIFY_TLS",
            "Zertifikat von Automic prüfen",
            _AUTOMIC_CONN,
            "true",
            "Nur abschalten, wenn Automic ein Zertifikat trägt, dem dieser Server nicht vertraut.",
            kind="bool",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        number(
            "AUTOMIC_TIMEOUT_SECONDS",
            "Zeitgrenze einer Anfrage (Sekunden)",
            _AUTOMIC_CONN,
            "60",
            "5 bis 600.",
        ),
        SettingDefinition(
            "AUTOMIC_AWI_URL",
            "Adresse der AWI",
            _AUTOMIC_CONN,
            "",
            "Weboberfläche von Automic, mit https://. Gesetzt: In der Anwendung erscheint der"
            " Knopf „AWI öffnen“.",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        number(
            "AUTOMIC_INTERVAL_MINUTES",
            "Abruf alle (Minuten)",
            _AUTOMIC_FETCH,
            "5",
            "0 schaltet den Abruf im Hintergrund aus; dann liest nur „Jetzt abrufen“.",
        ),
        number(
            "AUTOMIC_KEEP_DAYS",
            "Läufe aufbewahren (Tage)",
            _AUTOMIC_FETCH,
            "30",
            "Aus diesem Verlauf lernt das Portal den Takt der Jobs; 7 bis 365. Der erste Abruf"
            " lädt so viele Tage.",
        ),
        SettingDefinition(
            "AUTOMIC_TYPES",
            "Angezeigte und gemeldete Typen",
            _AUTOMIC_FETCH,
            "JOBS,JOBP,JSCH",
            "Ein Objekttyp je Zeile. Andere Typen (z. B. REPORT, C_HOSTG) zeigt die Liste nur"
            " über den Filter und meldet sie nie.",
            kind="list",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        number(
            "AUTOMIC_FAILED_HOURS",
            "Fehler bleiben gemeldet (Stunden)",
            _AUTOMIC_ALERT,
            "24",
            "Höchstens so lange; gelingt vorher ein späterer Lauf desselben Objekts, endet die"
            " Meldung damit.",
        ),
        number(
            "AUTOMIC_OVERDUE_FACTOR",
            "Läuft zu lange: Schätzung mal",
            _AUTOMIC_ALERT,
            "3",
            "Für Läufe mit geschätzter Laufzeit (estimated_runtime).",
        ),
        number(
            "AUTOMIC_OVERDUE_MIN_MINUTES",
            "Läuft zu lange: mindestens (Minuten)",
            _AUTOMIC_ALERT,
            "15",
            "Untergrenze für kurze Jobs mit Schätzung.",
        ),
        number(
            "AUTOMIC_OVERDUE_HOURS",
            "Läuft zu lange ohne Schätzung (Stunden)",
            _AUTOMIC_ALERT,
            "4",
            "Feste Grenze für Läufe ohne Schätzung. Zeitpläne (JSCH) und schlafende Läufe zählen"
            " nie.",
        ),
        number(
            "AUTOMIC_SILENCE_MINUTES",
            "Stille im Mandanten (Minuten)",
            _AUTOMIC_ALERT,
            "30",
            "Kritisch, wenn so lange kein Lauf aktiviert wurde, obwohl der Abruf gelingt. 0 = aus."
            " Vor dem Scharfschalten am Verlauf prüfen, wie ruhig die ruhigste Zeit ist.",
        ),
        number(
            "AUTOMIC_ABSENT_FACTOR",
            "Job bleibt aus: üblicher Abstand mal",
            _AUTOMIC_ALERT,
            "2",
            "Üblicher Abstand = Median der Abstände zwischen den Aktivierungen eines Jobs.",
        ),
        number(
            "AUTOMIC_ABSENT_GRACE_MINUTES",
            "Job bleibt aus: plus (Minuten)",
            _AUTOMIC_ALERT,
            "15",
            "Zuschlag auf das Vielfache des üblichen Abstands.",
        ),
        number(
            "AUTOMIC_ABSENT_MIN_RUNS",
            "Job bleibt aus: ab so vielen Läufen",
            _AUTOMIC_ALERT,
            "5",
            "Weniger Läufe im Verlauf: kein Takt, keine Meldung.",
        ),
        number(
            "AUTOMIC_ABSENT_MAX_DAYS",
            "Job bleibt aus: üblicher Abstand höchstens (Tage)",
            _AUTOMIC_ALERT,
            "7",
            "Seltener laufende Jobs bleiben außen vor.",
        ),
        number(
            "AUTOMIC_ABSENT_MAX_SPREAD",
            "Job bleibt aus: Streuung höchstens (Prozent)",
            _AUTOMIC_ALERT,
            "100",
            "Quartilsabstand der Abstände in Prozent des Medians. Unregelmäßig laufende Jobs"
            " bleiben darüber außen vor.",
        ),
        SettingDefinition(
            "AUTOMIC_STARTABLE",
            "Startbare Objekte (Freigabeliste)",
            _AUTOMIC_START,
            "",
            "Ein Objektname je Zeile, z. B. JOBS.BEISPIEL.TAEGLICH. Nur diese Objekte lassen sich"
            " aus dem Portal starten, sofort und ohne Eingaben; Objekte mit PromptSets gehören"
            " nicht hierher. Starten darf, wer in der Anwendung Automic schreiben darf.",
            kind="list",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "AUTOMIC_TEAM_RULES",
            "{TERM.one} nach Objektname (eine Regel je Zeile)",
            _AUTOMIC_ALERT,
            "",
            "Seit 3.45.0: Zuordnungsregeln „Muster = {TERM.one}“, z. B. „JOBS.FI.* = Finanzen“; *"
            " steht für beliebigen Text, Groß- und Kleinschreibung zählen nicht, die erste"
            " passende Regel gilt. Läufe haben kein eigenes {TERM.one}: Es ergibt sich bei jeder"
            " Anzeige und jedem Alarm neu aus diesen Regeln. Objekte ohne passende Regel stehen"
            " unter Verwaltung → {TERM.one} fehlt. Keine Kommas.",
            kind="list",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
        number(
            "AUTOMIC_AGENT_PARTS",
            "Teile vor dem Servernamen",
            _AUTOMIC_AGENT,
            "0",
            "Seit 5.0.0. Der Name eines Agenten wird am Trennzeichen geteilt; so viele Teile vorn"
            " gehören nicht zum Namen des Servers. 0 bis 9; 0 = der ganze Name des Agenten ist der"
            " Servername. Beispiel mit 1 und dem Trennzeichen _: Der Agent"
            " AGENT_APP01.EXAMPLE.COM gehört zum Server app01.example.com. Verglichen wird der"
            " volle Name ohne Rücksicht auf Groß- und Kleinschreibung; ohne genau einen passenden"
            " Server gibt es keine Zuordnung.",
        ),
        SettingDefinition(
            "AUTOMIC_AGENT_SEPARATOR",
            "Trennzeichen im Namen des Agenten",
            _AUTOMIC_AGENT,
            "_",
            "Seit 5.0.0. 1 bis 5 Zeichen ohne Leerzeichen, z. B. _ oder -. Zählt nur, wenn"
            " „Teile vor dem Servernamen“ größer als 0 ist; weitere Trennzeichen danach gehören"
            " zum Namen des Servers.",
            app=AUTOMIC_APP,
            gui_only=True,
        ),
    )


def _license_definitions() -> tuple[SettingDefinition, ...]:
    """Anwendung Lizenzen und Zugänge (seit 3.41.0). AD-Zugang und Azure-DevOps-Anbindung stehen
    unter „Anbindungen“; hier nur, was die Anwendung daraus liest."""

    def number(key: str, title: str, group: str, default: str, text: str) -> SettingDefinition:
        return SettingDefinition(
            key, title, group, default, text, kind="int", app=LICENSES_APP, gui_only=True
        )

    def lines(key: str, title: str, text: str) -> SettingDefinition:
        return SettingDefinition(
            key, title, _LIC_AD, "", text, kind="list", app=LICENSES_APP, gui_only=True
        )

    return (
        number(
            "LICENSES_WARN_DAYS",
            "Warnung vor dem Ablauf (Tage)",
            _LIC_ALERT,
            "60",
            "Vorgabe für alle Einträge; je Lizenz oder Zugang überschreibbar. 1 bis 3650.",
        ),
        number(
            "LICENSES_CRITICAL_DAYS",
            "Kritisch vor dem Ablauf (Tage)",
            _LIC_ALERT,
            "14",
            "Vorgabe; je Eintrag überschreibbar. Abgelaufene Einträge bleiben kritisch.",
        ),
        number(
            "LICENSES_USAGE_WARN_PERCENT",
            "Lizenz fast aufgebraucht ab (Prozent)",
            _LIC_ALERT,
            "90",
            "Warnung, wenn so viel genutzt ist; mehr genutzt als gekauft ist immer kritisch.",
        ),
        number(
            "LICENSES_FAILURES_ALERT",
            "Alarm nach gescheiterten Abrufen in Folge",
            _LIC_ALERT,
            "3",
            "Je automatischer Quelle (AD, Azure DevOps). 0 = kein Alarm.",
        ),
        number(
            "LICENSES_HISTORY_DAYS",
            "Verlauf der Nutzung aufbewahren (Tage)",
            _LIC_ALERT,
            "0",
            "Änderungen von „Anzahl gekauft“ und „Anzahl genutzt“ je Lizenz (seit 3.42.0)."
            " 0 = unbegrenzt. Der letzte Stand vor der Grenze bleibt immer.",
        ),
        number(
            "LICENSES_REPORT_STALE_MINUTES",
            "Gemeldete Lizenz veraltet nach (Minuten)",
            _LIC_ALERT,
            "1440",
            "Lizenzen, die ein Skript per API meldet (seit 3.42.0): Kommt so lange keine Meldung,"
            " gilt der Stand als veraltet und es gibt eine Warnung. Etwas länger als der Takt des"
            " Skripts wählen. 0 = nie veraltet.",
        ),
        number(
            "LICENSES_FETCH_HOURS",
            "Abruf alle (Stunden)",
            _LIC_FETCH,
            "6",
            "Dienstkonten und Konten der Anbindungen aus dem AD, PAT der Azure-DevOps-Anbindung."
            " 0 schaltet den Abruf im Hintergrund aus; dann liest nur „Jetzt abrufen“.",
        ),
        number(
            "LICENSES_LOCKOUT_MINUTES",
            "Sperre der AD-Konten prüfen alle (Minuten)",
            _LIC_FETCH,
            "5",
            "Eigener kurzer Lauf (seit 3.42.0) nur für die schon bekannten AD-Konten: gesperrt"
            " nach zu vielen falschen Kennwörtern? Gesperrt ist ein kritischer Alarm. 0 = aus.",
        ),
        lines(
            "LICENSES_AD_OUS",
            "OUs mit Dienstkonten",
            "Je Zeile Domäne/OU/…, z. B. firma.example/Dienste/Konten. Alle Benutzerkonten und"
            " gMSA darunter zählen. Gelesen wird mit dem AD-Zugang unter „Anbindungen“.",
        ),
        lines(
            "LICENSES_AD_GROUPS",
            "Gruppen mit Dienstkonten",
            "Je Zeile Domäne\\Gruppe, z. B. firma.example\\Gruppe-Dienstkonten. Die Mitglieder"
            " zählen, auch über verschachtelte Gruppen.",
        ),
        lines(
            "LICENSES_AD_PATTERNS",
            "Anmeldenamen von Dienstkonten",
            "Je Zeile Domäne\\Muster mit *, z. B. firma.example\\svc_*. Ein Konto zählt, wenn"
            " es auf eine OU, eine Gruppe oder ein Muster passt.",
        ),
        SettingDefinition(
            "LICENSES_AD_CONNECTIONS",
            "Auch die Konten der Anbindungen",
            _LIC_AD,
            "true",
            "Überwacht zusätzlich die AD-Konten von AD-Zugang, Windows-Servern, Software-Freigaben"
            " und Mailserver, soweit sie sich im AD finden lassen (Konto- und Kennwortablauf)."
            " Nicht gefunden ist kein Fehler; der Hinweis steht unter Abrufe.",
            kind="bool",
            app=LICENSES_APP,
            gui_only=True,
        ),
        number(
            "LICENSES_AD_BASE_READS",
            "Kennwortablauf einzeln nachlesen (höchstens Konten)",
            _LIC_AD,
            "200",
            "Liefert das AD das berechnete Ablaufdatum des Kennworts bei der Suche nicht, liest"
            " das Portal so viele Konten einzeln nach; den Rest rechnet es aus pwdLastSet und der"
            " Kennwortrichtlinie der Domäne (ohne Fine-Grained Password Policies).",
        ),
        SettingDefinition(
            "LICENSES_AZDO_LOOKUP",
            "Ablauf über die API lesen",
            _LIC_AZDO,
            "true",
            "Fragt die PAT-Lifecycle-API von Azure DevOps Services mit dem PAT der Anbindung;"
            " gilt nur für Azure DevOps Services (dev.azure.com, *.visualstudio.com), ein eigener"
            " Azure DevOps Server wird nie gefragt. Solange die API gefragt wird, ist der Ablauf im"
            " Eintrag gesperrt; zum Pflegen von Hand ausschalten. Nimmt sie das PAT nicht an,"
            " gilt das Datum darunter.",
            kind="bool",
            app=LICENSES_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "LICENSES_AZDO_PAT_EXPIRES",
            "PAT läuft ab am",
            _LIC_AZDO,
            "",
            "TT.MM.JJJJ. Gilt, wenn die API keinen Ablauf liefert (z. B. eigener Azure DevOps"
            " Server). Seit 3.41.1 auch im Eintrag „PAT der Azure-DevOps-Anbindung“ pflegbar;"
            " beides ist dieselbe Angabe. Nach dem Erneuern des PAT mitändern.",
            app=LICENSES_APP,
            gui_only=True,
        ),
    )


def _task_definitions() -> tuple[SettingDefinition, ...]:
    """Anwendung Aufgaben (seit 3.47.0): Uhrzeit der Tagesübersicht.
    Abschalten kann jeder Benutzer für sich.
    Dazu die Aufgaben aus Abläufen: je Art ein
    Schalter und ein Vorlauf. Steht die zuständige Person nicht als wählbarer Benutzer
    im Sachgebiet, bleibt die Aufgabe ohne verantwortliche Person."""

    def expiry(name: str, what: str, lead: str, extra: str = "") -> tuple[SettingDefinition, ...]:
        return (
            SettingDefinition(
                f"TASKS_EXPIRY_{name}",
                f"Aufgabe für {what}",
                _TASKS_EXPIRY,
                "false",
                "Vorgabe: aus. Eingeschaltet legt das Portal die Aufgabe selbst an: höchstens"
                " eine je Eintrag und"
                " Ablaufdatum, im {TERM.one} des Eintrags, fällig am Ablauftag."
                + extra
                + " Einträge ohne {TERM.one} und schon abgelaufene bekommen keine. Wird der"
                " Eintrag verlängert, ersetzt oder gelöscht, erledigt das Portal die Aufgabe"
                " selbst. Geprüft wird einmal am Tag.",
                kind="bool",
                app=TASKS_APP,
                gui_only=True,
            ),
            SettingDefinition(
                f"TASKS_EXPIRY_{name}_DAYS",
                f"Vorlauf für {what} (Tage)",
                _TASKS_EXPIRY,
                "30",
                lead,
                kind="int",
                app=TASKS_APP,
                gui_only=True,
            ),
        )

    def digits(key: str, title: str, default: str, text: str) -> SettingDefinition:
        return SettingDefinition(
            key, title, _TASKS_NUMBER, default, text, kind="int", app=TASKS_APP, gui_only=True
        )

    return (
        SettingDefinition(
            "TASKS_DAILY_TIME",
            "Uhrzeit der Tagesübersicht",
            _TASKS_DAILY,
            "07:00",
            "HH:MM in der Zeitzone des Portals, an Werktagen (Montag bis Freitag). Jede Person"
            " bekommt eine Nachricht an ihr Standardziel unter Mein Konto → Benachrichtigungen,"
            " nur wenn es etwas zu melden gibt. Scheitert der Versand, versucht das Portal es am"
            " selben Tag alle 30 Minuten erneut. Abschalten kann jeder Benutzer für sich.",
            app=TASKS_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "TASKS_TICKET_STATES",
            "Spalte je Ticket-Status (Status=Spalte, eine je Zeile)",
            _TASKS_MINE,
            "Neu=Offen,New=Offen,To Do=Offen",
            "Gilt auf „Meine Aufgaben“ mit der Wahl „Beides“ in der Darstellung Kanban: In"
            " welcher Spalte der Aufgaben ein offenes Ticket mit diesem Status steht. Spalten:"
            " Offen, In Arbeit, Wartet; nie Erledigt. Jeder Status, der hier nicht steht, kommt"
            " nach „In Arbeit“. Groß- und Kleinschreibung zählen nicht. Der echte Status steht"
            " auf der Karte. Wirkt nur mit angebundenem Azure DevOps.",
            kind="list",
            app=TASKS_APP,
            gui_only=True,
        ),
        digits(
            "TASKS_TICKET_MIN_DIGITS",
            "Mindestzahl der Stellen",
            "1",
            "1 bis 9. Gilt für eine Ticketnummer, die von Hand an einer Aufgabe vermerkt wird;"
            " schon vermerkte Nummern bleiben.",
        ),
        digits(
            "TASKS_TICKET_MAX_DIGITS",
            "Höchstzahl der Stellen",
            "9",
            "1 bis 9, nicht kleiner als die Mindestzahl. Haben alle Nummern gleich viele Stellen,"
            " stehen beide auf demselben Wert; dann fällt eine vergessene Ziffer auf.",
        ),
        *expiry(
            "CERTIFICATES",
            "ablaufende Zertifikate",
            "So viele Tage vor dem Ablauf entsteht die Aufgabe (1 bis 365). Gilt für Zertifikate"
            " mit Erneuerung „manuell“; bei ACME und ADCS entsteht sie 14 Tage vor dem Ablauf.",
            " Nur für Zertifikate mit Erneuerung „manuell“; bei ACME und ADCS erst, wenn die"
            " Erneuerung ausgeblieben ist. Zertifikate ohne Angabe zur Erneuerung bekommen"
            " keine. Zugewiesen wird der verantwortlichen Person des Servers; ist sie nicht"
            " wählbar, seiner Vertretung.",
        ),
        *expiry(
            "LICENSES",
            "ablaufende Lizenzen",
            "So viele Tage vor der Fälligkeit entsteht die Aufgabe (1 bis 365): vor dem"
            " Kündigungstermin, wenn es einen gibt, sonst vor dem Ablauf.",
            " Nennt die Kündigungsfrist genau eine Dauer (z. B. „3 Monate zum Laufzeitende“),"
            " ist die Aufgabe am Kündigungstermin fällig. Zugewiesen wird, wer unter"
            " „Zuständig“ steht.",
        ),
        *expiry(
            "CREDENTIALS",
            "ablaufende Zugänge",
            "So viele Tage vor dem Ablauf entsteht die Aufgabe (1 bis 365).",
            " Nicht für deaktivierte oder nicht mehr gefundene Zugänge. Zugewiesen wird, wer"
            " unter „Besitzer“ steht.",
        ),
    )


def _docs_definitions() -> tuple[SettingDefinition, ...]:
    """Anwendung Dokumentation (seit 3.52.0): der Ordner, in dem die Dokumente
    liegen."""
    return (
        SettingDefinition(
            "DOCS_ROOT",
            "Ordner der Dokumente",
            _DOCS_STORE,
            "",
            "UNC-Pfad oder absoluter Pfad, z. B. \\\\server\\doku. Jeder oberste Ordner darin steht"
            " für ein {TERM.one}; unter jedem legt das Portal einen Ordner _Versionen an. Ohne"
            " Konto für die Freigabe liest und schreibt das Portal mit dem Konto, unter dem es"
            " läuft. Leer: Die Anwendung zeigt nur den Hinweis, dass der Ordner fehlt.",
            app=DOCS_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "DOCS_SHARE_USER",
            "Konto für die Freigabe",
            _DOCS_ACCOUNT,
            "",
            "DOMÄNE\\benutzer oder benutzer@domäne. Gesetzt: Das Portal greift auf UNC-Pfade"
            " (Ordner der Dokumente und des Exports) über SMB mit diesem Konto zu, unter Windows"
            " wie im Container. Das Konto braucht dort Lese- und Schreibrechte. Leer: das Konto,"
            " unter dem das Portal läuft. Für lokale Pfade ohne Wirkung.",
            app=DOCS_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "DOCS_SHARE_PASSWORD",
            "Passwort",
            _DOCS_ACCOUNT,
            "",
            "Wird verschlüsselt gespeichert. Ändert sich einer der beiden Ordner, muss es neu"
            " eingegeben werden.",
            kind="secret",
            app=DOCS_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "DOCS_EXPORT_DIR",
            "Ordner für den täglichen Notfall-Export",
            _DOCS_STORE,
            "",
            "UNC-Pfad oder absoluter Pfad, z. B. \\\\server\\notfall. Einmal am Tag schreibt das"
            " Portal dorthin je {TERM.one} ein ZIP mit allen Dateien und je Dokument einer"
            " Seite, die ohne das Portal lesbar ist. Der Ordner darf nicht im Ordner der"
            " Dokumente liegen und sollte auf einem anderen Server stehen. Wer dort lesen"
            " darf, liest alle {TERM.many}. Leer: kein täglicher Export; herunterladen kann"
            " man den Export eines Ordners trotzdem.",
            app=DOCS_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "DOCS_TESSERACT",
            "Pfad des Programms Tesseract",
            _DOCS_OCR,
            "",
            "Nur gebraucht, wenn die mitgelieferte Bibliothek der Texterkennung (tesserocr)"
            " fehlt: Ist sie da, nimmt das Portal sie, und diese Angabe bleibt ohne Wirkung."
            " Sonst: voller Pfad von tesseract bzw. tesseract.exe. Leer: Das Portal sucht das"
            " Programm im Suchpfad des Servers, unter Windows auch unter"
            " Programme\\Tesseract-OCR (dort installiert es der Windows-Installer). Fehlen"
            " Bibliothek und Programm, bleibt die Texterkennung aus; alles andere läuft"
            " weiter. Die Erkennung läuft auf diesem Server, kein Bild verlässt ihn. Wirkt"
            " nach einem Neustart des Portals.",
            app=DOCS_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "DOCS_OCR_LANGUAGES",
            "Sprachen der Texterkennung",
            _DOCS_OCR,
            "deu",
            "Wie Tesseract sie nennt, mehrere mit + verbunden, z. B. deu oder deu+eng."
            " Mitgeliefert sind die Sprachdaten für deu. Für jede weitere Sprache müssen die"
            " Sprachdaten vorhanden sein: beim Programm Tesseract in dessen Ordner tessdata,"
            " bei der Bibliothek in dem Ordner, den die Umgebungsvariable TESSDATA_PREFIX des"
            " Servers nennt (dort dann alle Sprachen, auch deu). Fehlt eine, nimmt das Portal"
            " das Programm, sonst bleibt die Texterkennung aus.",
            app=DOCS_APP,
            gui_only=True,
        ),
    )


def _git_definitions() -> tuple[SettingDefinition, ...]:
    """Anwendung Git (seit 3.53.0)."""
    return (
        SettingDefinition(
            "GIT_MAX_PUSH_MB",
            "Größter Push und größte hochgeladene Datei (MiB)",
            _GIT_LIMITS,
            "50",
            "1 bis 2048. Gilt je Push mit git und je Datei beim Hochladen im Browser. Hinter"
            " einem Webserver gilt zusätzlich dessen Grenze für die Größe einer Anfrage, siehe"
            " docs/git.md. Wirkt nach dem Speichern.",
            kind="int",
            app=GIT_APP,
            gui_only=True,
        ),
    )


def _monitoring_definitions() -> tuple[SettingDefinition, ...]:
    """Schwellen und Takt des Monitorings (seit 3.0.0), im Reiter der Anwendung Monitoring.

    Wo Prometheus und Alertmanager liegen, legt die Installation in der Umgebung fest
    (``MONITORING_DEPLOYMENT_KEYS``); das steht hier nicht.
    """

    def item(key: str, title: str, group: str, default: str, help_text: str) -> SettingDefinition:
        return SettingDefinition(
            key, title, group, default, help_text, kind="int", app=MONITORING_APP
        )

    return (
        item(
            "MONITORING_DISK_WARN_PERCENT",
            "Laufwerk: Warnung unter (Prozent frei)",
            _MON_THRESHOLDS,
            "10",
            "1 bis 50.",
        ),
        item(
            "MONITORING_DISK_CRITICAL_PERCENT",
            "Laufwerk: kritisch unter (Prozent frei)",
            _MON_THRESHOLDS,
            "5",
            "1 bis 50, höchstens die Schwelle der Warnung.",
        ),
        item(
            "MONITORING_FORECAST_CRITICAL_DAYS",
            "Prognose: kritisch, wenn voll in höchstens (Tage)",
            _MON_THRESHOLDS,
            "7",
            "Nur bei sicherer Prognose. Die Warnung folgt der Einstellung „Hervorheben, wenn voll "
            "in weniger als“ der Anwendung Server / Systeme. 1 bis 365.",
        ),
        item(
            "MONITORING_CPU_WARN_PERCENT",
            "CPU: Warnung über (Prozent Auslastung)",
            _MON_THRESHOLDS,
            "90",
            "Mittelwert zwischen zwei kurzen Läufen des Servers (Verwaltung → Server / Systeme). "
            "Je Server überschreibbar auf der Seite des Servers. 50 bis 100.",
        ),
        item(
            "MONITORING_CPU_WARN_MINUTES",
            "CPU: Warnung erst nach (Minuten über der Schwelle)",
            _MON_THRESHOLDS,
            "15",
            "Zwischen zwei Läufen steht der letzte Wert: Ist die Zeit kürzer als der Abstand des "
            "kurzen Laufs, genügt eine Messung. 0 bis 1440.",
        ),
        item(
            "MONITORING_CPU_CRITICAL_PERCENT",
            "CPU: kritisch über (Prozent Auslastung)",
            _MON_THRESHOLDS,
            "95",
            "50 bis 100, mindestens die Schwelle der Warnung.",
        ),
        item(
            "MONITORING_CPU_CRITICAL_MINUTES",
            "CPU: kritisch erst nach (Minuten über der Schwelle)",
            _MON_THRESHOLDS,
            "30",
            "0 bis 1440.",
        ),
        item(
            "MONITORING_MEMORY_WARN_PERCENT",
            "Arbeitsspeicher: Warnung unter (Prozent verfügbar)",
            _MON_THRESHOLDS,
            "10",
            "Verfügbar heißt: frei oder sofort freizugeben (unter Linux MemAvailable, der Cache "
            "zählt mit). Je Server überschreibbar. 1 bis 50.",
        ),
        item(
            "MONITORING_MEMORY_WARN_MINUTES",
            "Arbeitsspeicher: Warnung erst nach (Minuten unter der Schwelle)",
            _MON_THRESHOLDS,
            "15",
            "0 bis 1440.",
        ),
        item(
            "MONITORING_MEMORY_CRITICAL_PERCENT",
            "Arbeitsspeicher: kritisch unter (Prozent verfügbar)",
            _MON_THRESHOLDS,
            "5",
            "1 bis 50, höchstens die Schwelle der Warnung.",
        ),
        item(
            "MONITORING_MEMORY_CRITICAL_MINUTES",
            "Arbeitsspeicher: kritisch erst nach (Minuten unter der Schwelle)",
            _MON_THRESHOLDS,
            "10",
            "0 bis 1440.",
        ),
        item(
            "MONITORING_CPU_DYNAMIC_FACTOR",
            "CPU: dynamische Warnung, Abstand zum gewohnten Wert (0 = aus)",
            _MON_THRESHOLDS,
            "0",
            "Warnung „CPU ungewöhnlich hoch“, wenn die Auslastung über dem Mittel der letzten "
            "7 Tage desselben Servers liegt, und zwar um mehr als so viele Standardabweichungen. "
            "Üblich ist 3; kleiner meldet früher und öfter. Braucht mindestens 3 Tage Verlauf. "
            "Die festen Schwellen gelten weiter. 0 bis 10.",
        ),
        item(
            "MONITORING_CPU_DYNAMIC_MIN_PERCENT",
            "CPU: dynamische Warnung erst über (Prozent Auslastung)",
            _MON_THRESHOLDS,
            "50",
            "Untergrenze, damit ein sonst ruhender Server nicht schon bei wenig Last meldet. "
            "1 bis 100.",
        ),
        item(
            "MONITORING_CPU_DYNAMIC_MINUTES",
            "CPU: dynamische Warnung erst nach (Minuten)",
            _MON_THRESHOLDS,
            "30",
            "0 bis 1440.",
        ),
        item(
            "MONITORING_GROUP_WAIT_SECONDS",
            "Sammeln vor der ersten Nachricht (Sekunden)",
            _MON_NOTIFY,
            "30",
            "Alarme desselben Servers kommen in einer Nachricht. 0 bis 600.",
        ),
        item(
            "MONITORING_GROUP_INTERVAL_MINUTES",
            "Nachträge zur selben Gruppe frühestens nach (Minuten)",
            _MON_NOTIFY,
            "5",
            "1 bis 120.",
        ),
        item(
            "MONITORING_REPEAT_CRITICAL_MINUTES",
            "Erinnern an kritische Alarme alle (Minuten)",
            _MON_NOTIFY,
            "60",
            "Solange der Alarm weder quittiert noch behoben ist. 5 bis 10080.",
        ),
        item(
            "MONITORING_REPEAT_WARNING_HOURS",
            "Erinnern an Warnungen alle (Stunden)",
            _MON_NOTIFY,
            "24",
            "1 bis 720.",
        ),
        item(
            "MONITORING_SYNC_MINUTES",
            "Konfiguration abgleichen alle (Minuten)",
            _MON_NOTIFY,
            "5",
            "Das Portal schreibt die Konfiguration von Prometheus und Alertmanager neu, wenn sich "
            "etwas geändert hat. Gespeicherte Einstellungen und Ziele gelten sofort. 1 bis 60.",
        ),
        item(
            "MONITORING_HEARTBEAT_MINUTES",
            "Externe Zulieferer melden den Heartbeat alle (Minuten)",
            _MON_NOTIFY,
            "1",
            "Nur für Server mit Inventarisierung „extern“. Bleiben drei Läufe aus (plus eine "
            "Minute Spiel), zählen die Ergebnisse des Zulieferers nicht mehr, und der Alarm "
            "ZuliefererMeldetNicht steht an: bei 1 nach 4 Minuten, bei 5 nach 16. Die Prüfungen "
            "des Portals selbst laufen weiter jede Minute. 1 bis 60.",
        ),
        item(
            "MONITORING_PUSH_INTERVAL_MINUTES",
            "Gemeldete Prüfungen melden sich alle (Minuten)",
            _MON_NOTIFY,
            "1440",
            "Erwarteter Abstand einer gemeldeten Prüfung (seit 3.42.0), die per API keinen eigenen"
            " nennt (interval_minutes). Bleibt die Meldung das Anderthalbfache davon aus, gilt die"
            " Prüfung als veraltet (Alarm PruefungVeraltet). 1 bis 525600.",
        ),
        SettingDefinition(
            "MONITORING_PUSH_TEAM_RULES",
            "Gemeldete Prüfungen: {TERM.one} nach Name (eine Regel je Zeile)",
            _MON_NOTIFY,
            "",
            "Seit 3.45.0: Zuordnungsregeln „Muster = {TERM.one}“, z. B. „Backup * = Betrieb“; *"
            " steht für beliebigen Text, Groß- und Kleinschreibung zählen nicht, die erste"
            " passende Regel gilt. Sie greifen, wenn eine Prüfung mit ihrer ersten Meldung"
            " entsteht und die Meldung kein team nennt, und auf Knopfdruck unter Verwaltung →"
            " {TERM.one} fehlt; ein gesetztes {TERM.one} ändern sie nie. Keine Kommas.",
            kind="list",
            app=MONITORING_APP,
            gui_only=True,
        ),
        SettingDefinition(
            "MONITORING_WEEKLY_DAY",
            "Wochenübersicht: Wochentag",
            _MON_NOTIFY,
            "0",
            "Seit 3.44.0: Tag, an dem die Abonnements „wöchentlich“ ihre Übersicht bekommen"
            " (docs/benachrichtigungen.md).",
            kind="choice",
            app=MONITORING_APP,
            choices=(
                ("0", "Montag"),
                ("1", "Dienstag"),
                ("2", "Mittwoch"),
                ("3", "Donnerstag"),
                ("4", "Freitag"),
                ("5", "Samstag"),
                ("6", "Sonntag"),
            ),
        ),
        SettingDefinition(
            "MONITORING_WEEKLY_TIME",
            "Wochenübersicht: Uhrzeit",
            _MON_NOTIFY,
            "07:00",
            "HH:MM in der Zeitzone des Portals. Scheitert der Versand an ein Ziel, versucht das"
            " Portal es am selben Tag alle 30 Minuten erneut.",
            app=MONITORING_APP,
        ),
        SettingDefinition(
            "MONITORING_WATCHDOG",
            "Ausgefallene Dienste von selbst neu starten (nur Windows)",
            _MON_BUNDLE,
            "true",
            "Seit 4.13.0: Lauscht Prometheus, Alertmanager, Blackbox Exporter oder Grafana bei"
            " zwei Prüfungen hintereinander nicht mehr auf seinem Port, startet das Portal die"
            " geplante Aufgabe des Dienstes neu: höchstens einmal in fünf Minuten und höchstens"
            " dreimal hintereinander. Jeder Versuch steht im Änderungsprotokoll und unter"
            " Monitoring → Zustand. Unter Docker wirkt der Schalter nicht; dort startet Docker"
            " die Container neu.",
            kind="bool",
            app=MONITORING_APP,
            gui_only=True,
        ),
    )


DEFINITIONS: tuple[SettingDefinition, ...] = (
    SettingDefinition("PORTAL_TITLE", "Titel", _GENERAL, "Infrastruktur-Portal"),
    SettingDefinition("DISPLAY_TIMEZONE", "Zeitzone", _GENERAL, "Europe/Berlin"),
    SettingDefinition(
        "TEAM_TERM",
        "Bezeichnung für ein Team",
        _GENERAL,
        DEFAULT_TERM,
        "Seit 5.0.0. So heißt auf allen Seiten und in allen Nachrichten die Gruppe, der Benutzer"
        " und Einträge zugeordnet sind. Wirkt sofort. Schon geschriebene Texte bleiben, etwa im"
        " Änderungsprotokoll. Technische Namen heißen immer „sachgebiet“: Metriken und ihre"
        " Labels, Platzhalter der Ticket-Vorlagen und Spalten der CSV-Exporte.",
        kind="choice",
        choices=tuple((key, forms.one) for key, forms in TERMS.items()),
        gui_only=True,
    ),
    SettingDefinition(
        "SESSION_TTL_HOURS", "Höchstdauer einer Sitzung (Stunden)", _SESSIONS, "8", kind="int"
    ),
    SettingDefinition(
        "SESSION_IDLE_MINUTES",
        "Sitzung endet ohne Aktivität (Minuten)",
        _SESSIONS,
        "30",
        kind="int",
    ),
    SettingDefinition(
        "LOGIN_SHOW_VERSION",
        "Version auf der Anmeldeseite zeigen",
        _LOGIN_PAGE,
        "false",
        "Aus: Die Version sieht nur, wer angemeldet ist. An: Sie steht auch auf der Anmeldeseite, "
        "für jeden lesbar, der die Seite erreicht. Nur einschalten, wenn das Portal allein intern "
        "erreichbar ist.",
        kind="bool",
    ),
    SettingDefinition(
        "PORTAL_ENVIRONMENT",
        "Umgebung",
        _GENERAL,
        "",
        "Kennzeichen wie „Test“ oder „Produktion“, höchstens 30 Zeichen. Steht in der Fußzeile "
        "aller Seiten und auf der Seite „Hinweise“, auch ohne Anmeldung. Leer = nichts.",
    ),
    SettingDefinition(
        "LOGIN_CONTACT",
        "Kontakt bei Problemen mit der Anmeldung",
        _LOGIN_PAGE,
        "",
        "Zum Beispiel „IT-Betrieb, Tel. 1234“, höchstens 300 Zeichen. Steht auf der Seite "
        "„Hinweise“, die jeder ohne Anmeldung lesen kann. Leer = nichts.",
    ),
    SettingDefinition(
        "LOGIN_NOTICE",
        "Nutzungshinweis",
        _LOGIN_PAGE,
        "",
        "Zum Beispiel „Nur für berechtigte Personen. Anmeldungen werden protokolliert.“, "
        "höchstens 1000 Zeichen. Steht auf der Seite „Hinweise“, die jeder ohne Anmeldung "
        "lesen kann. Leer = nichts.",
    ),
    SettingDefinition(
        "AUTH_AD_ENABLED",
        "AD-Anmeldung",
        _LOGIN,
        "false",
        "Anmelden mit benutzer@domäne oder DOMÄNE\\benutzer und dem AD-Passwort."
        " Braucht den AD-Zugang (AD_BIND_USER).",
        kind="bool",
        gui_only=True,
    ),
    SettingDefinition(
        "AUTH_AD_DOMAINS",
        "Erlaubte Domänen",
        _LOGIN,
        "",
        "DNS-Namen, einer pro Zeile, z. B. firma.example",
        kind="list",
        gui_only=True,
    ),
    SettingDefinition(
        "AUTH_AD_REQUIRE_GROUP",
        "Zugang nur für Mitglieder von",
        _LOGIN,
        "",
        "dns-domäne\\Gruppe, eine pro Zeile; verschachtelte Gruppen zählen mit",
        kind="list",
        gui_only=True,
    ),
    SettingDefinition(
        "AUTH_LOCAL_LOGIN",
        "Anmeldung mit Portal-Passwort",
        _LOGIN,
        "admins_only",
        "Gilt nur, solange die AD-Anmeldung an ist. Lokale Admins bleiben der Notzugang.",
        kind="choice",
        choices=(("admins_only", "nur Admins"), ("all", "alle")),
        gui_only=True,
    ),
    SettingDefinition(
        "AUTH_AD_RECHECK_MINUTES",
        "Laufende Sitzungen gegen das AD prüfen (Minuten)",
        _LOGIN,
        "15",
        "Konto deaktiviert oder nicht mehr in der Gruppe: Sitzung endet."
        " 0 = nur bei der Anmeldung.",
        kind="int",
        gui_only=True,
    ),
    SettingDefinition(
        "USER_INACTIVE_DAYS",
        "Konten ohne Anmeldung sperren nach (Tagen)",
        _SESSIONS,
        "0",
        "0 = aus. Admins sind ausgenommen. Gesperrt wird bei der nächsten Anmeldung.",
        kind="int",
    ),
    SettingDefinition(
        "AUDIT_RETENTION_DAYS",
        "Änderungsprotokoll aufbewahren (Tage)",
        _RETENTION,
        "365",
        kind="int",
    ),
    SettingDefinition(
        "CERT_TICKETS_PROJECT",
        "Projekt",
        _CERT_TICKETS,
        "",
        "Ohne Projekt gibt es keine Tickets.",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_ASSIGNED_TO",
        "Zugewiesen an",
        _CERT_TICKETS,
        "",
        "Zum Beispiel FIRMA\\jdoe",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_PARENT_ID",
        "Übergeordnetes Element",
        _CERT_TICKETS,
        "",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_THRESHOLD_DAYS",
        "Ticket ab so vielen Tagen vor Ablauf",
        _CERT_TICKETS,
        "45",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_DUE_DAYS_BEFORE_EXPIRY",
        "Fällig so viele Tage vor Ablauf",
        _CERT_TICKETS,
        "1",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_SKIP_STATUSES",
        "Status ohne Ticket",
        _CERT_TICKETS,
        "Gelöscht,Ersetzt",
        "Ein Eintrag pro Zeile.",
        kind="list",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_AUTO",
        "Automatisch anlegen",
        _CERT_TICKETS,
        "false",
        "Erst einschalten, wenn der Probelauf stimmt.",
        kind="bool",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "CERT_TICKETS_INTERVAL_MINUTES",
        "Abstand der Läufe (Minuten)",
        _CERT_TICKETS,
        "60",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "SYSTEMS_HISTORY_DAYS",
        "Verlauf aufbewahren (Tage)",
        _SYSTEMS,
        "365",
        "Ältere Einträge des Verlaufs entfernt das Portal beim Eingang der nächsten Meldung. "
        "30 bis 3650.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_PATCH_GRACE_DAYS",
        "Karenz nach dem Patchday (Tage)",
        _PATCH,
        "14",
        "Erst so viele Tage nach dem Patchday (zweiter Dienstag des Monats) gilt ein Server ohne"
        " das Update als „Patchday fehlt“. 0 bis 90, kleiner als „Laufzeit ohne Neustart"
        " hervorheben ab“.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_UPTIME_WARN_DAYS",
        "Laufzeit ohne Neustart hervorheben ab (Tage)",
        _PATCH,
        "45",
        "Ein Server, der so lange läuft, hat seit zwei Patchdays kein Update mit Neustart"
        " übernommen. 1 bis 3650, größer als „Karenz nach dem Patchday“.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_FORECAST_WINDOW_DAYS",
        "Fenster der Prognose (Tage)",
        _FORECAST,
        "30",
        "Aus den Messungen dieser Tage rechnet das Portal, wann ein Laufwerk voll ist. 7 bis 365.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_FORECAST_WARN_DAYS",
        "Hervorheben, wenn voll in weniger als (Tage)",
        _FORECAST,
        "30",
        "Gilt für die Spalte „voll in“ und den Filter der Serverliste. 1 bis 365.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_FORECAST_JUMP_PERCENT",
        "Sprung, ab dem die Prognose neu beginnt (Prozent)",
        _FORECAST,
        "10",
        "Ändert sich die Belegung zwischen zwei Messungen um mehr als diesen Anteil der Größe"
        " (Sicherung, Aufräumen), zählt nur der Verlauf danach. 1 bis 100.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_SUPPORT_WARN_DAYS",
        "Support-Ende ankündigen ab (Tage vorher)",
        _CHECKS,
        "180",
        "So viele Tage vor dem letzten Patchday des Betriebssystems trägt ein Server das"
        " Kennzeichen „Support-Ende“; danach bleibt es. 0 = erst nach dem Ende. 0 bis 1825.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_DEFENDER_SIGNATURE_DAYS",
        "Defender: Signaturen höchstens (Tage alt)",
        _CHECKS,
        "7",
        "Sind die Signaturen bei der Meldung älter, trägt der Server das Kennzeichen"
        " „Defender“, ebenso bei abgeschaltetem Echtzeitschutz. 1 bis 90.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_SERVICE_EXCLUDE",
        "Dienste ohne Kennzeichen „steht“",
        _CHECKS,
        "",
        "Ein Dienst pro Zeile, Name oder Anzeigename, * und ? als Platzhalter, z. B. gupdate."
        " Windows-eigene Dienste und solche, die über einen Auslöser starten, zählen ohnehin"
        " nicht.",
        kind="list",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_TASK_EXCLUDE",
        "Geplante Aufgaben ohne Kennzeichen",
        _CHECKS,
        "",
        "Eine Aufgabe pro Zeile, Pfad wie \\Ordner\\Name oder nur der Name, * und ? als"
        " Platzhalter. Aufgaben unter \\Microsoft\\ und die Update-Aufgaben von Edge zählen"
        " ohnehin nicht.",
        kind="list",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_RUNTIME_WARN_DAYS",
        "Laufzeiten: Support-Ende ankündigen ab (Tage vorher)",
        _CHECKS,
        "90",
        "So viele Tage vor dem Support-Ende von PHP, Java oder .NET trägt ein Server das"
        " Kennzeichen „Laufzeit: Support-Ende“; danach bleibt es. 0 = erst nach dem Ende."
        " 0 bis 1825.",
        kind="int",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "SYSTEMS_RUNTIME_EXCLUDE",
        "Laufzeiten ohne Kennzeichen",
        _CHECKS,
        "",
        "Eine Laufzeit pro Zeile mit Name und Zweig, z. B. PHP 8.1 oder Java 8, * und ? als"
        " Platzhalter (Java * nimmt Java ganz aus). Die Laufzeit bleibt im Inventar und trägt"
        " dort den Hinweis „Ausnahme“.",
        kind="list",
        app=SYSTEMS_APP,
    ),
    SettingDefinition(
        "INVENTORY_ENABLED",
        "Server selbst abfragen",
        _INVENTORY,
        "false",
        "Fragt Windows-Server mit Inventarisierung „automatisch“ über WinRM ab"
        " (PowerShell-Remoting). Braucht Konto und Passwort.",
        kind="bool",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_USER",
        "Konto",
        _INV_WINDOWS,
        "",
        "DOMÄNE\\benutzer oder benutzer@domäne. Das Konto braucht auf jedem Server Zugang zu"
        " WinRM: Mitglied der Gruppe „Remoteverwaltungsbenutzer“ oder Administrator.",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_PASSWORD",
        "Passwort",
        _INV_WINDOWS,
        "",
        kind="secret",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_AUTH",
        "Anmeldeverfahren",
        _INV_WINDOWS,
        "negotiate",
        "Negotiate nimmt Kerberos, wenn möglich, sonst NTLM.",
        kind="choice",
        choices=(("negotiate", "Negotiate"), ("ntlm", "NTLM"), ("kerberos", "Kerberos")),
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_HTTPS",
        "HTTPS (Port 5986)",
        _INV_WINDOWS,
        "true",
        "Aus: HTTP auf Port 5985; die Nachrichten verschlüsselt dann das Anmeldeverfahren.",
        kind="bool",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_VERIFY_TLS",
        "Zertifikat der Server prüfen",
        _INV_WINDOWS,
        "true",
        "Aus nur für Server mit selbst signiertem Zertifikat.",
        kind="bool",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_PORT",
        "Port",
        _INV_WINDOWS,
        "",
        "Leer: 5986 mit HTTPS, sonst 5985.",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_INTERVAL_HOURS",
        "Abstand je Server (Stunden)",
        _INVENTORY,
        "24",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_STATE_MINUTES",
        "Abstand des kurzen Laufs je Server (Minuten)",
        _INVENTORY,
        "15",
        "Zwischen zwei vollen Abfragen liest das Portal nur Neustart, Laufwerke, Dienste, die "
        "Auslastung und geplante Aufgaben, damit Alarme dazu höchstens so alt sind. 0 = aus, "
        "sonst 5 bis 1440.",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_PAUSE_AFTER_DAYS",
        "Pausieren nach so vielen Tagen ohne Erfolg",
        _INVENTORY,
        "7",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_RETRY_DAYS",
        "Pausierte Server erneut versuchen nach (Tagen)",
        _INVENTORY,
        "30",
        "0 = nie.",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_TIMEOUT_SECONDS",
        "Zeitgrenze je Server (Sekunden)",
        _INVENTORY,
        "30",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_PARALLEL",
        "Gleichzeitige Abfragen",
        _INVENTORY,
        "4",
        "So viele Server fragt ein Lauf zugleich ab, 1 bis 8. 1 = einer nach dem anderen.",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_ALLOWED_NETWORKS",
        "Zusätzlich erlaubte Netze",
        _INVENTORY,
        "",
        "Private Adressen sind immer erlaubt. Ein Netz pro Zeile, z. B. 127.0.0.1/32, wenn das"
        " Portal seinen eigenen Rechner abfragen soll.",
        kind="list",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_SSH_USER",
        "Linux: Konto für SSH",
        _INV_LINUX,
        "inventar",
        "Seit 2.16.0 fragt das Portal Linux-Server (Debian, Red-Hat-Familie) über SSH ab. Das"
        " Konto braucht auf den Servern keine besonderen Rechte, nur den öffentlichen Schlüssel"
        " unten in authorized_keys. Anleitung: docs/systeme.md, „Linux-Server“.",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_SSH_PORT",
        "Linux: Port für SSH",
        _INV_LINUX,
        "22",
        "1 bis 65535.",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_SSH_KEY",
        "Linux: Schlüssel des Portals",
        _INV_LINUX,
        "",
        "Das Portal erzeugt den Schlüssel selbst; der private Teil verlässt das Portal nicht."
        " Den öffentlichen Teil auf jedem Linux-Server in authorized_keys des Kontos eintragen.",
        kind="secret",
        app=SYSTEMS_APP,
        gui_only=True,
        generated=True,
    ),
    SettingDefinition(
        "INVENTORY_FOLDERS",
        "Ordner, deren Größe abgefragt wird",
        _INV_FOLDERS,
        "",
        "Ein Ordner pro Zeile, z. B. C:\\Temp. Die Seite eines Servers zeigt die Größe unter"
        " „Ordnergrößen“. Leer = keine. Gilt für die Abfrage durch das Portal; das Sammelskript"
        " bekommt die Ordner über -FolderPath.",
        kind="list",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "INVENTORY_FOLDER_SECONDS",
        "Zeit für die Ordnergrößen (Sekunden)",
        _INV_FOLDERS,
        "20",
        "Für alle Ordner eines Servers zusammen, 5 bis 600. Was bis dahin nicht gezählt ist,"
        " fehlt; die Größe steht dann als Mindestwert. Die Abfrage eines Servers dauert"
        " entsprechend länger. Gemessen: rund 7.000 (erster Lauf) bis 27.000 Dateien je Sekunde.",
        kind="int",
        app=SYSTEMS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_SHARE_USER",
        "Lesekonto der Freigaben",
        _SOFTWARE_ACCOUNT,
        "",
        "DOMÄNE\\benutzer oder benutzer@domäne. Braucht auf den Freigaben mit den Installern nur"
        " Leserechte. Für Ordner als lokaler Pfad im Container nicht nötig.",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_SHARE_PASSWORD",
        "Passwort",
        _SOFTWARE_ACCOUNT,
        "",
        kind="secret",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_ROOT",
        "Stammordner (Unterordner automatisch aufnehmen)",
        _SOFTWARE,
        "",
        "Leer: Produkte werden einzeln mit ihrem Ordner angelegt. Gesetzt, z. B."
        " \\\\dateiserver.example.com\\software: Jeder Unterordner wird beim Einlesen ein Produkt;"
        " entfernte bleiben ausgeblendet.",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_SCAN_HOURS",
        "Ordner einlesen alle (Stunden)",
        _SOFTWARE,
        "24",
        "Unveränderte Dateien (gleiche Größe und Änderungszeit) lädt das Portal nicht erneut.",
        kind="int",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_MAX_FILE_MB",
        "Größte gelesene Datei (MB)",
        _SOFTWARE,
        "2048",
        "Größere Installer erscheinen mit Hinweis, ohne Version.",
        kind="int",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_INSTALL_TIMEOUT_MINUTES",
        "Zeitgrenze einer Installation (Minuten)",
        _SOFTWARE,
        "30",
        "Läuft eine Installation länger, beendet das Portal das Programm auf dem Server und"
        " meldet den Auftrag als fehlgeschlagen. 1 bis 240.",
        kind="int",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_SCCM_RESCAN_MINUTES",
        "Neuabfrage nach „SCCM neu abfragen“ (Minuten)",
        _SOFTWARE,
        "10",
        "So lange nach dem Anstoßen von Scan und Bewertung im SCCM-Client fragt das Portal den"
        " Server voll neu ab. 1 bis 240.",
        kind="int",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_INSTALL_WINDOWS",
        "Installationsfenster je Umgebung",
        _SOFTWARE,
        "",
        "Eine Zeile je Umgebung des Servers, z. B. „Produktion: Mo-Fr 18:00-06:00; Sa-So“ oder"
        " „Test: jederzeit“. Tage Mo bis So, Bereiche wie Mo-Fr, „täglich“; ohne Uhrzeit der"
        " ganze Tag; endet die Zeit vor ihrem Beginn, reicht sie in den nächsten Tag. „*“ gilt"
        " für alle übrigen Umgebungen und Server ohne Umgebung. Ohne Zeile: jederzeit. Zeiten in"
        " der Zeitzone der Anzeige; keine Kommas.",
        kind="list",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SOFTWARE_TIMEOUT_SECONDS",
        "Zeitgrenze der Verbindung (Sekunden)",
        _SOFTWARE,
        "30",
        kind="int",
        app=SOFTWARE_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_SC_URL",
        "Adresse des Security Center",
        _VULN_CONN,
        "",
        "Mit https://, z. B. https://sc.example.org. Leer: kein Abruf.",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_SC_ACCESS_KEY",
        "API-Schlüssel (Access Key)",
        _VULN_CONN,
        "",
        "Schlüssel eines Kontos, das im Security Center nur lesen darf.",
        kind="secret",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_SC_SECRET_KEY",
        "API-Schlüssel (Secret Key)",
        _VULN_CONN,
        "",
        kind="secret",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_SC_VERIFY_TLS",
        "Zertifikat des Security Center prüfen",
        _VULN_CONN,
        "true",
        "Nur abschalten, wenn das Security Center ein Zertifikat trägt, dem dieser Server"
        " nicht vertraut.",
        kind="bool",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_FETCH_TIMES",
        "Abrufen um (Uhrzeit)",
        _VULN,
        "06:00",
        "Täglich zu dieser Uhrzeit, in der Zeitzone der Anzeige. Mehrere Uhrzeiten mit Komma,"
        " z. B. 06:00, 14:00.",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_KEEP_FIXED_DAYS",
        "Behobene Funde aufbewahren (Tage)",
        _VULN,
        "90",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_PLUGIN_TEXT_MAX",
        "Ausgabe eines Plugins höchstens (Zeichen)",
        _VULN,
        "20000",
        "Längere Ausgaben werden gekürzt gespeichert; die Suche nach einem Pfad sieht nur den"
        " gespeicherten Teil.",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_INCLUDE_WAS",
        "Auch Funde der Web-Anwendungs-Scans",
        _VULN,
        "false",
        kind="bool",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_TIMEOUT_SECONDS",
        "Zeitgrenze einer Anfrage (Sekunden)",
        _VULN_CONN,
        "120",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_DUE_CRITICAL",
        "Frist Kritisch (Tage)",
        _VULN_DUE,
        "7",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_DUE_HIGH",
        "Frist Hoch (Tage)",
        _VULN_DUE,
        "14",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_DUE_MEDIUM",
        "Frist Mittel (Tage)",
        _VULN_DUE,
        "30",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_DUE_LOW",
        "Frist Niedrig (Tage)",
        _VULN_DUE,
        "90",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_DUE_EXPLOIT_PERCENT",
        "Frist bei bekanntem Exploit (Prozent)",
        _VULN_DUE,
        "50",
        "50 halbiert die Frist, 100 lässt sie unverändert.",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_DUE_EXTERNAL_PERCENT",
        "Frist bei extern erreichbarem Server (Prozent)",
        _VULN_DUE,
        "50",
        "Wirkt zusätzlich zum Exploit: Mit beiden Merkmalen bleibt bei 50 und 50 ein Viertel.",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_ALERT_FETCH_DAYS",
        "Alarm, wenn kein Abruf gelang seit (Tage)",
        _VULN_ALERT,
        "2",
        "Das Monitoring meldet eine Warnung, wenn der letzte erfolgreiche Abruf aus dem Security"
        " Center länger zurückliegt. Nur wenn Adresse und Schlüssel eingetragen sind. 0 schaltet"
        " den Alarm ab, höchstens 90.",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_METRICS_MAX",
        "Einzelne Funde für Prometheus höchstens",
        _VULN_ALERT,
        "2000",
        "Die Zählungen je Server gehen immer vollständig an Prometheus. Einzelne Funde für die"
        " Tabellen in Grafana nur bis zu dieser Zahl, die dringendsten zuerst (höchster"
        " Schweregrad, früheste Frist). 0 schaltet die einzelnen Funde ab, höchstens 20000.",
        kind="int",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_MIN_SEVERITY",
        "Funde ab Schweregrad",
        _VULN,
        "low",
        kind="choice",
        choices=(
            ("low", "Niedrig"),
            ("medium", "Mittel"),
            ("high", "Hoch"),
            ("critical", "Kritisch"),
        ),
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "VULN_AUTO_PATTERNS",
        "Automatisch behoben (ein Muster je Zeile)",
        _VULN_DUE,
        ",".join(DEFAULT_AUTO_PATTERNS),
        "Funde, die der regelmäßige Patchlauf erledigt. „family:“ davor prüft die Plugin-Familie,"
        " „name:“ den Namen der Schwachstelle, ohne Vorsatz beides; * steht für beliebigen Text."
        " Groß- und Kleinschreibung zählen nicht. Eine Änderung gilt auch für den Bestand.",
        kind="list",
        app=VULNERABILITIES_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_INTERVAL_MINUTES",
        "Abstand der Berichte (Minuten)",
        _SAP,
        "5",
        "So oft meldet das Skript hana-abfrage.py (Zeitplan auf dem Rechner des Skripts). Bleiben"
        " drei Berichte aus, zeigt die Anwendung den Stand einer Datenbank als veraltet."
        " 1 bis 1440.",
        kind="int",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_LICENSE_WARN_DAYS",
        "Warnung vor Ablauf der Lizenz (Tage)",
        _SAP_RULES,
        "30",
        "So viele Tage vor dem Ablauf einer Lizenz der Datenbank zeigt die Anwendung eine Warnung."
        " Abgelaufen oder gesperrt gilt immer als Fehler. 0 schaltet die Warnung ab, höchstens"
        " 365.",
        kind="int",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_BACKUP_DATA_MAX_HOURS",
        "Daten-Backup höchstens alt (Stunden)",
        _SAP_RULES,
        "26",
        "Liegt das letzte erfolgreiche Daten-Backup (voll, differenziell, inkrementell oder"
        " Snapshot) länger zurück, gilt das als Fehler. 0 prüft das Alter nicht, höchstens 8760.",
        kind="int",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_BACKUP_LOG_MAX_MINUTES",
        "Log-Backup höchstens alt (Minuten)",
        _SAP_RULES,
        "60",
        "Liegt das letzte erfolgreiche Log-Backup länger zurück, gilt das als Fehler. Ohne"
        " Log-Backup im Katalog wird nichts geprüft. 0 prüft das Alter nicht, höchstens 10080.",
        kind="int",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_CERT_WARN_DAYS",
        "Warnung vor Ablauf eines Zertifikats der HANA (Tage)",
        _SAP_RULES,
        "30",
        "So viele Tage vor dem Ablauf eines eigenen Zertifikats der HANA (Speicher der PSE) zeigt"
        " die Anwendung eine Warnung; abgelaufen gilt als Fehler. 0 schaltet die Warnung ab,"
        " höchstens 365. Seit 3.45.0.",
        kind="int",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_SHORTDUMPS_WARN",
        "Warnung ab Kurzdumps je Mandant und Tag",
        _SAP_RULES,
        "1",
        "Ab so vielen Kurzdumps (ST22) eines Mandanten an einem Tag zeigt die Anwendung eine"
        " Warnung. 0 zeigt nur die Zahl. Braucht schema in hana-abfrage.ini. Seit 3.45.0.",
        kind="int",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_IDOC_ERROR_STATUS",
        "IDoc-Status, die als Fehler zählen",
        _SAP_RULES,
        "02,04,05,07,09,11,20,21,23,26,27,29,31,34,37,51,54,56,57,60,63,65,68",
        "Status aus zwei Ziffern; ausgehend unter 50, eingehend ab 50. Die Vorgabe stammt von"
        " einem Anbieter für EDI (ecosio), SAP selbst veröffentlicht keine solche Liste; die"
        " Texte stehen im SAP-System unter WE47. Seit 3.45.0.",
        kind="list",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "SAP_TEAM_RULES",
        "{TERM.one} nach SID (eine Regel je Zeile)",
        _SAP,
        "",
        "Zuordnungsregeln „Muster = {TERM.one}“, z. B. „P* = Basis“ oder „H01 = Finanzen“; * steht"
        " für beliebigen Text, Groß- und Kleinschreibung zählen nicht, die erste passende Regel"
        " gilt. Sie greifen, wenn ein System mit seinem ersten Bericht entsteht, und auf Knopfdruck"
        " unter Verwaltung → {TERM.one} fehlt; ein von Hand gesetztes {TERM.one} ändern sie nie."
        " Keine Kommas.",
        kind="list",
        app=SAP_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_EPICS",
        "Epics (eine Nummer je Zeile)",
        _TICKETS,
        "",
        "Nummern der Epics, unter denen Aufgaben entstehen dürfen. Alles darunter liest das"
        " Portal aus Azure DevOps, auch das Projekt. Höchstens 50.",
        kind="list",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_PARENT_TYPES",
        "Aufgaben entstehen unter (Typ, einer je Zeile)",
        _TICKETS,
        "User Story",
        "So wie der Typ im Projekt heißt, z. B. User Story oder Product Backlog Item. Unter"
        " diesen Elementen wird nicht weitergelesen.",
        kind="list",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_HIDDEN_STATES",
        "Nicht zur Auswahl in diesen Zuständen (einer je Zeile)",
        _TICKETS,
        "Closed,Removed,Done,Geschlossen,Entfernt,Erledigt",
        "Elemente in einem dieser Zustände fehlen in den Listen. Die eingetragenen Epics"
        " selbst stehen immer da.",
        kind="list",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_CACHE_MINUTES",
        "Hierarchie neu lesen nach (Minuten)",
        _TICKETS,
        "5",
        "So lange gilt der gelesene Stand; „Hierarchie neu laden“ liest sofort. 0 liest bei"
        " jedem Aufruf, höchstens 1440.",
        kind="int",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_TASK_TYPE",
        "Typ der neuen Aufgabe",
        _TICKETS_TASK,
        "",
        "Leer: der Typ aus Verwaltung → Anbindungen, Abschnitt „Azure DevOps“ (Vorgabe Task).",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_TENANT_REQUIRED",
        "Mandant ist Pflicht",
        _TICKETS_TASK,
        "false",
        "Vorgabe: aus. Eingeschaltet verlangt das Formular mindestens einen Mandanten. Die"
        " gewählten Mandanten werden die Tags der Aufgabe.",
        kind="bool",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_STORY_TASKS",
        "Aufgaben zur User Story (ein Name je Zeile)",
        _TICKETS_TASK,
        "Umsetzung,Test",
        "Diese Aufgaben legt „Aufgaben zur User Story anlegen“ unter Tickets →"
        " Spezialfunktionen an, in dieser Reihenfolge. Der Name steht im Titel vor dem der User"
        " Story, z. B. „Test: …“. Höchstens 10 Namen, je höchstens 60 Zeichen; leer gilt die"
        " Vorgabe.",
        kind="list",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_FIELD_POINTS",
        "Feld der Story Points (Referenzname)",
        _TICKETS_TASK,
        "Microsoft.VSTS.Scheduling.StoryPoints",
        "Für „Aufgaben zur User Story anlegen“ unter Tickets → Spezialfunktionen. Kennt der"
        " Typ der Aufgabe das Feld nicht, bleibt es weg.",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETS_FIELD_PRIORITY",
        "Feld der Priorität (Referenzname)",
        _TICKETS_TASK,
        "Microsoft.VSTS.Common.Priority",
        "Ebenso. Ein eigener Prozess nennt hier sein Feld, z. B. Custom.Prioritaet.",
        app=TICKETS_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_PROJECTS",
        "Projekte (Teil des Namens, einer je Zeile)",
        _BOARD_SCOPE,
        "",
        "Gelesen werden die Projekte, deren Name einen dieser Teile enthält. Leer liest alle"
        " Projekte, die der Zugang zu Azure DevOps sieht.",
        kind="list",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_EXCLUDED_STATES",
        "Nicht in diesen Zuständen (einer je Zeile)",
        _BOARD_SCOPE,
        "Closed,Removed,Done,Geschlossen,Entfernt,Erledigt",
        "Tickets in einem dieser Zustände gelten als erledigt und fehlen in der Übersicht.",
        kind="list",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_EXCLUDED_TYPES",
        "Nicht diese Typen (einer je Zeile)",
        _BOARD_SCOPE,
        "User Story,Epic,Feature",
        "So wie der Typ im Projekt heißt. Heißt derselbe Typ je nach Prozess verschieden,"
        " stehen beide Namen hier.",
        kind="list",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_EXCLUDED_TAG",
        "Nicht mit diesem Tag (Teil des Tags)",
        _BOARD_SCOPE,
        "",
        "Tickets, deren Tags diesen Text enthalten, fehlen in der Übersicht. Leer: keine Ausnahme.",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_FIELD_PRIORITY",
        "Feld der Priorität (Referenzname)",
        _BOARD_DAYS,
        "Microsoft.VSTS.Common.Priority",
        "Das mitgelieferte Feld kennt 1 bis 4. Ein eigener Prozess nennt hier sein Feld, z. B."
        " Custom.Prioritaet.",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_DAYS_BY_PRIORITY",
        "Frist je Priorität (Priorität=Tage, eine je Zeile)",
        _BOARD_DAYS,
        "1=3,2=7,3=14,4=30",
        "Tage ohne Änderung, ab denen ein Ticket dieser Priorität als liegengeblieben gilt,"
        " z. B. Hoch=7. Groß- und Kleinschreibung zählen nicht.",
        kind="list",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_DAYS_DEFAULT",
        "Frist ohne Priorität (Tage)",
        _BOARD_DAYS,
        "30",
        "Gilt für Tickets ohne Priorität und für Prioritäten, die oben nicht stehen.",
        kind="int",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "TICKETBOARD_INTERVAL_MINUTES",
        "Abruf im Hintergrund alle (Minuten)",
        _BOARD_FETCH,
        "360",
        "0 schaltet den Abruf im Hintergrund aus; dann liest nur „Jetzt abrufen“. Höchstens"
        " 10080 (eine Woche). Je Abruf mit Stand entsteht ein Wert im Verlauf. Das Terminfeld"
        " ist das Fälligkeitsfeld der Anbindung Azure DevOps.",
        kind="int",
        app=TICKETBOARD_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "ADWATCH_GROUPS",
        "Gruppen (Domäne\\Gruppe, eine je Zeile)",
        _WATCH_GROUPS,
        "",
        "Zum Beispiel firma.example\\Gruppe-Admins. Nur für diese Gruppen liest und speichert das"
        " Portal die Mitglieder. Nimmt man eine Gruppe heraus, löscht die nächste Prüfung"
        " ihre Mitglieder und Änderungen.",
        kind="list",
        app=ADWATCH_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "ADWATCH_NESTED",
        "Mitglieder verschachtelter Gruppen mitzählen",
        _WATCH_GROUPS,
        "true",
        "Aus: nur direkte Mitglieder. Ein Wechsel erzeugt bei der nächsten Prüfung einmalig"
        " Änderungen für alle, die dadurch dazukommen oder wegfallen.",
        kind="bool",
        app=ADWATCH_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "ADWATCH_INTERVAL_MINUTES",
        "Prüfung im Hintergrund alle (Minuten)",
        _WATCH_CHECK,
        "1440",
        "0 schaltet die Prüfung im Hintergrund aus; dann prüft nur „Jetzt prüfen“. Höchstens"
        " 10080 (eine Woche).",
        kind="int",
        app=ADWATCH_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "ADWATCH_ALERT",
        "Änderungen als Warnung an das Monitoring melden",
        _WATCH_CHECK,
        "true",
        "Die Warnung nennt Gruppe und Domäne, keine Personen. Wohin sie geht, bestimmen die"
        " Ziele der Anwendung Monitoring.",
        kind="bool",
        app=ADWATCH_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "ADWATCH_ALERT_HOURS",
        "Warnung bleibt stehen (Stunden)",
        _WATCH_CHECK,
        "24",
        "So lange nach einer Änderung meldet das Monitoring die Gruppe; 1 bis 720.",
        kind="int",
        app=ADWATCH_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "ADWATCH_KEEP_DAYS",
        "Änderungen aufbewahren (Tage)",
        _WATCH_CHECK,
        "400",
        "Ältere Änderungen löscht die Prüfung; 7 bis 3650.",
        kind="int",
        app=ADWATCH_APP,
        gui_only=True,
    ),
    SettingDefinition(
        "DNS_SEARCH_SUFFIXES",
        "DNS-Suffixe für kurze Servernamen",
        _DNS,
        "",
        "Einer pro Zeile, z. B. firma.example. Kurze Servernamen werden der Reihe nach damit "
        "ergänzt: bei „Adresse nachschlagen“ im Firewall-Management, beim Namen eines Servers "
        "und bei Server / System am Zertifikat. Ohne Eintrag gilt, was der Server des Portals "
        "von sich aus auflöst.",
        kind="list",
    ),
    SettingDefinition(
        "FIREWALL_TICKETS_PROJECT",
        "Projekt",
        _FIREWALL_TICKETS,
        "",
        "Ohne Projekt gibt es keine Tickets.",
        app=FIREWALL_APP,
    ),
    SettingDefinition(
        "FIREWALL_TICKETS_ASSIGNED_TO", "Zugewiesen an", _FIREWALL_TICKETS, "", app=FIREWALL_APP
    ),
    SettingDefinition(
        "FIREWALL_TICKETS_PARENT_ID",
        "Übergeordnetes Element",
        _FIREWALL_TICKETS,
        "",
        kind="int",
        app=FIREWALL_APP,
    ),
    # Seit 3.71.0: eigener Schalter; bis 3.70.x lief die nächtliche Prüfung mit der
    # Inventarisierung von selbst.
    SettingDefinition(
        "FIREWALL_PORTCHECK_NIGHTLY",
        "Regeln nachts automatisch prüfen",
        _FIREWALL_PORTS,
        "false",
        "Prüft nachts jede noch nicht bestätigte Regel von ihrer Quelle aus (Konto der "
        "Inventarisierung, braucht „Server selbst abfragen“). Ohne diesen Schalter prüft das "
        "Portal nur auf „Jetzt prüfen“.",
        kind="bool",
        app=FIREWALL_APP,
        gui_only=True,
    ),
    # Seit 3.69.0: Sollvorlagen im AD-Vergleich beantragen fehlende Gruppen als ein Ticket.
    SettingDefinition(
        "ADCOMPARE_TICKETS_PROJECT",
        "Projekt",
        _ADCOMPARE_TICKETS,
        "",
        "Ohne Projekt lassen sich fehlende Gruppen nicht beantragen; der Abgleich geht trotzdem.",
        app=ADCOMPARE_APP,
    ),
    SettingDefinition(
        "ADCOMPARE_TICKETS_ASSIGNED_TO",
        "Zugewiesen an",
        _ADCOMPARE_TICKETS,
        "",
        app=ADCOMPARE_APP,
    ),
    SettingDefinition(
        "ADCOMPARE_TICKETS_PARENT_ID",
        "Übergeordnetes Element",
        _ADCOMPARE_TICKETS,
        "",
        kind="int",
        app=ADCOMPARE_APP,
    ),
    SettingDefinition(
        "NOTIFY_ENABLED", "Eingeschaltet", _NOTIFY, "true", kind="bool", app=CERTIFICATES_APP
    ),
    SettingDefinition(
        "NOTIFY_THRESHOLDS_DAYS",
        "Schwellen (Tage vor Ablauf)",
        _NOTIFY,
        "30,14,7,1",
        "Ein Eintrag pro Zeile.",
        kind="list",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "NOTIFY_SKIP_STATUSES",
        "Status ohne Benachrichtigung",
        _NOTIFY,
        "Gelöscht",
        "Ein Eintrag pro Zeile.",
        kind="list",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_ENABLED",
        "Überwachung an",
        _MONITOR,
        "true",
        "Fragt ab, welches Zertifikat eine Adresse ausliefert.",
        kind="bool",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_INTERVAL_HOURS",
        "Abstand je Ziel (Stunden)",
        _MONITOR,
        "6",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_PAUSE_AFTER_DAYS",
        "Pausieren nach so vielen Tagen ohne Erfolg",
        _MONITOR,
        "7",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_RETRY_DAYS",
        "Neuer Versuch für pausierte Ziele (Tage)",
        _MONITOR,
        "30",
        "0 = nie, nur von Hand aktivieren.",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_TIMEOUT_SECONDS",
        "Wartezeit je Verbindung (Sekunden)",
        _MONITOR,
        "5",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_NOTIFY",
        "Zertifikatswechsel melden",
        _MONITOR,
        "off",
        "Meldet, wenn eine Adresse ein anderes Zertifikat ausliefert als erwartet oder eines, "
        "das nicht im Inventar steht, und wenn sie wieder das erwartete liefert. Die Meldung geht "
        "an die Ziele der Anwendung Monitoring. „Nicht erreichbar“ wird nicht gemeldet.",
        kind="choice",
        choices=(("off", "aus"), ("on", "ein")),
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_ALLOWED_NETWORKS",
        "Zusätzlich erlaubte Netze",
        _MONITOR,
        "",
        "CIDR, einer pro Zeile. Ohne Eintrag nur private Netze.",
        kind="list",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "MONITOR_SKIP_STATUSES",
        "Status ohne Überwachung",
        _MONITOR,
        "Gelöscht,Ersetzt",
        "Ein Eintrag pro Zeile.",
        kind="list",
        app=CERTIFICATES_APP,
    ),
    SettingDefinition(
        "AD_TIMEOUT_SECONDS",
        "Wartezeit je Verbindung (Sekunden)",
        _AD,
        "10",
        "Für AD und Dateiserver.",
        kind="int",
        app=AD_APP,
    ),
    SettingDefinition(
        "BACKUP_KEEP",
        "Backups aufbewahren",
        _BACKUP,
        "14",
        "Ältere werden gelöscht.",
        kind="int",
    ),
    SettingDefinition(
        "BACKUP_INTERVAL_HOURS", "Abstand der Backups (Stunden)", _BACKUP, "24", kind="int"
    ),
    # --- Ab 1.19.0 nur noch im Portal (vorher portal.env) ------------------------------------
    SettingDefinition(
        "BASE_URL",
        "Adresse des Portals",
        _GENERAL,
        "",
        "Für Links in Tickets und Benachrichtigungen, z. B. https://apps.example.com",
    ),
    SettingDefinition(
        "MAX_UPLOAD_BYTES",
        "Größte Zertifikatsdatei (Bytes)",
        _UPLOAD,
        "1048576",
        kind="int",
        app=CERTIFICATES_APP,
    ),
    # Bis 3.x standen hier API_TOKEN und API_READ_TOKEN. Seit 4.0.0 hat jeder Client sein Token
    # (apitokens.py, Seite „API“, Reiter „Tokens“); Migration 113 übernimmt die beiden Werte.
    SettingDefinition(
        "AZDO_URL",
        "Adresse der Sammlung",
        _AZDO,
        "",
        "z. B. https://devops.example.com/Sammlung. Ohne Adresse und Token keine Tickets.",
    ),
    SettingDefinition("AZDO_PAT", "Zugriffstoken (PAT)", _AZDO, "", kind="secret"),
    SettingDefinition(
        "AZDO_WORK_ITEM_TYPE",
        "Typ der Arbeitselemente",
        _AZDO,
        "Task",
        "So wie der Typ im Projekt heißt, auf einem deutschen Server z. B. Aufgabe.",
    ),
    SettingDefinition("AZDO_API_VERSION", "API-Version", _AZDO, "7.0"),
    SettingDefinition(
        "AZDO_CA_FILE",
        "CA-Datei (PEM)",
        _AZDO,
        "",
        "Pfad auf dem Server, nur nötig für eine eigene CA.",
    ),
    SettingDefinition(
        "AZDO_FIELD_DESCRIPTION", "Feld für die Beschreibung", _AZDO, "System.Description"
    ),
    SettingDefinition(
        "AZDO_FIELD_DUE_DATE",
        "Feld für die Fälligkeit",
        _AZDO,
        "",
        "Referenzname, z. B. Custom.Faelligkeit. Leer: keine Fälligkeit im Ticket.",
    ),
    SettingDefinition(
        "AZDO_FIELD_TENANT",
        "Feld für den Mandanten",
        _AZDO,
        "",
        "Referenzname. Leer: kein Mandantenfeld.",
    ),
    SettingDefinition("AZDO_TENANT", "Fester Wert des Mandantenfelds", _AZDO, ""),
    SettingDefinition(
        "AZDO_FIXED_FIELDS",
        "Weitere feste Felder",
        _AZDO,
        "",
        'JSON, z. B. {"Custom.Bereich": "IT"}',
    ),
    SettingDefinition(
        "AD_BIND_USER",
        "Benutzer",
        _AD_ACCESS,
        "",
        "Liest das AD und schreibt Aufträge auf die Freigabe:"
        " benutzer@firma.example oder DOMÄNE\\Benutzer.",
    ),
    SettingDefinition("AD_BIND_PASSWORD", "Passwort", _AD_ACCESS, "", kind="secret"),
    SettingDefinition(
        "AD_BIND_METHOD",
        "Anmeldeverfahren",
        _AD_ACCESS,
        "negotiate",
        kind="choice",
        choices=(("negotiate", "Negotiate mit Channel Binding"), ("simple", "Simple Bind")),
    ),
    SettingDefinition(
        "AD_CA_FILE",
        "CA-Datei der Domänencontroller (PEM)",
        _AD_ACCESS,
        "",
        "Pfad auf dem Server, nur nötig, wenn der Server die CA nicht kennt.",
    ),
    SettingDefinition(
        "AD_TLS_VERIFY",
        "Zertifikat der Domänencontroller prüfen",
        _AD_ACCESS,
        "true",
        kind="bool",
    ),
    SettingDefinition(
        "AD_CSV_PATH_ADD",
        "Ablage der Aufträge: Hinzufügen",
        _AD,
        "",
        "Pfad oder UNC-Pfad der CSV-Datei.",
        app=AD_APP,
    ),
    SettingDefinition(
        "AD_CSV_PATH_REMOVE",
        "Ablage der Aufträge: Entfernen",
        _AD,
        "",
        "Pfad oder UNC-Pfad der CSV-Datei.",
        app=AD_APP,
    ),
    # Seit 3.13.0 im Reiter Portal: Den Mailserver nutzt das Monitoring für alle Ziele mit
    # E-Mail, nicht nur das Zertifikatsinventar. Bis 3.12.0 stand er dort und verschwand aus
    # der Verwaltung, wenn das Zertifikatsinventar abgeschaltet war.
    SettingDefinition(
        "SMTP_HOST",
        "Mailserver",
        _MAIL,
        "",
        "Für alle E-Mails des Portals (Monitoring → Ziele). Ohne Mailserver keine E-Mails.",
    ),
    SettingDefinition(
        "SMTP_PORT",
        "Port",
        _MAIL,
        "",
        "Leer: 587 bei STARTTLS, 465 bei TLS, 25 ohne.",
        kind="int",
    ),
    SettingDefinition(
        "SMTP_SECURITY",
        "Verschlüsselung",
        _MAIL,
        "starttls",
        kind="choice",
        choices=(("starttls", "STARTTLS"), ("tls", "TLS"), ("none", "keine")),
    ),
    SettingDefinition("SMTP_USERNAME", "Benutzer", _MAIL, ""),
    SettingDefinition("SMTP_PASSWORD", "Passwort", _MAIL, "", kind="secret"),
    SettingDefinition("SMTP_FROM", "Absender", _MAIL, ""),
    SettingDefinition(
        "BACKUP_DIR",
        "Ordner der Backups",
        _BACKUP,
        "",
        "Pfad auf dem Server. Leer: Ordner backup neben der Datenbank. Unter Windows keine"
        " Freigabe: Der Dienst meldet sich im Netz anonym an. Auf eine Freigabe kopiert ein"
        " eigener Job, siehe docs/betrieb.md, „Backups auf eine Freigabe kopieren“.",
    ),
    *_automic_definitions(),
    *_license_definitions(),
    *_task_definitions(),
    *_docs_definitions(),
    *_git_definitions(),
    *_monitoring_definitions(),
    *_tile_definitions(),
)
CERT_TEMPLATE_KEY = "CERT_TICKETS_TEMPLATE"
FIREWALL_TEMPLATE_KEY = "FIREWALL_TICKETS_TEMPLATE"
ADCOMPARE_TEMPLATE_KEY = "ADCOMPARE_TICKETS_TEMPLATE"
# Ticket-Vorlagen gibt es nur im Portal: mehrzeilig, eigener Editor
# auf dem Reiter der Anwendung, nie aus portal.env oder der Umgebung.
TEMPLATE_KEYS = frozenset({CERT_TEMPLATE_KEY, FIREWALL_TEMPLATE_KEY, ADCOMPARE_TEMPLATE_KEY})
# Bis 1.15.0 lag die Vorlage in einer Datei (CERT_TICKETS_TEMPLATE_FILE). Die einmalige Übernahme
# ins Portal gab es bis 3.20; seit 3.21.0 zählt eine solche Zeile in portal.env nicht mehr.
GUI_ONLY_KEYS = frozenset(d.key for d in DEFINITIONS if d.gui_only) | TEMPLATE_KEYS
# Auswahl, Reihenfolge und (seit 3.16.0) Gruppe der Anwendungen: eigene Seite der Verwaltung,
# nicht im allgemeinen Formular.
APP_SELECTION_KEYS = frozenset(
    {APPS_DISABLED_KEY, APPS_ORDER_KEY, *(app.group_key for app in KNOWN_APPS)}
)
_KEYS = frozenset(definition.key for definition in DEFINITIONS) | TEMPLATE_KEYS | APP_SELECTION_KEYS
_DEFINITION_KEYS = frozenset(definition.key for definition in DEFINITIONS)
SECRET_KEYS = frozenset(d.key for d in DEFINITIONS if d.kind == "secret")
SECRET_TARGETS: dict[str, tuple[str, ...]] = {
    "AZDO_PAT": ("AZDO_URL",),
    "SMTP_PASSWORD": ("SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY"),
    "AUTOMIC_TOKEN": ("AUTOMIC_URL",),
    "DOCS_SHARE_PASSWORD": ("DOCS_ROOT", "DOCS_EXPORT_DIR", "DOCS_SHARE_USER"),
}
"""Secret → Einstellungen, die bestimmen, wohin und wie es gesendet wird (seit 2.10.0).

Ändert sich eine davon, muss das Secret im selben Schritt neu eingegeben werden: Sonst könnte,
wer ein Admin-Konto übernimmt, ein gespeichertes Token an eine eigene Adresse senden lassen,
ohne es zu kennen.
"""
SETTING_TITLES = Titles({d.key: written(d, "title") for d in DEFINITIONS})
MONITORING_DEPLOYMENT_KEYS = (
    "MONITORING_CONFIG_DIR",
    "MONITORING_PROMETHEUS_URL",
    "MONITORING_ALERTMANAGER_URL",
    "MONITORING_SCRAPE_URL",
    "MONITORING_BLACKBOX_URL",
    "MONITORING_GRAFANA_URL",
    "MONITORING_GRAFANA_PUBLIC_URL",
)
"""Lage des Monitoring-Bündels. Kommen aus der Umgebung, nicht aus dem Portal: Sie beschreiben
die Installation."""
# Was in portal.env bzw. der Umgebung bleibt: nur, was der
# Prozess vor der Datenbank braucht oder der Installer setzt.
START_KEYS = frozenset(
    {
        "DATABASE_PATH",
        "LOG_FILE",
        "LOG_LEVEL",
        "HOST",
        "PORT",
        "FORWARDED_ALLOW_IPS",
        "COOKIE_SECURE",
        "BOOTSTRAP_ADMIN_USERNAME",
        "BOOTSTRAP_ADMIN_PASSWORD",
        "PORTAL_ENV_FILE",
        "SECRET_KEY_FILE",
        # Seit 3.0.0: Lage des Monitoring-Bündels, von der Installation gesetzt.
        *MONITORING_DEPLOYMENT_KEYS,
    }
)
RETIRED_KEYS = frozenset({"API_TOKEN", "API_READ_TOKEN", "AD_IMPORT_ENABLED"})
"""Frühere Einstellungen: ``API_…`` bis 3.x, seit 4.0.0 Tokens je Client (apitokens.py);
``AD_IMPORT_ENABLED`` bis 4.14.x. Stehen sie noch in portal.env, gelten sie nicht und werden wie
jede andere überholte Zeile gemeldet; in der Datenbank übergeht sie ``SettingsStore.values``."""
ENV_IMPORTED_KEY = "PORTAL_ENV_IMPORTED"
APPS_IMPORTED_KEY = "APPS_IMPORTED"
LEGACY_APPS_KEY = "ENABLED_APPS"
"""Bis 1.39 in portal.env; seit 1.40.0 einmalig übernommen, danach ignoriert."""
IMPORTED_FROM_ENV = "Übernahme aus portal.env"


@dataclass(frozen=True)
class SettingState:
    definition: SettingDefinition
    value: str
    """Bei Secrets immer leer: Der Wert verlässt die Datenbank nie Richtung Seite."""
    source: str
    is_set: bool = False

    @property
    def locked(self) -> bool:
        return False


class SettingsStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def meta(self, key: str) -> str | None:
        """Interne Merker (keine Einstellung), z. B. ob portal.env schon übernommen wurde."""
        with self._db.connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def has_encrypted(self) -> bool:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM app_settings WHERE value LIKE ? LIMIT 1", (PREFIX + "%",)
            ).fetchone()
        return row is not None

    def set_meta(self, key: str, value: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?)",
                (key, value, to_db_timestamp(utc_now()), "System"),
            )

    def values(self) -> dict[str, str]:
        """Die gespeicherten Werte; was diese Version nicht mehr kennt, zählt nicht."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        return {row["key"]: row["value"] for row in rows if row["key"] in _KEYS}

    def replace(self, values: Mapping[str, str], changed_by: str) -> None:
        """Ersetzt die genannten Werte. Ein leerer Wert entfernt den Eintrag."""
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            for key, value in values.items():
                if value:
                    conn.execute(
                        "INSERT OR REPLACE INTO app_settings (key, value, updated_at, updated_by)"
                        " VALUES (?, ?, ?, ?)",
                        (key, value, now, changed_by),
                    )
                else:
                    conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))


def visible_definitions(enabled_apps: Iterable[str]) -> tuple[SettingDefinition, ...]:
    """Was auf den Seiten der Einstellungen steht: eingeschaltete Anwendungen, ohne ``hidden``."""
    enabled = set(enabled_apps)
    return tuple(d for d in DEFINITIONS if not d.hidden and (d.app is None or d.app in enabled))


PAGE_GENERAL = ""
PAGE_SECURITY = "sicherheit"
PAGE_CONNECTIONS = "anbindungen"
PAGE_OPERATIONS = "betrieb"
PORTAL_PAGES: dict[str, tuple[str, tuple[str, ...]]] = {
    PAGE_GENERAL: ("Allgemein", (_GENERAL, _LOGIN_PAGE)),
    PAGE_SECURITY: ("Anmeldung und Sicherheit", (_SESSIONS, _LOGIN)),
    PAGE_CONNECTIONS: (
        "Anbindungen",
        (
            _AZDO,
            _AD_ACCESS,
            _MAIL,
            _DNS,
            _VULN_CONN,
            _AUTOMIC_CONN,
            _INV_WINDOWS,
            _INV_LINUX,
            _SOFTWARE_ACCOUNT,
            _DOCS_ACCOUNT,
        ),
    ),
    PAGE_OPERATIONS: ("Betrieb", (_BACKUP, _RETENTION)),
}
"""Seiten der portalweiten Einstellungen (seit 3.19.0): Kennung → (Titel, Gruppen in Reihenfolge).

Bis 3.18 standen alle auf einer Seite „Portal“. Geteilt ist nach dem, was andere Systeme auch
trennen: Allgemeines, Anmeldung und Sicherheit, Anbindungen an andere Systeme, Betrieb. Die
Kennung steht wie die einer Anwendung in ``?app=``.

Seit 3.36.0 stehen unter „Anbindungen“ alle Zugänge zu fremden Systemen, auch die einer einzelnen
Anwendung (Security Center, Konten der Inventarisierung, Lesekonto der Freigaben). Bis 3.35
standen dort nur die von mehreren Anwendungen genutzten; wer Zugangsdaten suchte, musste an vier
Stellen nachsehen. Diese Gruppen behalten ihre Anwendung (``app``): Sie erscheinen nur, wenn die
Anwendung eingeschaltet ist.
"""
_PAGE_OF_GROUP = {group: page for page, (_, groups) in PORTAL_PAGES.items() for group in groups}
GROUP_AZDO, GROUP_AD_ACCESS, GROUP_MAIL, GROUP_DNS = _AZDO, _AD_ACCESS, _MAIL, _DNS
GROUP_AD_LOGIN, GROUP_CERT_TICKETS, GROUP_FIREWALL_TICKETS = (
    _LOGIN,
    _CERT_TICKETS,
    _FIREWALL_TICKETS,
)
GROUP_ADCOMPARE_TICKETS = _ADCOMPARE_TICKETS
GROUP_TICKETS, GROUP_TICKETS_TASK, GROUP_NOTIFY, GROUP_AD = _TICKETS, _TICKETS_TASK, _NOTIFY, _AD
GROUP_FORECAST, GROUP_MON_THRESHOLDS = _FORECAST, _MON_THRESHOLDS
GROUP_VULN_CONN, GROUP_VULN_FETCH = _VULN_CONN, _VULN
GROUP_AUTOMIC_CONN, GROUP_AUTOMIC_FETCH = _AUTOMIC_CONN, _AUTOMIC_FETCH
GROUP_LIC_AD, GROUP_LIC_AZDO = _LIC_AD, _LIC_AZDO
GROUP_TASKS_DAILY, GROUP_TASKS_EXPIRY = _TASKS_DAILY, _TASKS_EXPIRY
GROUP_INV_WINDOWS, GROUP_INV_LINUX, GROUP_INVENTORY = _INV_WINDOWS, _INV_LINUX, _INVENTORY
GROUP_SOFTWARE_ACCOUNT, GROUP_SOFTWARE = _SOFTWARE_ACCOUNT, _SOFTWARE


def tab_of(definition: SettingDefinition) -> str:
    """Seite, auf der die Einstellung steht: eine Seite des Portals oder die Anwendung.

    Die Gruppe entscheidet zuerst: Zugänge einer Anwendung stehen seit 3.36.0 unter
    „Anbindungen“, obwohl sie zu einer Anwendung gehören.
    """
    return _PAGE_OF_GROUP.get(definition.group, definition.app or "")


def page_title(tab: str) -> str:
    return PORTAL_PAGES[tab][0] if tab in PORTAL_PAGES else ""


def group_order(tab: str) -> tuple[str, ...]:
    return PORTAL_PAGES[tab][1] if tab in PORTAL_PAGES else ()


def setting_states(
    settings_env: Mapping[str, str], stored: Mapping[str, str], enabled_apps: Iterable[str]
) -> tuple[SettingState, ...]:
    """``settings_env`` zählt seit 1.19.0 nicht mehr; der Parameter bleibt für die Aufrufer."""
    states = []
    for definition in visible_definitions(enabled_apps):
        key = definition.key
        if key in stored:
            shown = "" if definition.kind == "secret" else stored[key]
            states.append(SettingState(definition, shown, SOURCE_PORTAL, is_set=True))
        else:
            states.append(SettingState(definition, "", SOURCE_DEFAULT))
    return tuple(states)


def ignored_env_keys(env: Mapping[str, str]) -> list[str]:
    """Einstellungen in portal.env/Umgebung, die seit 1.19.0 nicht mehr gelten."""
    return sorted(
        k
        for k in env
        if (k in _DEFINITION_KEYS and k not in START_KEYS)
        or k == LEGACY_APPS_KEY
        or k in RETIRED_KEYS
    )


def check_secret(raw: str) -> str:
    """Ein Secret bleibt, wie es ist (nur Leerzeichen am Rand entfallen, wie bei der Übernahme)."""
    value = raw.strip()
    if "\n" in value or "\r" in value:
        raise ConfigError("Ein Passwort oder Token darf keinen Zeilenumbruch enthalten")
    if len(value) > MAX_VALUE_LENGTH:
        raise ConfigError(f"Ein Wert darf höchstens {MAX_VALUE_LENGTH} Zeichen lang sein")
    return value


def normalize_value(raw: str, kind: str = "text") -> str:
    """Eine Zeile ohne überflüssige Leerzeichen; Zeilenumbrüche haben hier nichts verloren.

    Eine Liste trennt an Zeilenumbruch und Komma und speichert mit Komma, wie bis 1.19.
    Leere und doppelte Einträge (ohne Groß-/Kleinschreibung) fallen weg.
    """
    if kind == "list":
        return _normalize_list(raw)
    value = " ".join(raw.split())
    if len(value) > MAX_VALUE_LENGTH:
        raise ConfigError(f"Ein Wert darf höchstens {MAX_VALUE_LENGTH} Zeichen lang sein")
    return value


def _normalize_list(raw: str) -> str:
    items: list[str] = []
    seen: set[str] = set()
    for part in raw.replace("\r", "\n").replace("\n", ",").split(","):
        item = " ".join(part.split())
        if item and item.casefold() not in seen:
            seen.add(item.casefold())
            items.append(item)
    value = ",".join(items)
    if len(value) > MAX_LIST_LENGTH:
        raise ConfigError(f"Eine Liste darf höchstens {MAX_LIST_LENGTH} Zeichen lang sein")
    return value


def list_lines(value: str) -> str:
    """Gespeicherte Liste (mit Komma) für das Eingabefeld: ein Eintrag pro Zeile."""
    return "\n".join(part.strip() for part in value.split(",") if part.strip())


def merged_settings(env: Mapping[str, str], stored: Mapping[str, str]) -> Settings:
    """Dieselbe Prüfung wie beim Start. Aus der Umgebung zählen nur die Start-Werte, alles
    andere kommt aus dem Portal. ``stored`` enthält Secrets bereits entschlüsselt."""
    from_env = {k: v for k, v in env.items() if k in START_KEYS}
    return load_settings({**stored, **from_env})


def decrypt_values(stored: Mapping[str, str], box: SecretBox) -> tuple[dict[str, str], str | None]:
    """Gespeicherte Werte mit entschlüsselten Secrets; ein nicht lesbares Secret fehlt dann."""
    values = dict(stored)
    broken = []
    for key in SECRET_KEYS & values.keys():
        try:
            values[key] = box.decrypt(values[key])
        except SecretError as exc:
            del values[key]
            broken.append(f"{key} ({exc})")
    if broken:
        message = "Secrets nicht lesbar, bitte neu eingeben: " + ", ".join(sorted(broken))
        logger.error("%s", message)
        return values, message
    return values, None


def import_env_settings(env: Mapping[str, str], store: SettingsStore, box: SecretBox) -> list[str]:
    """Übernimmt Einstellungen aus portal.env einmalig in die Datenbank (Update auf 1.19.0).

    Der Wert aus portal.env gewinnt, denn bis 1.18 war er der wirksame (das Feld im Portal war
    gesperrt). Secrets verschlüsselt. Erst wenn alles übernommen ist, steht der Merker in der
    Datenbank; scheitert ein Secret (Schlüsseldatei fehlt), versucht der nächste Start es erneut.
    """
    if store.meta(ENV_IMPORTED_KEY):
        return []
    stored, _ = decrypt_values(store.values(), box)
    imported: dict[str, str] = {}
    failed: list[str] = []
    for key in sorted(k for k in env if k in _DEFINITION_KEYS and k not in START_KEYS):
        value = (env.get(key) or "").strip()
        if key == "MONITOR_NOTIFY" and value.lower() in MONITOR_NOTIFY_OLD:
            value = "on"  # bis 3.21: email, webhook, all
        if not value or stored.get(key) == value:
            continue
        try:
            imported[key] = box.encrypt(value) if key in SECRET_KEYS else value
        except SecretError as exc:
            failed.append(key)
            logger.error("%s nicht übernommen: %s", key, exc)
    if imported:
        store.replace(imported, IMPORTED_FROM_ENV)
        logger.info("Aus portal.env ins Portal übernommen: %s", ", ".join(imported))
    if not failed:
        store.set_meta(ENV_IMPORTED_KEY, __version__)
    return sorted(imported)


def import_enabled_apps(env: Mapping[str, str], store: SettingsStore) -> list[str]:
    """Übernimmt ENABLED_APPS aus portal.env einmalig (Update auf 1.40.0) als ausgeschaltete
    Anwendungen. Danach zählt nur noch die Auswahl im Portal. Gibt die ausgeschalteten zurück.
    """
    if store.meta(APPS_IMPORTED_KEY):
        return []
    raw = env.get(LEGACY_APPS_KEY)
    disabled: list[str] = []
    if raw is not None and raw.strip():
        try:
            chosen = set(parse_enabled_apps(raw))
        except ConfigError as exc:
            # Nicht übernehmen, aber den Start nicht verhindern: Die Auswahl geht im Portal.
            logger.error("ENABLED_APPS nicht übernommen, alle Anwendungen bleiben an: %s", exc)
        else:
            disabled = [app.id for app in KNOWN_APPS if app.id not in chosen]
            if disabled:
                store.replace({APPS_DISABLED_KEY: ",".join(disabled)}, IMPORTED_FROM_ENV)
                logger.info(
                    "ENABLED_APPS ins Portal übernommen; ausgeschaltet: %s", ", ".join(disabled)
                )
    store.set_meta(APPS_IMPORTED_KEY, __version__)
    return disabled


def key_env(database_path: Path) -> dict[str, str]:
    """Woraus sich die Schlüsseldatei ergibt, wenn nur die Einstellungen vorliegen: neben der
    Datenbank, oder wo ``SECRET_KEY_FILE`` der Umgebung des Prozesses sie nennt."""
    env = {"DATABASE_PATH": str(database_path)}
    if os.environ.get("SECRET_KEY_FILE"):
        env["SECRET_KEY_FILE"] = os.environ["SECRET_KEY_FILE"]
    return env


def secret_box(env: Mapping[str, str], store: SettingsStore) -> SecretBox:
    """Die Schlüsseldatei; anlegen nur, solange es keinen verschlüsselten Wert gibt."""
    return SecretBox.from_env(dict(env), allow_create=not store.has_encrypted())


def _backup_before_migration(database: Database, source: dict[str, str]) -> None:
    """Seit 3.70.2: vor der ersten ausstehenden Migration sichern (backup.py). Hier, weil jeder
    Start und jeder Befehl mit Migration zuerst die Einstellungen auflöst."""
    from .audit import record_before_update
    from .backup import backup_before_migration
    from .db import latest_schema_version

    result = backup_before_migration(database.path, latest_schema_version(), env=source)
    if result is not None:
        record_before_update(database, "Backup vor Migration", result.path.name)


def resolve_settings(env: Mapping[str, str] | None = None) -> tuple[Settings, str | None]:
    """Die wirksamen Einstellungen und, falls gespeicherte Werte nicht mehr gelten, den Grund.

    Ein ungültiger gespeicherter Wert darf den Start nie verhindern, sonst käme niemand mehr an
    die Seite, auf der er sich korrigieren lässt.
    """
    source = dict(os.environ) if env is None else dict(env)
    path = Path(env_str(source, "DATABASE_PATH", "data/portal.sqlite3") or "")
    database = Database(path)
    _backup_before_migration(database, source)
    database.migrate()
    store = SettingsStore(database)
    box = secret_box(source, store)
    import_env_settings(source, store, box)
    import_enabled_apps(source, store)
    stored, secret_problem = decrypt_values(store.values(), box)
    start = {k: v for k, v in source.items() if k in START_KEYS}
    try:
        return merged_settings(source, stored), secret_problem
    except ConfigError as exc:
        if not stored:
            raise
        first_error = str(exc)
    # Seit 3.45.0: nur die Werte übergehen, die nicht gelten. Bis dahin fiel das Portal auf
    # portal.env allein zurück und verlor auch die Einstellungen zur Anmeldung.
    usable, skipped = _usable_values(source, stored)
    names = ", ".join(sorted(skipped))
    logger.error("Gespeicherte Einstellungen gelten nicht und werden übergangen: %s", names)
    reason = f"Übergangen: {names}. Erster Fehler: {first_error}"
    try:
        return merged_settings(source, usable), reason
    except ConfigError:
        return load_settings(start), first_error


def _usable_values(
    source: Mapping[str, str], stored: Mapping[str, str]
) -> tuple[dict[str, str], set[str]]:
    """Die größte Menge gespeicherter Werte, mit der die Einstellungen gelten, und den Rest.

    Wert für Wert dazunehmen; was die Prüfung scheitern lässt, bleibt draußen. Ein zweiter Durchgang
    nimmt Werte auf, die erst mit einem später geprüften Wert zusammen gelten.
    """
    usable: dict[str, str] = {}
    pending = sorted(stored)
    while True:
        rest: list[str] = []
        for key in pending:
            candidate = {**usable, key: stored[key]}
            try:
                merged_settings(source, candidate)
            except ConfigError:
                rest.append(key)
            else:
                usable = candidate
        if len(rest) == len(pending):
            return usable, set(rest)
        pending = rest

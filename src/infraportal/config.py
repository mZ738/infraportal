"""Konfiguration ausschließlich über Umgebungsvariablen (12-Factor)."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import team_term
from .adcompare.targets import TargetTicketSettings, load_target_tickets
from .adlogin_settings import AdLoginSettings, load_ad_login
from .adperm.config import load_ad_settings
from .adwatch.config import WatchSettings, load_watch_settings
from .automic.config import AutomicSettings, load_automic_settings
from .backup import BackupSettings
from .certificates.config import CertificatesSettings, load_certificates_settings
from .dnslookup import parse_suffixes
from .env import ConfigError, env_bool, env_int, env_str, parse_base_url, parse_clock
from .expirytasks import ExpiryTaskSettings, load_expiry_settings
from .firewall.config import FirewallTicketSettings, load_firewall_tickets
from .integrations.azuredevops.config import AzureDevOpsConfig, load_azure_devops
from .integrations.ldap.settings import AdSettings
from .licenses.config import LicenseSettings, load_license_settings
from .monitoring.config import MonitoringSettings, load_monitoring_settings
from .sap.config import SapSettings, load_sap_settings
from .software.config import SoftwareSettings, load_software_settings
from .systems.config import (
    CheckSettings,
    InventorySettings,
    load_check_settings,
    load_inventory_settings,
)
from .team_term import filled, written
from .ticketboard.config import BoardSettings, load_board_settings
from .tickets.config import TicketAppSettings, load_ticket_settings
from .vulnerabilities.config import VulnerabilitySettings, load_vulnerability_settings

CERTIFICATES_APP = "certmanager"
FIREWALL_APP = "firewall"
AD_APP = "adperm"
SYSTEMS_APP = "systems"
SOFTWARE_APP = "software"
MONITORING_APP = "monitoring"
VULNERABILITIES_APP = "vulnerabilities"
SAP_APP = "sap"
TICKETS_APP = "tickets"
ADCOMPARE_APP = "adcompare"
TICKETBOARD_APP = "ticketboard"
ADWATCH_APP = "adwatch"
REPORTS_APP = "reports"
AUTOMIC_APP = "automic"
LICENSES_APP = "licenses"
TASKS_APP = "tasks"
DOCS_APP = "docs"
GIT_APP = "git"
SAPPACKAGES_APP = "sappackages"
_MAX_TITLE = 64


@filled("description")
@dataclass(frozen=True)
class AppConfig:
    """Eine Anwendung des Portals, erreichbar unter /<id>/."""

    id: str
    title: str
    description: str = ""
    group: str = ""
    """Gruppe auf Startseite, in der Leiste und in der Verwaltung (seit 3.16.0)."""

    @property
    def path(self) -> str:
        return f"/{self.id}"

    @property
    def group_key(self) -> str:
        """Einstellung für die Gruppe (seit 3.16.0), z. B. TILE_GROUP_SYSTEMS."""
        return f"TILE_GROUP_{self.id.upper()}"

    @property
    def title_key(self) -> str:
        """Einstellung für den Titel der Kachel (seit 1.35.0), z. B. TILE_TITLE_SYSTEMS."""
        return f"TILE_TITLE_{self.id.upper()}"

    @property
    def description_key(self) -> str:
        return f"TILE_DESCRIPTION_{self.id.upper()}"


MAX_TILE_TITLE = 60
MAX_TILE_DESCRIPTION = 120
MAX_TILE_GROUP = 40
GROUP_INVENTORY = "Inventar"
GROUP_SECURITY = "Sicherheit und Betrieb"
GROUP_ORDERS = "Aufträge"
GROUP_REPORTS = "Auswertung"
GROUP_DOCS = "Dokumentation"


@dataclass(frozen=True)
class AppGroup:
    """Anwendungen unter einem gemeinsamen Namen."""

    name: str
    apps: tuple[AppConfig, ...]


def group_apps(apps: Iterable[AppConfig]) -> tuple[AppGroup, ...]:
    """Anwendungen nach Gruppe; die Gruppen in der Reihenfolge ihrer ersten Anwendung.

    Die Gruppen entstehen allein aus den Namen an den Anwendungen: Zwei Anwendungen mit
    demselben Namen (Groß- und Kleinschreibung egal) stehen zusammen.
    """
    found: dict[str, tuple[str, list[AppConfig]]] = {}
    for app in apps:
        found.setdefault(app.group.casefold(), (app.group, []))[1].append(app)
    return tuple(AppGroup(name, tuple(members)) for name, members in found.values())


KNOWN_APPS: tuple[AppConfig, ...] = (
    AppConfig(
        CERTIFICATES_APP, "Zertifikatsinventar", "Zertifikate und Ablaufdaten", GROUP_INVENTORY
    ),
    AppConfig(
        FIREWALL_APP, "Firewall-Management", "Firewall-Regeln und Verbindungen", GROUP_SECURITY
    ),
    AppConfig(
        AD_APP, "AD-Berechtigungen", "Mitgliedschaften in AD-Gruppen beantragen", GROUP_ORDERS
    ),
    AppConfig(
        SYSTEMS_APP,
        "Server / Systeme",
        "Betriebssystem und installierte Software",
        GROUP_INVENTORY,
    ),
    AppConfig(SOFTWARE_APP, "Software", "Installer und verfügbare Updates", GROUP_INVENTORY),
    AppConfig(MONITORING_APP, "Monitoring", "Alarme, Benachrichtigung und Wartung", GROUP_SECURITY),
    AppConfig(
        VULNERABILITIES_APP, "Schwachstellen", "Funde aus Tenable Security Center", GROUP_SECURITY
    ),
    AppConfig(SAP_APP, "SAP", "HANA-Datenbanken je SAP-System", GROUP_SECURITY),
    AppConfig(TICKETS_APP, "Tickets", "Aufgaben in Azure DevOps anlegen", GROUP_ORDERS),
    AppConfig(
        ADCOMPARE_APP,
        "AD-Vergleich",
        "AD-Gruppen von Benutzern prüfen und vergleichen",
        GROUP_ORDERS,
    ),
    AppConfig(
        TICKETBOARD_APP,
        "Ticket-Übersicht",
        "Liegengebliebene Tickets in Azure DevOps",
        GROUP_ORDERS,
    ),
    AppConfig(
        ADWATCH_APP,
        "AD-Gruppen-Wächter",
        "Änderungen an beobachteten AD-Gruppen",
        GROUP_SECURITY,
    ),
    # Seit 3.30.0 eine eigene Anwendung (vorher „Mehr → Berichte“), in einer eigenen Gruppe:
    # Die Leiste zeigt eine Gruppe mit nur einer Anwendung als einzelnen Eintrag.
    AppConfig(
        REPORTS_APP,
        "Berichte",
        "Kennzahlen je Monat oder Woche, als PDF",
        GROUP_REPORTS,
    ),
    # Seit 3.40.0: am Ende, damit sich die Reihenfolge der übrigen
    # nach dem Update nicht verschiebt.
    AppConfig(AUTOMIC_APP, "Automic", "Läufe, Fehler und Ausbleiben von Jobs", GROUP_SECURITY),
    # Seit 3.41.0: ebenfalls am Ende.
    AppConfig(
        LICENSES_APP,
        "Lizenzen und Zugänge",
        "Anzahl und Ablauf von Lizenzen, Ablauf von Token und Dienstkonten",
        GROUP_INVENTORY,
    ),
    # Seit 3.47.0: ebenfalls am Ende.
    AppConfig(
        TASKS_APP,
        "Aufgaben",
        "Aufgaben je {TERM.one} planen, zuweisen und abarbeiten",
        GROUP_ORDERS,
    ),
    # Seit 3.52.0: ebenfalls am Ende, mit eigener Gruppe.
    AppConfig(
        DOCS_APP,
        "Dokumentation",
        "Dokumente je {TERM.one} in Ordnern lesen, schreiben und nachverfolgen",
        GROUP_DOCS,
    ),
    # Seit 3.53.0: ebenfalls am Ende, in der Gruppe der Dokumentation.
    AppConfig(
        GIT_APP,
        "Git",
        "Skripte und Dateien je {TERM.one} mit Verlauf, im Browser und per git",
        GROUP_DOCS,
    ),
    # Seit 4.1.0 (docs/sap-packages.md): ebenfalls am Ende.
    AppConfig(
        SAPPACKAGES_APP,
        "SAP Package Bereitstellung",
        "Checklisten für SAP Support Packages",
        GROUP_ORDERS,
    ),
)


TICKET_LANES = {"offen": "Offen", "in_arbeit": "In Arbeit", "wartet": "Wartet"}
"""Spalten der Aufgaben, in die ein offenes Ticket aus Azure DevOps einsortiert werden kann
(Status der Aufgaben ohne „Erledigt“, ``tasks/models.py``): Kennung und Überschrift."""
TICKET_LANE_DEFAULT = "in_arbeit"
"""Spalte für jeden Status, den ``TASKS_TICKET_STATES`` nicht nennt."""
DEFAULT_TICKET_STATES = (("Neu", "offen"), ("New", "offen"), ("To Do", "offen"))
MAX_TICKET_STATES = 50
MAX_TICKET_DIGITS = 9
"""Nummern in Azure DevOps sind 32-Bit-Ganzzahlen; neun Stellen passen immer hinein."""


def _ticket_digits(source: Mapping[str, str]) -> tuple[int, int]:
    low = env_int(source, "TASKS_TICKET_MIN_DIGITS", 1, 1, MAX_TICKET_DIGITS)
    high = env_int(source, "TASKS_TICKET_MAX_DIGITS", MAX_TICKET_DIGITS, 1, MAX_TICKET_DIGITS)
    if low > high:
        raise ConfigError(
            f"Ticketnummer: Die Mindestzahl der Stellen ({low}, TASKS_TICKET_MIN_DIGITS) darf"
            f" nicht größer sein als die Höchstzahl ({high}, TASKS_TICKET_MAX_DIGITS)"
        )
    return low, high


def parse_ticket_states(raw: str | None) -> tuple[tuple[str, str], ...]:
    """``Status=Spalte`` je Zeile (``TASKS_TICKET_STATES``); leer = die Vorgabe. Die Spalte
    heißt wie die Überschrift auf dem Board („Offen“, „In Arbeit“, „Wartet“) oder wie ihre
    Kennung; Groß- und Kleinschreibung zählen nicht."""
    if raw is None or not raw.strip():
        return DEFAULT_TICKET_STATES
    lanes = {key: key for key in TICKET_LANES}
    lanes.update({title.casefold(): key for key, title in TICKET_LANES.items()})
    message = (
        "TASKS_TICKET_STATES: je Zeile „Status=Spalte“, z. B. Neu=Offen; Spalten sind "
        + ", ".join(TICKET_LANES.values())
    )
    found: list[tuple[str, str]] = []
    for part in raw.replace("\n", ",").split(","):
        if not part.strip():
            continue
        state, separator, lane = part.rpartition("=")
        state, lane = " ".join(state.split()), " ".join(lane.split()).casefold()
        if not separator or not state or len(state) > 128:
            raise ConfigError(message)
        if lane == "erledigt":
            raise ConfigError(
                "TASKS_TICKET_STATES: Ein offenes Ticket kommt nie in die Spalte „Erledigt“"
            )
        if lane not in lanes:
            raise ConfigError(message)
        if state.casefold() in {known.casefold() for known, _ in found}:
            raise ConfigError(f"TASKS_TICKET_STATES: „{state}“ steht mehrfach da")
        found.append((state, lanes[lane]))
    if len(found) > MAX_TICKET_STATES:
        raise ConfigError(f"TASKS_TICKET_STATES: höchstens {MAX_TICKET_STATES} Status")
    return tuple(found)


@dataclass(frozen=True)
class Settings:
    database_path: Path
    cookie_secure: bool
    session_ttl_hours: int
    title: str
    enabled_apps: tuple[str, ...]
    """Eingeschaltete Anwendungen in der Reihenfolge des Portals (seit 1.40.0 einstellbar)."""
    display_timezone: ZoneInfo
    base_url: str | None
    certificates: CertificatesSettings
    azure_devops: AzureDevOpsConfig | None = None
    """Gemeinsame Anbindung an Azure DevOps für alle Anwendungen."""
    firewall_tickets: FirewallTicketSettings = field(default_factory=FirewallTicketSettings)
    firewall_portcheck_nightly: bool = False
    """Unbestätigte Firewall-Regeln nachts von selbst prüfen (seit 3.71.0, Vorgabe aus)."""
    adcompare_tickets: TargetTicketSettings = field(default_factory=TargetTicketSettings)
    """Tickets für fehlende AD-Gruppen aus den Sollvorlagen (seit 3.69.0)."""
    team_term: str = field(default_factory=lambda: team_term.DEFAULT_TERM)
    """Das Wort für ein Team auf allen Seiten (``team_term.TERMS``, seit 5.0.0)."""
    session_idle_minutes: int = 30
    login_show_version: bool = False
    """Version auf der Anmeldeseite zeigen (seit 3.1.0); aus, damit sie niemand ohne Anmeldung
    liest."""
    environment_label: str = ""
    """Kennzeichen der Umgebung, z. B. „Test“ (seit 3.1.0); steht in der Fußzeile."""
    login_contact: str = ""
    """Kontakt bei Problemen mit der Anmeldung (seit 3.1.0), auf der offenen Seite „Hinweise“."""
    login_notice: str = ""
    """Nutzungshinweis (seit 3.1.0), auf der offenen Seite „Hinweise“."""
    user_inactive_days: int = 0
    """Konten ohne Anmeldung seit so vielen Tagen sperrt die nächste Anmeldung; 0 = aus."""
    audit_retention_days: int = 365
    backup: BackupSettings | None = None
    """Regelmäßiges Backup; ohne BACKUP_DIR im Ordner backup neben der Datenbank."""
    bootstrap_admin_username: str | None = field(default=None, repr=False)
    bootstrap_admin_password: str | None = field(default=None, repr=False)
    ad: AdSettings = field(default_factory=AdSettings)
    """Anmeldung am AD und Ablage der Aufträge der AD-Berechtigungen."""
    ad_login: AdLoginSettings = field(default_factory=AdLoginSettings)
    """Anmeldung am Portal mit dem AD-Konto."""
    dns_search_suffixes: tuple[str, ...] = ()
    """Suffixe, mit denen kurze Servernamen per DNS nachgeschlagen werden (seit 1.28.0)."""
    systems_history_days: int = 365
    """So lange bleibt der Verlauf der Anwendung Systeme (seit 1.31.0)."""
    systems_patch_grace_days: int = 14
    """Karenz nach dem Patchday, bevor ein Server als „Patchday fehlt“ gilt (seit 2.1.0).
    Seit 3.72.0 kleiner als ``systems_uptime_warn_days``."""
    systems_uptime_warn_days: int = 45
    """Ab dieser Laufzeit seit dem letzten Neustart hebt der Patch-Stand den Server hervor."""
    systems_forecast_window_days: int = 30
    """Fenster der Speicherplatz-Prognose (seit 2.1.0)."""
    systems_forecast_warn_days: int = 30
    """„Laufwerk voll in weniger als n Tagen“ in Liste und Filter."""
    systems_forecast_jump_percent: int = 10
    """Änderung zwischen zwei Messungen, ab der die Prognose neu beginnt (Prozent der Größe)."""
    systems_checks: CheckSettings = field(default_factory=CheckSettings)
    """Prüfungen je Server: Support-Ende, Defender, Ausnahmen (seit 2.15.0)."""
    inventory: InventorySettings = field(default_factory=InventorySettings)
    """Abfrage der Systeme durch das Portal (seit 1.36.0)."""
    software: SoftwareSettings = field(default_factory=SoftwareSettings)
    """Lesekonto und Ordner der Anwendung Software (seit 1.39.0)."""
    vulnerabilities: VulnerabilitySettings = field(default_factory=VulnerabilitySettings)
    """Abruf aus Tenable Security Center, Fristen und Regeln (seit 3.5.0)."""
    sap: SapSettings = field(default_factory=SapSettings)
    """Anwendung SAP: Abstand der Berichte (seit 3.13.0)."""
    tickets: TicketAppSettings = field(default_factory=TicketAppSettings)
    """Anwendung Tickets: Epics und Typen (seit 3.15.0)."""
    ticketboard: BoardSettings = field(default_factory=BoardSettings)
    """Anwendung Ticket-Übersicht: Projekte, Ausschlüsse, Fristen (seit 3.23.0)."""
    adwatch: WatchSettings = field(default_factory=WatchSettings)
    """Anwendung AD-Gruppen-Wächter: beobachtete Gruppen, Abstand, Alarm (seit 3.25.0)."""
    monitoring: MonitoringSettings = field(default_factory=MonitoringSettings)
    """Prometheus und Alertmanager im Lieferumfang, Schwellen der Alarme (seit 3.0.0)."""
    automic: AutomicSettings = field(default_factory=AutomicSettings)
    """Anwendung Automic: Anbindung, Abruf und Grenzen der Alarme (seit 3.40.0)."""
    licenses: LicenseSettings = field(default_factory=LicenseSettings)
    """Anwendung Lizenzen und Zugänge: Fristen, Quellen (seit 3.41.0)."""
    tasks_daily_time: str = "07:00"
    """Anwendung Aufgaben: Uhrzeit der Tagesübersicht an Werktagen (HH:MM, seit 3.47.0)."""
    tasks_ticket_states: tuple[tuple[str, str], ...] = DEFAULT_TICKET_STATES
    """Anwendung Aufgaben, „Meine Aufgaben“ mit Aufgaben und Tickets auf einem Board: Status
    eines Tickets in Azure DevOps → Spalte der Aufgaben (``TICKET_LANES``). Was hier nicht
    steht, kommt in die Spalte „In Arbeit“."""
    tasks_ticket_digits: tuple[int, int] = (1, MAX_TICKET_DIGITS)
    """Stellen einer Ticketnummer, die von Hand vermerkt wird: mindestens, höchstens."""
    tasks_expiry: ExpiryTaskSettings = field(default_factory=ExpiryTaskSettings)
    """Anwendung Aufgaben: Aufgaben aus ablaufenden Zertifikaten, Lizenzen und Zugängen,
    je Art ein Schalter und ein Vorlauf in Tagen (``tasks/expiry.py``)."""
    docs_root: str = ""
    """Anwendung Dokumentation: Ordner der Dokumente, UNC-Pfad oder absoluter Pfad (seit
    3.52.0). Leer: Die Anwendung zeigt den Hinweis, dass der Ordner fehlt."""
    docs_export_dir: str = ""
    """Anwendung Dokumentation: Ordner für den täglichen Notfall-Export, außerhalb von
    ``docs_root`` (seit 3.52.0). Leer: kein täglicher Export."""
    docs_share_user: str = ""
    """Anwendung Dokumentation: Konto für UNC-Pfade (seit 3.54.0). Gesetzt: Zugriff über SMB
    mit diesem Konto (docs.files). Leer: mit dem Konto des Portal-Prozesses."""
    docs_share_password: str = field(default="", repr=False)
    docs_tesseract: str = ""
    """Anwendung Dokumentation: Pfad des Programms Tesseract für die Texterkennung aus
    Fotos (seit 3.52.0). Leer: im Suchpfad suchen; fehlt es, bleibt die Funktion aus."""
    docs_ocr_languages: str = "deu"
    """Sprachen der Texterkennung, wie Tesseract sie nennt (``deu``, ``deu+eng``)."""
    git_max_push_mb: int = 50
    """Anwendung Git: größter Push und größte hochgeladene Datei in MiB (seit 3.53.0)."""
    app_order: tuple[str, ...] = ()
    """Alle bekannten Anwendungen in der eingestellten Reihenfolge, auch ausgeschaltete."""
    tiles: tuple[AppConfig, ...] = ()
    """Eigener Titel und eigene Beschreibung je Anwendung (seit 1.35.0), sonst die Vorgabe."""

    @property
    def apps(self) -> tuple[AppConfig, ...]:
        own = {tile.id: tile for tile in self.tiles}
        known = {app.id: app for app in KNOWN_APPS}
        return tuple(own.get(app_id, known[app_id]) for app_id in self.enabled_apps)

    @property
    def all_apps(self) -> tuple[AppConfig, ...]:
        """Alle Anwendungen in der eingestellten Reihenfolge, mit eigenem Kacheltitel."""
        own = {tile.id: tile for tile in self.tiles}
        known = {app.id: app for app in KNOWN_APPS}
        order = self.app_order or tuple(known)
        return tuple(own.get(app_id, known[app_id]) for app_id in order)

    def app(self, app_id: str) -> AppConfig:
        """Eine Anwendung mit ihrem eingestellten Titel."""
        return next(app for app in self.all_apps if app.id == app_id)

    def is_enabled(self, app_id: str) -> bool:
        return app_id in self.enabled_apps


def _parse_tiles(source: Mapping[str, str]) -> tuple[AppConfig, ...]:
    """Kacheln mit eigenem Titel, eigener Beschreibung oder Gruppe; leer heißt Vorgabe."""
    tiles: list[AppConfig] = []
    for app in KNOWN_APPS:
        title = " ".join((env_str(source, app.title_key) or "").split())
        description = " ".join((env_str(source, app.description_key) or "").split())
        if len(title) > MAX_TILE_TITLE:
            raise ConfigError(f"{app.title_key}: höchstens {MAX_TILE_TITLE} Zeichen")
        if len(description) > MAX_TILE_DESCRIPTION:
            raise ConfigError(f"{app.description_key}: höchstens {MAX_TILE_DESCRIPTION} Zeichen")
        group = " ".join((env_str(source, app.group_key) or "").split())
        if len(group) > MAX_TILE_GROUP:
            raise ConfigError(f"{app.group_key}: höchstens {MAX_TILE_GROUP} Zeichen")
        if title or description or group:
            tiles.append(
                AppConfig(
                    app.id,
                    title or app.title,
                    description or written(app, "description"),
                    group or app.group,
                )
            )
    return tuple(tiles)


def _parse_team_term(raw_value: str | None) -> str:
    value = (raw_value or team_term.DEFAULT_TERM).strip()
    if value not in team_term.TERMS:
        raise ConfigError(f"TEAM_TERM: zur Wahl stehen {', '.join(team_term.TERMS)}")
    return value


def _parse_title(raw: str | None) -> str:
    title = " ".join((raw or "Infrastruktur-Portal").split())
    if not 1 <= len(title) <= _MAX_TITLE:
        raise ConfigError(f"PORTAL_TITLE muss 1 bis {_MAX_TITLE} Zeichen lang sein")
    return title


def _parse_line(source: dict[str, str], key: str, maximum: int) -> str:
    """Freier Text für die Seite „Hinweise“: eine Zeile, begrenzt lang, leer = nichts."""
    text = " ".join((env_str(source, key) or "").split())
    if len(text) > maximum:
        raise ConfigError(f"{key} darf höchstens {maximum} Zeichen lang sein")
    return text


APPS_DISABLED_KEY = "APPS_DISABLED"
APPS_ORDER_KEY = "APPS_ORDER"


def _ids(raw: str | None) -> list[str]:
    known = {app.id for app in KNOWN_APPS}
    seen: list[str] = []
    for part in (raw or "").split(","):
        app_id = part.strip()
        # Unbekannte Kennungen (eine später entfernte Anwendung) zählen nicht.
        if app_id in known and app_id not in seen:
            seen.append(app_id)
    return seen


def parse_app_order(raw: str | None) -> tuple[str, ...]:
    """Reihenfolge aus APPS_ORDER; fehlende Anwendungen folgen in der mitgelieferten."""
    chosen = _ids(raw)
    return tuple(chosen + [app.id for app in KNOWN_APPS if app.id not in chosen])


def _parse_apps(source: Mapping[str, str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(eingeschaltete, alle) in der eingestellten Reihenfolge.

    Seit 1.40.0 sind immer alle Anwendungen installiert; ausgeschaltet wird im Portal
    (APPS_DISABLED). Eine neue Anwendung ist damit nach dem Update eingeschaltet.
    ENABLED_APPS zählt nur noch, wenn es direkt übergeben wird (Tests, einmalige Übernahme).
    """
    order = parse_app_order(env_str(source, APPS_ORDER_KEY))
    raw = env_str(source, "ENABLED_APPS", None)
    if raw is not None:
        chosen = set(parse_enabled_apps(raw))
    else:
        disabled = set(_ids(env_str(source, APPS_DISABLED_KEY)))
        chosen = {app_id for app_id in order if app_id not in disabled}
        if not chosen:
            raise ConfigError("APPS_DISABLED: mindestens eine Anwendung muss eingeschaltet bleiben")
    return tuple(app_id for app_id in order if app_id in chosen), order


def parse_enabled_apps(raw: str | None) -> tuple[str, ...]:
    """ENABLED_APPS bis 1.39 (portal.env): welche Anwendungen laufen; ohne Angabe alle."""
    known = [app.id for app in KNOWN_APPS]
    if raw is None:
        return tuple(known)
    chosen = [part.strip() for part in raw.split(",") if part.strip()]
    unknown = [app_id for app_id in chosen if app_id not in known]
    if unknown:
        raise ConfigError(
            f"ENABLED_APPS: unbekannt {', '.join(unknown)}; möglich sind {', '.join(known)}"
        )
    if not chosen:
        raise ConfigError(f"ENABLED_APPS braucht mindestens eine von {', '.join(known)}")
    return tuple(app_id for app_id in known if app_id in chosen)


def _load_backup(source: dict[str, str]) -> BackupSettings:
    """Seit 1.19.0 immer an: ohne BACKUP_DIR im Ordner backup neben der Datenbank."""
    database = Path(env_str(source, "DATABASE_PATH", "data/portal.sqlite3") or "")
    directory = env_str(source, "BACKUP_DIR") or str(database.parent / "backup")
    keep = env_int(source, "BACKUP_KEEP", 14, 1, 3650)
    interval = env_int(source, "BACKUP_INTERVAL_HOURS", 24, 1, 720)
    return BackupSettings(directory=Path(directory), keep=keep, interval_hours=interval)


def _docs_root(raw: str, key: str = "DOCS_ROOT") -> str:
    """Ordner der Dokumentation: UNC-Pfad oder absoluter Pfad, ohne Trenner am Ende."""
    path = raw.strip()
    if not path:
        return ""
    unc = path.replace("/", "\\").startswith("\\\\")
    local = (path.startswith("/") and not path.startswith("//")) or (
        len(path) > 2 and path[0].isalpha() and path[1] == ":" and path[2] in "/\\"
    )
    if not unc and not local:
        raise ConfigError(f"{key}: \\\\server\\freigabe\\ordner oder ein absoluter Pfad")
    if unc:
        return path.replace("/", "\\").rstrip("\\")
    stripped = path.rstrip("/\\")
    return path if not stripped or stripped.endswith(":") else stripped


_OCR_LANGUAGES = re.compile(r"[A-Za-z_]{3,20}(\+[A-Za-z_]{3,20}){0,4}")


def _ocr_languages(raw: str) -> str:
    """Sprachen der Texterkennung: ``deu`` oder mehrere mit ``+`` (wie bei Tesseract)."""
    value = raw.strip() or "deu"
    if _OCR_LANGUAGES.fullmatch(value) is None:
        raise ConfigError("DOCS_OCR_LANGUAGES: Sprachen wie deu oder deu+eng")
    return value


def load_settings(env: dict[str, str] | None = None) -> Settings:
    source = dict(os.environ) if env is None else env
    tz_name = env_str(source, "DISPLAY_TIMEZONE", "Europe/Berlin") or "Europe/Berlin"
    try:
        timezone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        # OSError: Unter Windows scheitert ein Name mit Zeichen, die in Pfaden nicht erlaubt
        # sind, schon beim Öffnen der Datei (bis 2.8.0 HTTP 500 beim Speichern).
        raise ConfigError(f"Unbekannte Zeitzone: {tz_name}") from exc
    admin_user = env_str(source, "BOOTSTRAP_ADMIN_USERNAME")
    admin_password = env_str(source, "BOOTSTRAP_ADMIN_PASSWORD")
    if (admin_user is None) != (admin_password is None):
        raise ConfigError(
            "BOOTSTRAP_ADMIN_USERNAME und BOOTSTRAP_ADMIN_PASSWORD müssen gemeinsam gesetzt werden"
        )
    base_url = parse_base_url(env_str(source, "BASE_URL"))
    ad = load_ad_settings(source)
    enabled_apps, app_order = _parse_apps(source)
    patch_grace_days = env_int(source, "SYSTEMS_PATCH_GRACE_DAYS", 14, 0, 90)
    uptime_warn_days = env_int(source, "SYSTEMS_UPTIME_WARN_DAYS", 45, 1, 3650)
    if patch_grace_days >= uptime_warn_days:
        # Seit 3.72.0: Sonst gälte ein Server schon als „läuft lange“, bevor ihm der Patchday
        # überhaupt fehlen kann.
        raise ConfigError("SYSTEMS_PATCH_GRACE_DAYS muss kleiner sein als SYSTEMS_UPTIME_WARN_DAYS")
    return Settings(
        database_path=Path(env_str(source, "DATABASE_PATH", "data/portal.sqlite3") or ""),
        cookie_secure=env_bool(source, "COOKIE_SECURE", True),
        session_ttl_hours=env_int(source, "SESSION_TTL_HOURS", 8, 1, 24 * 30),
        session_idle_minutes=env_int(source, "SESSION_IDLE_MINUTES", 30, 1, 24 * 60),
        login_show_version=env_bool(source, "LOGIN_SHOW_VERSION", False),
        environment_label=_parse_line(source, "PORTAL_ENVIRONMENT", 30),
        login_contact=_parse_line(source, "LOGIN_CONTACT", 300),
        login_notice=_parse_line(source, "LOGIN_NOTICE", 1000),
        user_inactive_days=env_int(source, "USER_INACTIVE_DAYS", 0, 0, 3650),
        audit_retention_days=env_int(source, "AUDIT_RETENTION_DAYS", 365, 1, 3650),
        title=_parse_title(env_str(source, "PORTAL_TITLE")),
        team_term=_parse_team_term(env_str(source, "TEAM_TERM")),
        enabled_apps=enabled_apps,
        app_order=app_order,
        display_timezone=timezone,
        base_url=base_url,
        certificates=load_certificates_settings(
            source,
            display_timezone=timezone,
            base_url=f"{base_url}/{CERTIFICATES_APP}" if base_url else None,
        ),
        azure_devops=load_azure_devops(source),
        firewall_tickets=load_firewall_tickets(source),
        firewall_portcheck_nightly=env_bool(source, "FIREWALL_PORTCHECK_NIGHTLY", False),
        adcompare_tickets=load_target_tickets(source),
        backup=_load_backup(source),
        bootstrap_admin_username=admin_user,
        bootstrap_admin_password=admin_password,
        ad=ad,
        ad_login=load_ad_login(source, ad),
        dns_search_suffixes=parse_suffixes(env_str(source, "DNS_SEARCH_SUFFIXES")),
        systems_history_days=env_int(source, "SYSTEMS_HISTORY_DAYS", 365, 30, 3650),
        systems_patch_grace_days=patch_grace_days,
        systems_uptime_warn_days=uptime_warn_days,
        systems_forecast_window_days=env_int(source, "SYSTEMS_FORECAST_WINDOW_DAYS", 30, 7, 365),
        systems_forecast_warn_days=env_int(source, "SYSTEMS_FORECAST_WARN_DAYS", 30, 1, 365),
        systems_forecast_jump_percent=env_int(source, "SYSTEMS_FORECAST_JUMP_PERCENT", 10, 1, 100),
        tiles=_parse_tiles(source),
        systems_checks=load_check_settings(source),
        inventory=load_inventory_settings(source),
        software=load_software_settings(source),
        vulnerabilities=load_vulnerability_settings(source),
        sap=load_sap_settings(source),
        tickets=load_ticket_settings(source),
        ticketboard=load_board_settings(source),
        adwatch=load_watch_settings(source),
        monitoring=load_monitoring_settings(source),
        automic=load_automic_settings(source),
        licenses=load_license_settings(source),
        tasks_daily_time=parse_clock(env_str(source, "TASKS_DAILY_TIME"), "TASKS_DAILY_TIME"),
        tasks_ticket_states=parse_ticket_states(source.get("TASKS_TICKET_STATES")),
        tasks_ticket_digits=_ticket_digits(source),
        tasks_expiry=load_expiry_settings(source),
        docs_root=_docs_root(env_str(source, "DOCS_ROOT") or ""),
        docs_export_dir=_docs_root(env_str(source, "DOCS_EXPORT_DIR") or "", "DOCS_EXPORT_DIR"),
        docs_share_user=(env_str(source, "DOCS_SHARE_USER") or "").strip(),
        docs_share_password=env_str(source, "DOCS_SHARE_PASSWORD") or "",
        docs_tesseract=(env_str(source, "DOCS_TESSERACT") or "").strip(),
        docs_ocr_languages=_ocr_languages(env_str(source, "DOCS_OCR_LANGUAGES") or ""),
        git_max_push_mb=env_int(source, "GIT_MAX_PUSH_MB", 50, 1, 2048),
    )

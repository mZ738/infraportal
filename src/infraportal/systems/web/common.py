"""Server / Systeme: Konstanten und Hilfsfunktionen der Oberfläche."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from ...config import SYSTEMS_APP
from ..checks import Findings
from ..health import Health
from ..models import INVENTORY_AUTO, INVENTORY_EXTERN, INVENTORY_NONE, ServerTags, SystemRecord

logger = logging.getLogger("infraportal.systems.web")


PREFIX = f"/{SYSTEMS_APP}"


_PACKAGE_DIR = Path(__file__).parent.parent


# Seit 2.5.0 mit dem Serverformular: Notizen bis 20 000 Zeichen wie im Firewall-Management.
_MAX_BODY_BYTES = 512 * 1024
_FORM_PART_BYTES = 256 * 1024


PAGE_SIZE = 200
"""Treffer der Anwendungssuche je Seite."""
SERVER_PAGE_SIZE = 50
"""Server je Seite in der Liste und im Patch-Stand (seit 2.5.0, vorher 200)."""


"""Ab so vielen Tagen ohne Meldung hebt die Liste den Zeitpunkt hervor."""


_FLASH = {
    "bulk_saved": ("success", "Sammeländerung gespeichert."),
    "deleted": ("success", "Der Server, seine Stammdaten und sein Verlauf wurden gelöscht."),
    # Firewall-Regel aus dem Reiter „Firewall“ bearbeitet oder gelöscht (firewall/web/returnto.py).
    "rule_saved": ("success", "Regel wurde gespeichert."),
    "rules_unchanged": ("info", "Es gab nichts zu speichern."),
    "rule_deleted": ("success", "Regel wurde gelöscht."),
    "renamed": ("success", "Der Server wurde umbenannt."),
    "inventory": ("success", "Die Inventarisierung wurde geändert."),
    "external": ("success", "Das Kennzeichen „extern erreichbar“ wurde geändert."),
    # Seit 3.60.0: eigene Schwellen der Auslastung je Server.
    "load_saved": ("success", "Die Schwellen der Auslastung wurden gespeichert."),
    "edit_conflict": (
        "error",
        "Nicht gespeichert: inzwischen geändert. Die Seite zeigt den aktuellen Stand.",
    ),
    "load_invalid": (
        "error",
        "Die Schwellen wurden nicht gespeichert: CPU 50 bis 100, Arbeitsspeicher 1 bis 50,"
        " kritisch bei der CPU nicht unter und beim Arbeitsspeicher nicht über der Warnung.",
    ),
    # Seit 3.66.0: Verantwortliche am Server.
    "owners_saved": (
        "success",
        "Die Verantwortlichen wurden gespeichert. Ihre Alarme gelten ab dem nächsten Abgleich"
        " des Monitorings.",
    ),
    "owners_invalid": (
        "error",
        "Nicht gespeichert: Eine verantwortliche Person ist Pflicht. Person und Vertretung"
        " müssen verschieden sein und den Server sehen dürfen, der Text höchstens 200 Zeichen.",
    ),
    # Seit 3.9.0: Prüfungen der Erreichbarkeit (geschrieben von der Anwendung Monitoring).
    "check_added": ("success", "Die Prüfung wurde angelegt."),
    "check_deleted": ("success", "Die Prüfung wurde gelöscht."),
    "check_invalid": (
        "error",
        "Die Prüfung wurde nicht angelegt: Port von 1 bis 65535, Adresse mit http:// oder"
        " https://, Statuscodes wie 200 oder 2xx, nicht doppelt, höchstens 20 je Server.",
    ),
    "check_blocked": (
        "error",
        "Die Prüfung wurde nicht angelegt: Die Adresse lässt sich nicht auflösen oder liegt"
        " außerhalb der erlaubten Netze.",
    ),
    "parent_saved": ("success", "Die Abhängigkeit wurde gespeichert."),
    "parent_changed": (
        "error",
        "Nicht gespeichert: Die Abhängigkeit wurde inzwischen geändert. Die Seite zeigt den"
        " aktuellen Stand.",
    ),
    "parent_invalid": (
        "error",
        "Die Abhängigkeit wurde nicht gespeichert: Sie ergäbe einen Kreis.",
    ),
    "journal_added": ("success", "Die Änderung wurde eingetragen."),
    "journal_saved": ("success", "Der Eintrag wurde gespeichert."),
    "journal_deleted": ("success", "Der Eintrag wurde gelöscht."),
    "connection_added": ("success", "Die Verbindung wurde eingetragen."),
    "connection_saved": ("success", "Die Verbindung wurde gespeichert."),
    "connection_deleted": ("success", "Die Verbindung wurde gelöscht."),
    "queried": ("success", "Der Server wurde abgefragt."),
    # Seit 3.51.0: Dienst starten und Server neu starten (web/control.py).
    "service_started": ("success", "Der Dienst wurde gestartet und läuft."),
    "autostart_saved": ("success", "Der automatische Start wurde gespeichert."),
    "dependencies_saved": ("success", "Die Abhängigkeiten des Dienstes wurden gespeichert."),
    "watch_off": ("success", "Die Überwachung ist ausgeschaltet."),
    "watch_on": ("success", "Die Überwachung ist eingeschaltet."),
    # Seit 3.63.0: Befunde als geklärt markieren (cleared.py).
    "cleared_on": (
        "success",
        "Als geklärt markiert. Der Befund zählt erst wieder, wenn es erneut geschieht; der Alarm"
        " endet mit der nächsten Auswertung der Überwachung.",
    ),
    "cleared_off": ("success", "Der Befund ist wieder offen."),
    # Seit 3.72.0: Laufzeit ohne Support als geklärt markieren (runtime_checks.py).
    "runtime_cleared": (
        "success",
        "Als geklärt markiert. Die Laufzeit zählt nicht mehr als Befund; war ihr Support beim"
        " Markieren noch nicht zu Ende, meldet sie sich mit dem Ende erneut. Der Alarm endet"
        " mit der nächsten Auswertung der Überwachung.",
    ),
    "restart_requested": (
        "success",
        "Der Neustart ist angefordert. Der Server fährt in etwa einer Minute herunter.",
    ),
    "server_added": ("success", "Server wurde angelegt."),
    "server_saved": ("success", "Änderungen am Server wurden gespeichert."),
    "server_added_tab": (
        "success",
        "Server wurde angelegt. Im Tab des Zertifikats steht er jetzt zur Auswahl; dieser Tab"
        " kann zu.",
    ),
    "query_started": (
        "info",
        "Die Abfrage läuft im Hintergrund. Die Seite lädt neu, bis das Ergebnis da ist.",
    ),
    "query_failed": (
        "error",
        "Die Abfrage ist fehlgeschlagen. Der Grund steht unter „Letzte Abfrage“.",
    ),
    "run_started": ("success", "Die Abfrage aller fälligen Server läuft im Hintergrund."),
    "run_busy": ("info", "Es läuft schon eine Abfrage."),
    "run_off": ("error", "Die Abfrage durch das Portal ist aus (Verwaltung → Server / Systeme)."),
    "hostkey_accepted": (
        "success",
        "Der neue Hostschlüssel ist angenommen. Die nächste Abfrage läuft wieder.",
    ),
    "hostkey_none": ("info", "Es gab keinen neuen Hostschlüssel anzunehmen."),
    "certs_imported": ("success", "Die ausgewählten Zertifikate sind durchgegangen."),
    "certs_none": (
        "info",
        "Kein ausgewähltes Zertifikat ließ sich übernehmen: nicht ausgewählt, schon im Inventar"
        " oder ohne gemeldetes Zertifikat.",
    ),
}


FILTER_FAILED = "failed"


FILTER_DISK_FULL = "disk_full"


FILTER_UNKNOWN_CERT = "unknown_cert"


FILTER_PATCH_MISSING = "patch_missing"
FILTER_REBOOT = "reboot"
FILTER_DISK_FILLING = "disk_filling"
# Seit 2.15.0: Prüfungen (systems/checks.py).
FILTER_SERVICE = "service_stopped"
FILTER_SUPPORT = "support_end"
FILTER_CERT_EXPIRING = "cert_expiring"
FILTER_TASK = "task_failed"
FILTER_RESTART = "restart"
FILTER_DEFENDER = "defender"
# Seit 3.72.0: Laufzeit (PHP, Java, .NET) ohne Support oder kurz davor (runtime_checks.py).
FILTER_RUNTIME = "runtime_support"
# Seit 3.1.0: nach der Art der Inventarisierung (Schlüssel im Filter -> Wert am Server).
INVENTORY_FILTERS = {
    "inv_auto": INVENTORY_AUTO,
    "inv_extern": INVENTORY_EXTERN,
    "inv_none": INVENTORY_NONE,
}
# Seit 3.5.0: Server mit dem Kennzeichen „extern erreichbar“.
FILTER_EXTERNAL = "external"
FILTERS = (
    *INVENTORY_FILTERS,
    FILTER_EXTERNAL,
    FILTER_FAILED,
    FILTER_DISK_FULL,
    FILTER_UNKNOWN_CERT,
    FILTER_PATCH_MISSING,
    FILTER_REBOOT,
    FILTER_DISK_FILLING,
    FILTER_SERVICE,
    FILTER_SUPPORT,
    FILTER_CERT_EXPIRING,
    FILTER_TASK,
    FILTER_RESTART,
    FILTER_DEFENDER,
    FILTER_RUNTIME,
)
FILTER_TITLES = {
    FILTER_SERVICE: "Dienst steht",
    FILTER_SUPPORT: "Support-Ende",
    FILTER_CERT_EXPIRING: "Zertifikat läuft ab",
    FILTER_TASK: "Geplante Aufgabe fehlgeschlagen",
    FILTER_RESTART: "Unerwarteter Neustart",
    FILTER_DEFENDER: "Defender",
    FILTER_RUNTIME: "Laufzeit: Support-Ende",
}
"""Titel der Prüfungen seit 2.15.0, in der Reihenfolge der Knöpfe."""


DISK_FULL_PERCENT = 90


"""Ab dieser Belegung eines Laufwerks hebt die Übersicht das System hervor (seit 1.37.0)."""


@dataclass(frozen=True)
class ListView:
    """Was Liste und Export teilen: die Treffer und die Zahlen der Filter."""

    systems: list[SystemRecord]
    total: int
    states: dict
    failed_ids: set[int]
    full_ids: set[int]
    unknown: dict[int, int]
    health: dict[int, Health]
    """Patch-Stand und Prognose je Server (seit 2.1.0)."""
    missing_ids: set[int]
    reboot_ids: set[int]
    filling_ids: set[int]
    incomplete: int = 0
    """Server mit unvollständigem Namen, aus derselben Ladung gezählt (seit 2.5.1)."""
    findings: dict[int, Findings] = field(default_factory=dict)
    """Ergebnis der Prüfungen je Server (seit 2.15.0)."""
    check_ids: dict[str, set[int]] = field(default_factory=dict)
    """Server je Prüfung (Schlüssel aus FILTER_TITLES), für Knöpfe, API und Export."""
    inventory_ids: dict[str, set[int]] = field(default_factory=dict)
    """Server je Art der Inventarisierung (Schlüssel aus INVENTORY_FILTERS, seit 3.1.0)."""
    external_ids: set[int] = field(default_factory=set)
    """Server mit dem Kennzeichen „extern erreichbar“ (seit 3.5.0)."""
    tags: dict[int, ServerTags] = field(default_factory=dict)
    """Sachgebiet und Mandanten je Server (seit 3.44.0), für die Labels der Alarme."""

    def check_flags(self, system_id: int) -> list[str]:
        """Titel der Prüfungen, die beim Server anschlagen, in fester Reihenfolge."""
        return [
            title
            for key, title in FILTER_TITLES.items()
            if system_id in self.check_ids.get(key, ())
        ]

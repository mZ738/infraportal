"""Datentypen der Anwendung „Server / Systeme“: Systeme, Meldungen und ihre Teile.

Ein eigenes Modul, vorher Teil von ``repository.py``.
Geprüft werden Meldungen in ``report_parse.py``, gespeichert und gelesen über
``repositories/``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..hostnames import is_fqdn
from . import task_results
from .load import LoadReading
from .patchsearch import Patch
from .runtimes import Runtime
from .updates import PendingUpdate

FOLDER_REASONS = {
    "time": "unvollständig: Zeit abgelaufen",
    "access": "unvollständig: Teile nicht lesbar",
}

INVENTORY_AUTO = "auto"
INVENTORY_EXTERN = "extern"
INVENTORY_NONE = "none"
INVENTORY_TITLES = {
    INVENTORY_AUTO: "automatisch",
    INVENTORY_EXTERN: "extern",
    INVENTORY_NONE: "keine",
}
ORIGIN_REPORT = "report"
ORIGIN_FIREWALL = "firewall"
ORIGIN_CERTIFICATE = "certificate"
ORIGIN_SUGGESTION = "suggestion"
ORIGIN_SUGGESTION_API = "suggestion_api"
ORIGIN_TITLES = {
    ORIGIN_REPORT: "Meldung über die API",
    ORIGIN_FIREWALL: "Firewall-Management",
    ORIGIN_CERTIFICATE: "Zertifikatsinventar",
    ORIGIN_SUGGESTION: "Vorschlagsliste",
    ORIGIN_SUGGESTION_API: "Vorschlagsliste über die API",
}

CHANGE_ADDED = "added"
CHANGE_REMOVED = "removed"
CHANGE_VERSION = "version"
CHANGE_OS = "os"
CHANGE_TITLES = {
    CHANGE_ADDED: "neu",
    CHANGE_REMOVED: "entfernt",
    CHANGE_VERSION: "Version geändert",
    CHANGE_OS: "Betriebssystem",
}


@dataclass(frozen=True)
class ServerTags:
    """Sachgebiet und Mandanten eines Systems, wie am Server eingetragen (seit 3.44.0)."""

    team: str = ""
    tenants: tuple[str, ...] = ()


class SystemConflictError(ValueError):
    """Zwei Systeme lassen sich nicht zu einem machen; die Nachricht ist für die Seite."""


class SystemInUseError(ValueError):
    """Das System wird von einer anderen Anwendung geführt und kann nicht gelöscht werden."""


@dataclass(frozen=True)
class Address:
    ip: str
    prefix: int | None
    network: str

    @property
    def label(self) -> str:
        return f"{self.ip}/{self.prefix}" if self.prefix is not None else self.ip


@dataclass(frozen=True)
class Software:
    name: str
    version: str
    publisher: str
    installed: str
    uninstall_key: str = ""
    """Name des Uninstall-Schlüssels, z. B. ``Notepad++`` oder bei MSI der ProductCode (1.39.0)."""
    upgrade_code: str = ""
    """UpgradeCode eines MSI-Produkts als ``{…}``, sonst leer (1.39.0)."""


@dataclass(frozen=True)
class Disk:
    name: str
    label: str
    filesystem: str
    size_bytes: int
    free_bytes: int

    @property
    def used_percent(self) -> int:
        if not self.size_bytes:
            return 0
        return round(100 * (self.size_bytes - self.free_bytes) / self.size_bytes)


@dataclass(frozen=True)
class Folder:
    """Größe eines ausgewählten Ordners (seit 2.11.0)."""

    path: str
    exists: bool
    size_bytes: int
    file_count: int
    complete: bool
    """False: Ein Teil war nicht lesbar oder die Zeit lief ab; die Größe ist ein Mindestwert."""
    reason: str = ""
    """Seit 2.12.0, wenn nicht vollständig: ``time`` oder ``access``; leer = unbekannt."""

    @property
    def reason_title(self) -> str:
        if self.complete:
            return ""
        return FOLDER_REASONS.get(self.reason, "unvollständig")

    @property
    def size_label(self) -> str:
        if self.size_bytes < 1024:
            return f"{self.size_bytes} Byte"
        units = ("KB", "MB", "GB")
        size = self.size_bytes / 1024
        index = 0
        while size >= 1024 and index < len(units) - 1:
            size /= 1024
            index += 1
        return f"{size:.1f}".replace(".", ",") + f" {units[index]}"


# Programmpfade Windows-eigener Dienste (seit 1.38.0). Gemessen an Windows Server 2025: 211 von
# 222 Diensten liegen unter dem Windows-Ordner; Defender, Media Player und Edge liegen daneben.
_WINDOWS_PATHS = (
    "%systemroot%\\",
    "\\systemroot\\",
    "system32\\",
    "\\windows\\",
    "\\programdata\\microsoft\\windows defender\\",
    "\\program files\\windows defender",
    "\\program files\\windows media player\\",
    "\\program files (x86)\\microsoft\\edge",
    "\\program files (x86)\\microsoft\\edgeupdate\\",
)


def is_windows_path(image_path: str) -> bool:
    """Liegt das Programm eines Dienstes im Windows-Ordner oder einem bekannten Windows-Teil?"""
    path = image_path.strip().strip('"').lower()
    if not path:
        return False
    if len(path) > 2 and path[1] == ":":
        path = path[2:]
    return any(path.startswith(prefix) for prefix in _WINDOWS_PATHS)


@dataclass(frozen=True)
class Service:
    name: str
    display_name: str
    status: str
    start_type: str
    account: str
    image_path: str = ""
    trigger_start: bool = False
    """Start über einen Auslöser (Registry ``TriggerInfo``); „gestoppt“ ist normal (2.15.0)."""

    @property
    def is_windows(self) -> bool:
        return is_windows_path(self.image_path)


@dataclass(frozen=True)
class ServerCertificate:
    """Ein Zertifikat im Computer-Speicher eines Systems (seit 1.38.0)."""

    store: str
    fingerprint_sha256: str
    subject: str
    issuer: str
    not_before: datetime | None
    not_after: datetime | None
    serial: str
    friendly_name: str
    private_key: bool
    dns_names: tuple[str, ...]
    inventory_id: int | None = None
    """Nummer im Zertifikatsinventar, wenn der Fingerabdruck dort bekannt ist."""
    thumbprint: str = ""
    """SHA-1 (Thumbprint), Großbuchstaben ohne Trenner, wie IIS ihn bindet (2.15.0)."""
    der: str = ""
    """Das Zertifikat selbst als Base64 (DER), nur mit privatem Schlüssel gemeldet (2.17.0)."""

    @property
    def pem(self) -> str:
        """PEM zum Übernehmen ins Inventar; leer ohne gemeldetes Zertifikat."""
        if not self.der:
            return ""
        lines = [self.der[i : i + 64] for i in range(0, len(self.der), 64)]
        return "\n".join(["-----BEGIN CERTIFICATE-----", *lines, "-----END CERTIFICATE-----", ""])

    @property
    def self_signed(self) -> bool:
        """Aussteller gleich Inhaber: selbstsigniert (seit 2.15.0 ohne Kennzeichen am Server)."""
        return bool(self.subject) and self.subject.casefold() == self.issuer.casefold()

    @property
    def label(self) -> str:
        if self.dns_names:
            return self.dns_names[0]
        for part in self.subject.split(","):
            if part.strip().upper().startswith("CN="):
                return part.strip()[3:]
        return self.subject or self.fingerprint_sha256[:23]


@dataclass(frozen=True)
class Hardware:
    cpu_name: str = ""
    cpu_cores: int | None = None
    cpu_logical: int | None = None
    memory_bytes: int | None = None


TASK_STATE_TITLES = {
    "Unknown": "unbekannt",
    "Disabled": "deaktiviert",
    "Queued": "wartet",
    "Ready": "bereit",
    "Running": "läuft",
}


@dataclass(frozen=True)
class TaskRun:
    """Ein Lauf einer Aufgabe aus dem Protokoll der Aufgabenplanung (seit 3.1.0)."""

    at: datetime
    result: int

    @property
    def ok(self) -> bool:
        return task_results.is_ok(self.result)

    @property
    def result_hex(self) -> str:
        return f"0x{self.result & 0xFFFFFFFF:08X}"

    @property
    def result_title(self) -> str:
        # Das Protokoll verpackt den Rückgabewert eines Programms als Windows-Fehler
        # (0x8007....): „exit 3“ steht dort als 0x80070003. Gemessen an Windows.
        # Welche der beiden Bedeutungen gilt, lässt sich daran nicht ablesen.
        value = self.result & 0xFFFFFFFF
        if 0x80070000 <= value <= 0x8007FFFF:
            return f"Rückgabewert oder Windows-Fehler {value & 0xFFFF}"
        return task_results.title(self.result)


@dataclass(frozen=True)
class ScheduledTask:
    """Geplante Aufgabe außerhalb von ``\\Microsoft\\`` (seit 2.15.0)."""

    path: str
    enabled: bool
    state: str
    last_run: datetime | None
    last_result: int | None
    """LastTaskResult wie gemeldet (HRESULT, auch negativ); None = nie gelaufen oder unbekannt."""
    next_run: datetime | None
    missed_runs: int = 0
    account: str = ""
    runs: tuple[TaskRun, ...] | None = None
    """Letzte Läufe, jüngster zuerst (seit 3.1.0); None = nicht gemeldet (Protokoll aus)."""

    @property
    def failed_runs(self) -> int:
        return sum(1 for run in self.runs or () if not run.ok)

    @property
    def last_ok_run(self) -> datetime | None:
        return next((run.at for run in self.runs or () if run.ok), None)

    @property
    def name(self) -> str:
        return self.path.rsplit("\\", 1)[-1] or self.path

    @property
    def folder(self) -> str:
        head = self.path.rsplit("\\", 1)[0]
        return head + "\\" if head else "\\"

    @property
    def result_hex(self) -> str:
        if self.last_result is None:
            return ""
        return f"0x{self.last_result & 0xFFFFFFFF:08X}"

    @property
    def result_title(self) -> str:
        """Bedeutung des Ergebnisses im Klartext, leer wenn unbekannt (seit 3.1.0)."""
        return task_results.title(self.last_result)

    @property
    def state_title(self) -> str:
        return TASK_STATE_TITLES.get(self.state, self.state)


EVENT_TITLES = {
    41: "Neustart ohne sauberes Herunterfahren (Kernel-Power 41)",
    6008: "Unerwartetes Herunterfahren (EventLog 6008)",
}


@dataclass(frozen=True)
class RestartEvent:
    """Ein unerwarteter Neustart aus dem Systemprotokoll (seit 2.15.0)."""

    occurred_at: datetime
    event_id: int
    source: str = ""

    @property
    def title(self) -> str:
        return EVENT_TITLES.get(self.event_id, f"Ereignis {self.event_id}")


@dataclass(frozen=True)
class IisBinding:
    """Bindung einer IIS-Site (seit 2.15.0)."""

    site: str
    site_state: str
    protocol: str
    binding: str
    host: str
    thumbprint: str
    store: str


DEFENDER_PRESENT = "present"
DEFENDER_ABSENT = "absent"


@dataclass(frozen=True)
class Defender:
    """Zustand von Microsoft Defender (seit 2.15.0)."""

    state: str
    """present oder absent (nicht installiert)."""
    mode: str = ""
    """AMRunningMode, z. B. Normal, Passive Mode; leer = unbekannt."""
    realtime: bool | None = None
    signature_at: datetime | None = None
    source: str = ""
    """cim (Get-MpComputerStatus) oder registry (ohne Administratorrechte)."""

    @property
    def passive(self) -> bool:
        mode = self.mode.casefold()
        return "passive" in mode or "edr" in mode


@dataclass(frozen=True)
class Report:
    """Eine geprüfte Meldung."""

    name: str
    fqdn: str
    os_family: str
    os_name: str
    os_version: str
    os_build: str
    last_boot: datetime | None
    last_update: str
    addresses: tuple[Address, ...]
    software: tuple[Software, ...]
    hardware: Hardware = Hardware()
    os_display_version: str = ""
    os_revision: str = ""
    reboot_pending: bool | None = None
    disks: tuple[Disk, ...] = ()
    services: tuple[Service, ...] = ()
    """Hardware, Patchstand, Datenträger und Dienste seit 1.37.0; ältere Meldungen ohne."""
    certificates: tuple[ServerCertificate, ...] = ()
    folders: tuple[Folder, ...] = ()
    """Ordnergrößen seit 2.11.0; ältere Meldungen ohne."""
    tasks: tuple[ScheduledTask, ...] | None = None
    events: tuple[RestartEvent, ...] | None = None
    iis: tuple[IisBinding, ...] | None = None
    defender: Defender | None = None
    updates: tuple[PendingUpdate, ...] | None = None
    """Seit 3.59.0: bereitgestellte Updates aus dem SCCM-Client; None = nicht gemeldet."""
    patches: tuple[Patch, ...] | None = None
    hotfixes: tuple[Patch, ...] | None = None
    """Seit 3.59.0, für die Patch-Suche: Bewertung des SCCM-Clients und Liste von Windows."""
    """Seit 2.15.0. None heißt „nicht gemeldet“ (älteres Skript, fehlende Rechte, kein IIS)."""
    missing: tuple[str, ...] = ()
    """Was das Skript nicht lesen konnte, z. B. „geplante Aufgaben“ ohne Administratorrechte."""
    load: LoadReading | None = None
    """Seit 3.60.0: Zähler der CPU-Zeit und verfügbarer Arbeitsspeicher; None = nicht gemeldet."""
    runtimes: tuple[Runtime, ...] | None = None
    """Seit 3.72.0: Laufzeiten (PHP, Java, .NET); None = nicht gelesen, leer = keine."""
    containers: tuple[str, ...] = ()
    """Seit 3.72.0: ``docker`` oder ``podman`` ist vorhanden; der Inhalt wird nicht gelesen."""


@dataclass(frozen=True)
class SystemRecord:
    id: int
    name: str
    fqdn: str
    os_family: str
    os_name: str
    os_version: str
    os_build: str
    last_boot: datetime | None
    last_update: str
    first_report_at: datetime
    last_report_at: datetime
    report_count: int
    software_count: int
    addresses: tuple[Address, ...] = ()
    inventory: str = INVENTORY_AUTO
    origin: str = ORIGIN_REPORT
    hardware: Hardware = Hardware()
    os_display_version: str = ""
    os_revision: str = ""
    reboot_pending: bool | None = None
    disks: tuple[Disk, ...] = ()
    folders: tuple[Folder, ...] = ()
    tasks_reported: bool = False
    state_checked_at: datetime | None = None
    """Letzter kurzer Lauf (seit 3.2.0); None = noch keiner."""
    external: bool = False
    """Von außen erreichbar (seit 3.5.0): verkürzt die Frist einer Schwachstelle."""
    events_reported: bool = False
    iis_reported: bool = False
    updates_reported: bool = False
    patches_reported: bool = False
    hotfixes_reported: bool = False
    defender: Defender | None = None
    missing: tuple[str, ...] = ()

    @property
    def build_label(self) -> str:
        """Build mit Revision (Patchstand), z. B. 26100.32230."""
        if self.os_build and self.os_revision:
            return f"{self.os_build}.{self.os_revision}"
        return self.os_build

    @property
    def fullest_disk(self) -> Disk | None:
        return max(self.disks, key=lambda d: d.used_percent, default=None)

    @property
    def memory_gb(self) -> str:
        if not self.hardware.memory_bytes:
            return ""
        return f"{self.hardware.memory_bytes / 1024**3:.1f}".replace(".", ",")

    @property
    def name_complete(self) -> bool:
        """Der Name ist ein FQDN. Ältere Kurznamen sind es nicht, bis sie bereinigt sind."""
        return is_fqdn(self.name)

    @property
    def has_report(self) -> bool:
        return self.report_count > 0

    @property
    def inventory_title(self) -> str:
        return INVENTORY_TITLES.get(self.inventory, self.inventory)

    @property
    def origin_title(self) -> str:
        return ORIGIN_TITLES.get(self.origin, self.origin)

    @property
    def os_label(self) -> str:
        parts = [self.os_name, self.os_version]
        return " ".join(part for part in parts if part) or "—"

    @property
    def ip_addresses(self) -> tuple[str, ...]:
        return tuple(address.ip for address in self.addresses)


@dataclass(frozen=True)
class Change:
    id: int
    changed_at: datetime
    kind: str
    name: str
    old_version: str
    new_version: str

    @property
    def title(self) -> str:
        return CHANGE_TITLES.get(self.kind, self.kind)


@dataclass(frozen=True)
class SoftwareHit:
    """Eine Anwendung auf einem System, für die Suche über alle Systeme."""

    system_id: int
    system: str
    name: str
    version: str
    publisher: str
    installed: str


@dataclass(frozen=True)
class ReportResult:
    system_id: int
    created: bool
    changes: int


@dataclass(frozen=True)
class StateReport:
    """Kurzer Lauf (seit 3.2.0): nur, was sich schnell ändert und Alarme auslöst."""

    name: str
    last_boot: datetime | None
    reboot_pending: bool | None
    disks: tuple[Disk, ...]
    services: tuple[Service, ...]
    tasks: tuple[ScheduledTask, ...] | None
    events: tuple[RestartEvent, ...] | None
    fqdn: str = ""
    """Wie in der vollen Meldung: Damit ergänzt die API einen Kurznamen."""
    load: LoadReading | None = None
    """Seit 3.60.0: Zähler der CPU-Zeit und verfügbarer Arbeitsspeicher; None = nicht gemeldet."""


@dataclass(frozen=True)
class RevisionRow:
    """Was patchstate.top_revisions je Server braucht."""

    os_family: str
    os_build: str
    os_revision: str

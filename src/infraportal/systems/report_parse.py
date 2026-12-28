"""Prüfen der Meldungen, die Server über die API schicken (volle Meldung, kurzer Lauf).

Ein eigenes Modul, vorher Teil von ``repository.py``.
Ein Feld, das nicht passt, ergibt einen ``ReportError`` mit dem Namen des Felds. Das
Modul schreibt nichts; gespeichert wird in ``repositories/reports.py``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import re
from datetime import datetime

from ..db import to_db_timestamp
from ..dnslookup import is_hostname
from ..guids import normalize_guid
from ..hostnames import MAX_LENGTH, is_ip_address, normalize
from .load import LoadReading, parse_load
from .models import (
    DEFENDER_ABSENT,
    DEFENDER_PRESENT,
    FOLDER_REASONS,
    Address,
    Defender,
    Disk,
    Folder,
    Hardware,
    IisBinding,
    Report,
    RestartEvent,
    ScheduledTask,
    ServerCertificate,
    Service,
    Software,
    StateReport,
    TaskRun,
)
from .patchsearch import MAX_HOTFIXES, MAX_PATCHES, SOURCE_HOTFIX, SOURCE_SCCM, Patch
from .runtimes import (
    CONTAINER_TITLES,
    MAX_CONTAINERS,
    MAX_RUNTIMES,
    ORIGIN_TITLES,
    ORIGIN_UNKNOWN,
    PRODUCT_DOTNET_FRAMEWORK,
    PRODUCT_PHP,
    PRODUCT_TITLES,
    SOURCE_CONFIG,
    SOURCE_TITLES,
    USE_TITLES,
    Runtime,
    cycle_of,
    framework_version,
    sort_key,
)
from .updates import MAX_UPDATES, PendingUpdate

MAX_SOFTWARE = 5000
MAX_ADDRESSES = 64
MAX_DISKS = 64
MAX_FOLDERS = 50

MAX_SERVICES = 3000
MAX_CERTIFICATES = 500
MAX_TASKS = 1000
MAX_TASK_RUNS = 20
"""So viele Läufe je Aufgabe nimmt das Portal aus dem Verlauf an (seit 3.1.0)."""
MAX_EVENTS = 200
MAX_IIS_BINDINGS = 500
MAX_MISSING = 20
MAX_BYTES = 2**62
MAX_NAME = MAX_LENGTH
_MAX_TEXT = 200

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
OS_FAMILIES = ("windows", "linux", "other")


class ReportError(ValueError):
    """Die Meldung ist ungültig; die Nachricht nennt das Feld."""


def _text(value: object, field: str, limit: int = _MAX_TEXT) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ReportError(f"{field}: Text erwartet")
    cleaned = " ".join(value.split())
    return cleaned[:limit]


def _date(value: object, field: str) -> str:
    text = _text(value, field, 10)
    if text and not _DATE.match(text):
        raise ReportError(f"{field}: Datum als JJJJ-MM-TT erwartet")
    return text


def _timestamp(value: object, field: str) -> datetime | None:
    text = _text(value, field, 40)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReportError(f"{field}: Zeitpunkt nach ISO 8601 erwartet") from exc
    if parsed.tzinfo is None:
        raise ReportError(f"{field}: Zeitpunkt braucht eine Zeitzone, z. B. Z")
    return parsed


def _address(raw: object, index: int) -> Address:
    if not isinstance(raw, dict):
        raise ReportError(f"addresses[{index}]: Objekt erwartet")
    try:
        ip = ipaddress.ip_address(_text(raw.get("ip"), f"addresses[{index}].ip", 64))
    except ValueError as exc:
        raise ReportError(f"addresses[{index}].ip: keine IP-Adresse") from exc
    prefix_text = _text(
        raw.get("prefix") if not isinstance(raw.get("prefix"), int) else str(raw["prefix"]),
        "prefix",
        3,
    )
    prefix: int | None = None
    network = ""
    if prefix_text:
        if not prefix_text.isdigit() or int(prefix_text) > ip.max_prefixlen:
            raise ReportError(f"addresses[{index}].prefix: Präfixlänge erwartet")
        prefix = int(prefix_text)
        # Das Netz rechnet das Portal selbst aus; ein gemeldetes Netz wird nicht übernommen.
        network = str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False))
    return Address(str(ip), prefix, network)


def _count(value: object, field: str, maximum: int = MAX_BYTES) -> int | None:
    """Ganze Zahl aus der Meldung; PowerShell sendet sie oft als Text. Leer heißt unbekannt."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ReportError(f"{field}: Zahl erwartet")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ReportError(f"{field}: Zahl erwartet")
    if not 0 <= number <= maximum:
        raise ReportError(f"{field}: Zahl außerhalb des Bereichs")
    return number


def _flag(value: object, field: str) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ReportError(f"{field}: true oder false erwartet")


def _load_reading(raw: object) -> LoadReading | None:
    try:
        return parse_load(raw)
    except ValueError as exc:
        raise ReportError(str(exc)) from None


def _hardware(raw: object) -> Hardware:
    if raw is None:
        return Hardware()
    if not isinstance(raw, dict):
        raise ReportError("hardware: Objekt erwartet")
    return Hardware(
        cpu_name=_text(raw.get("cpu"), "hardware.cpu"),
        cpu_cores=_count(raw.get("cores"), "hardware.cores", 100_000),
        cpu_logical=_count(raw.get("logical"), "hardware.logical", 100_000),
        memory_bytes=_count(raw.get("memory"), "hardware.memory"),
    )


def _disks(raw: object) -> tuple[Disk, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ReportError("disks: Liste erwartet")
    if len(raw) > MAX_DISKS:
        raise ReportError(f"disks: höchstens {MAX_DISKS}")
    disks: dict[str, Disk] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ReportError(f"disks[{index}]: Objekt erwartet")
        name = _text(item.get("name"), f"disks[{index}].name", 64)
        size = _count(item.get("size"), f"disks[{index}].size")
        free = _count(item.get("free"), f"disks[{index}].free")
        if not name or size is None or free is None:
            raise ReportError(f"disks[{index}]: name, size und free erwartet")
        if free > size:
            raise ReportError(f"disks[{index}].free: größer als size")
        disks.setdefault(
            name.casefold(),
            Disk(
                name,
                _text(item.get("label"), f"disks[{index}].label", 100),
                _text(item.get("filesystem"), f"disks[{index}].filesystem", 20),
                size,
                free,
            ),
        )
    return tuple(sorted(disks.values(), key=lambda d: d.name.casefold()))


def _folders(raw: object) -> tuple[Folder, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ReportError("folders: Liste erwartet")
    if len(raw) > MAX_FOLDERS:
        raise ReportError(f"folders: höchstens {MAX_FOLDERS}")
    folders: dict[str, Folder] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ReportError(f"folders[{index}]: Objekt erwartet")
        path = _text(item.get("path"), f"folders[{index}].path", 260)
        if not path:
            raise ReportError(f"folders[{index}]: path erwartet")
        exists = _flag(item.get("exists"), f"folders[{index}].exists")
        complete = _flag(item.get("complete"), f"folders[{index}].complete")
        reason = _text(item.get("reason"), f"folders[{index}].reason", 20)
        folders.setdefault(
            path.casefold(),
            Folder(
                path,
                True if exists is None else exists,
                _count(item.get("size"), f"folders[{index}].size") or 0,
                _count(item.get("files"), f"folders[{index}].files") or 0,
                True if complete is None else complete,
                reason if reason in FOLDER_REASONS else "",
            ),
        )
    return tuple(sorted(folders.values(), key=lambda f: f.path.casefold()))


def _services(raw: object) -> tuple[Service, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ReportError("services: Liste erwartet")
    if len(raw) > MAX_SERVICES:
        raise ReportError(f"services: höchstens {MAX_SERVICES}")
    services: dict[str, Service] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ReportError(f"services[{index}]: Objekt erwartet")
        name = _text(item.get("name"), f"services[{index}].name", 256)
        if not name:
            continue
        services.setdefault(
            name.casefold(),
            Service(
                name,
                _text(item.get("display_name"), f"services[{index}].display_name"),
                _text(item.get("status"), f"services[{index}].status", 40),
                _text(item.get("start_type"), f"services[{index}].start_type", 40),
                _text(item.get("account"), f"services[{index}].account"),
                _text(item.get("path"), f"services[{index}].path", 1000),
                bool(_flag(item.get("trigger"), f"services[{index}].trigger")),
            ),
        )
    return tuple(sorted(services.values(), key=lambda s: s.name.casefold()))


def _fingerprint(value: object, field: str) -> str:
    """SHA-256 in der Schreibweise des Zertifikatsinventars: AB:CD:… (Großbuchstaben)."""
    text = _text(value, field, 100).replace(":", "").replace(" ", "").upper()
    if len(text) != 64 or any(c not in "0123456789ABCDEF" for c in text):
        raise ReportError(f"{field}: SHA-256 als 64 Hex-Zeichen erwartet")
    return ":".join(text[i : i + 2] for i in range(0, 64, 2))


def _certificates(raw: object) -> tuple[ServerCertificate, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ReportError("certificates: Liste erwartet")
    if len(raw) > MAX_CERTIFICATES:
        raise ReportError(f"certificates: höchstens {MAX_CERTIFICATES}")
    found: dict[tuple[str, str], ServerCertificate] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ReportError(f"certificates[{index}]: Objekt erwartet")
        field = f"certificates[{index}]"
        dns = item.get("dns") or []
        if not isinstance(dns, list):
            raise ReportError(f"{field}.dns: Liste erwartet")
        fingerprint = _fingerprint(item.get("sha256"), f"{field}.sha256")
        certificate = ServerCertificate(
            store=_text(item.get("store"), f"{field}.store", 40) or "My",
            fingerprint_sha256=fingerprint,
            subject=_text(item.get("subject"), f"{field}.subject", 500),
            issuer=_text(item.get("issuer"), f"{field}.issuer", 500),
            not_before=_timestamp(item.get("not_before"), f"{field}.not_before"),
            not_after=_timestamp(item.get("not_after"), f"{field}.not_after"),
            serial=_text(item.get("serial"), f"{field}.serial", 100),
            friendly_name=_text(item.get("friendly_name"), f"{field}.friendly_name"),
            private_key=bool(_flag(item.get("private_key"), f"{field}.private_key")),
            dns_names=tuple(_text(name, f"{field}.dns", 253) for name in dns[:50] if name),
            thumbprint=_thumbprint(item.get("thumbprint"), f"{field}.thumbprint"),
            der=_der(item.get("der"), f"{field}.der", fingerprint),
        )
        found.setdefault((certificate.store, certificate.fingerprint_sha256), certificate)
    return tuple(
        sorted(
            found.values(),
            key=lambda c: (
                c.not_after is None,
                c.not_after.isoformat() if c.not_after else "",
                c.store,
            ),
        )
    )


def _thumbprint(value: object, field: str) -> str:
    """SHA-1 als 40 Hex-Zeichen in Großbuchstaben; leer, wenn nicht gemeldet."""
    text = _text(value, field, 100).replace(":", "").replace(" ", "").replace("-", "").upper()
    if not text:
        return ""
    if len(text) != 40 or any(c not in "0123456789ABCDEF" for c in text):
        raise ReportError(f"{field}: SHA-1 als 40 Hex-Zeichen erwartet")
    return text


MAX_DER_TEXT = 22_000
"""Base64 eines Zertifikats; 16 KB DER reichen auch für lange Ketten von Namen."""


def _der(value: object, field: str, fingerprint: str) -> str:
    """Zertifikat als Base64; muss zum gemeldeten SHA-256 passen, sonst ist die Meldung falsch."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) > MAX_DER_TEXT:
        raise ReportError(f"{field}: Base64 bis {MAX_DER_TEXT} Zeichen erwartet")
    text = "".join(value.split())
    try:
        raw = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ReportError(f"{field}: kein Base64") from exc
    actual = hashlib.sha256(raw).hexdigest().upper()
    if ":".join(actual[i : i + 2] for i in range(0, 64, 2)) != fingerprint:
        raise ReportError(f"{field}: passt nicht zum SHA-256 des Zertifikats")
    return base64.b64encode(raw).decode("ascii")


def _int32(value: object, field: str) -> int | None:
    """Ergebniscode einer Aufgabe: ganze Zahl, auch negativ (HRESULT); leer heißt unbekannt."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ReportError(f"{field}: Zahl erwartet")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        number = int(value.strip())
    else:
        raise ReportError(f"{field}: Zahl erwartet")
    if not -(2**31) <= number < 2**32:
        raise ReportError(f"{field}: Zahl außerhalb des Bereichs")
    return number


def _list(raw: object, field: str, maximum: int) -> list | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ReportError(f"{field}: Liste erwartet")
    if len(raw) > maximum:
        raise ReportError(f"{field}: höchstens {maximum}")
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ReportError(f"{field}[{index}]: Objekt erwartet")
    return raw


def _task_runs(raw: object, field: str) -> tuple[TaskRun, ...] | None:
    """Verlauf einer Aufgabe als Text ``Zeit=Ergebnis;Zeit=Ergebnis``.

    Fehlt er, ist das Protokoll der Aufgabenplanung aus; leer heißt: an, aber kein Lauf. Ein
    flacher Text, weil verschachtelte Objekte die Übertragung per WinRM nicht überstehen.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ReportError(f"{field}: Text erwartet")
    parts = [part for part in raw.split(";") if part.strip()]
    if len(parts) > MAX_TASK_RUNS:
        raise ReportError(f"{field}: höchstens {MAX_TASK_RUNS}")
    runs: list[TaskRun] = []
    for index, part in enumerate(parts):
        moment, _, code = part.partition("=")
        at = _timestamp(moment.strip(), f"{field}[{index}].time")
        result = _int32(code.strip(), f"{field}[{index}].result")
        if at is None or result is None:
            raise ReportError(f"{field}[{index}]: Zeit=Ergebnis erwartet")
        runs.append(TaskRun(at, result))
    return tuple(sorted(runs, key=lambda run: run.at, reverse=True))


def _tasks(raw: object) -> tuple[ScheduledTask, ...] | None:
    items = _list(raw, "tasks", MAX_TASKS)
    if items is None:
        return None
    tasks: dict[str, ScheduledTask] = {}
    for index, item in enumerate(items):
        field = f"tasks[{index}]"
        path = _text(item.get("path"), f"{field}.path", 500)
        if not path:
            raise ReportError(f"{field}: path erwartet")
        enabled = _flag(item.get("enabled"), f"{field}.enabled")
        tasks.setdefault(
            path.casefold(),
            ScheduledTask(
                path=path,
                enabled=True if enabled is None else enabled,
                state=_text(item.get("state"), f"{field}.state", 20),
                last_run=_timestamp(item.get("last_run"), f"{field}.last_run"),
                last_result=_int32(item.get("last_result"), f"{field}.last_result"),
                next_run=_timestamp(item.get("next_run"), f"{field}.next_run"),
                missed_runs=_count(item.get("missed"), f"{field}.missed", 1_000_000) or 0,
                account=_text(item.get("account"), f"{field}.account"),
                runs=_task_runs(item.get("runs"), f"{field}.runs"),
            ),
        )
    return tuple(sorted(tasks.values(), key=lambda t: t.path.casefold()))


def _events(raw: object) -> tuple[RestartEvent, ...] | None:
    items = _list(raw, "events", MAX_EVENTS)
    if items is None:
        return None
    events: list[RestartEvent] = []
    for index, item in enumerate(items):
        field = f"events[{index}]"
        moment = _timestamp(item.get("time"), f"{field}.time")
        number = _count(item.get("id"), f"{field}.id", 65535)
        if moment is None or number is None:
            raise ReportError(f"{field}: time und id erwartet")
        events.append(
            RestartEvent(moment, number, _text(item.get("source"), f"{field}.source", 100))
        )
    return tuple(sorted(events, key=lambda e: e.occurred_at, reverse=True))


def _binding_host(binding: str) -> str:
    """Hostname aus „IP:Port:Host“; IPv6 steht in Klammern, der Host hat keinen Doppelpunkt."""
    return binding.rsplit(":", 1)[-1] if binding.count(":") >= 2 else ""


def _iis(raw: object) -> tuple[IisBinding, ...] | None:
    items = _list(raw, "iis", MAX_IIS_BINDINGS)
    if items is None:
        return None
    bindings: list[IisBinding] = []
    for index, item in enumerate(items):
        field = f"iis[{index}]"
        site = _text(item.get("site"), f"{field}.site")
        if not site:
            raise ReportError(f"{field}: site erwartet")
        binding = _text(item.get("binding"), f"{field}.binding", 300)
        bindings.append(
            IisBinding(
                site=site,
                site_state=_text(item.get("state"), f"{field}.state", 20),
                protocol=_text(item.get("protocol"), f"{field}.protocol", 20).lower(),
                binding=binding,
                host=_text(item.get("host"), f"{field}.host", 253) or _binding_host(binding),
                thumbprint=_thumbprint(item.get("thumbprint"), f"{field}.thumbprint"),
                store=_text(item.get("store"), f"{field}.store", 40),
            )
        )
    return tuple(bindings)


def _updates(raw: object) -> tuple[PendingUpdate, ...] | None:
    """Bereitgestellte Updates aus dem SCCM-Client (seit 3.59.0), dringende zuerst."""
    items = _list(raw, "updates", MAX_UPDATES)
    if items is None:
        return None
    updates: list[PendingUpdate] = []
    for index, item in enumerate(items):
        field = f"updates[{index}]"
        name = _text(item.get("name"), f"{field}.name", 500)
        if not name:
            raise ReportError(f"{field}: name erwartet")
        updates.append(
            PendingUpdate(
                update_id=_text(item.get("id"), f"{field}.id", 200),
                article=_text(item.get("article"), f"{field}.article", 64),
                name=name,
                state=_count(item.get("state"), f"{field}.state", 1000),
                deadline=_timestamp(item.get("deadline"), f"{field}.deadline"),
                available_at=_timestamp(item.get("available"), f"{field}.available"),
                restart_deadline=_timestamp(
                    item.get("restart_deadline"), f"{field}.restart_deadline"
                ),
                error_code=_count(item.get("error"), f"{field}.error", 2**32 - 1),
                percent=_count(item.get("percent"), f"{field}.percent", 100),
                url=_text(item.get("url"), f"{field}.url", 500),
            )
        )
    return tuple(sorted(updates, key=_update_order))


def _patches(raw: object) -> tuple[Patch, ...] | None:
    """Bewertung des SCCM-Clients (seit 3.59.0): je Update „Installed“ oder „Missing“. Einen
    anderen Status kennt die Patch-Suche nicht; solche Einträge bleiben weg."""
    items = _list(raw, "patches", MAX_PATCHES)
    if items is None:
        return None
    patches: list[Patch] = []
    for index, item in enumerate(items):
        field = f"patches[{index}]"
        article = _text(item.get("article"), f"{field}.article", 64)
        title = _text(item.get("title"), f"{field}.title", 500)
        status = _text(item.get("status"), f"{field}.status", 20).casefold()
        scanned = _timestamp(item.get("scanned"), f"{field}.scanned")
        if status not in ("installed", "missing") or not (article or title):
            continue
        patches.append(
            Patch(SOURCE_SCCM, article, title, status == "installed", scanned_at=scanned)
        )
    return tuple(patches)


def _hotfixes(raw: object) -> tuple[Patch, ...] | None:
    """Installierte Patches aus ``Get-HotFix`` (seit 3.59.0); „KB5143580“ wird zu „5143580“."""
    items = _list(raw, "hotfixes", MAX_HOTFIXES)
    if items is None:
        return None
    hotfixes: dict[str, Patch] = {}
    for index, item in enumerate(items):
        field = f"hotfixes[{index}]"
        name = _text(item.get("id"), f"{field}.id", 64)
        if not name:
            continue
        number = name[2:] if name[:2].upper() == "KB" and name[2:].isdigit() else name
        hotfixes.setdefault(
            number.casefold(),
            Patch(
                SOURCE_HOTFIX,
                number,
                _text(item.get("description"), f"{field}.description", 200),
                True,
                installed_on=_date(item.get("installed"), f"{field}.installed"),
            ),
        )
    return tuple(hotfixes.values())


def _update_order(update: PendingUpdate) -> tuple[int, str, str]:
    """Fehler und Neustart zuerst, dann nach Frist, dann nach Name."""
    rank = 0 if update.failed else 1 if update.restart_needed else 2
    deadline = to_db_timestamp(update.deadline) if update.deadline else "9"
    return rank, deadline, update.name.casefold()


def _defender(raw: object) -> Defender | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ReportError("defender: Objekt erwartet")
    state = _text(raw.get("state"), "defender.state", 20).lower()
    if state not in (DEFENDER_PRESENT, DEFENDER_ABSENT):
        raise ReportError("defender.state: present oder absent erwartet")
    if state == DEFENDER_ABSENT:
        return Defender(DEFENDER_ABSENT)
    return Defender(
        state=DEFENDER_PRESENT,
        mode=_text(raw.get("mode"), "defender.mode", 40),
        realtime=_flag(raw.get("realtime"), "defender.realtime"),
        signature_at=_timestamp(raw.get("signature_updated"), "defender.signature_updated"),
        source=_text(raw.get("source"), "defender.source", 20),
    )


def _missing(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ReportError("missing: Liste erwartet")
    found: list[str] = []
    for index, item in enumerate(raw[:MAX_MISSING]):
        text = _text(item, f"missing[{index}]", 100)
        if text and text not in found:
            found.append(text)
    return tuple(found)


_CYCLE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){0,2}$")


def _uses(value: object, field: str) -> tuple[str, ...]:
    """„iis,process“ (flaches Objekt aus PowerShell) oder eine Liste; Unbekanntes fällt weg."""
    if isinstance(value, list):
        parts = [_text(item, field, 20) for item in value[:20]]
    else:
        parts = _text(value, field).split(",")
    named = {part.strip().casefold() for part in parts}
    return tuple(key for key in USE_TITLES if key in named)


def _runtimes(raw: object) -> tuple[Runtime, ...] | None:
    """Laufzeiten (seit 3.72.0). None = nicht gelesen. Nachsichtig mit Werten, die ein neueres
    Skript schicken könnte: Ein unbekanntes Produkt bleibt weg, eine unbekannte Herkunft ist
    „unbekannt“. Streng nur mit der Form."""
    items = _list(raw, "runtimes", MAX_RUNTIMES)
    if items is None:
        return None
    found: dict[tuple[str, str, str, str, tuple[str, ...]], Runtime] = {}
    for index, item in enumerate(items):
        field = f"runtimes[{index}]"
        product = _text(item.get("product"), f"{field}.product", 40).casefold()
        if product not in PRODUCT_TITLES:
            continue
        version = _text(item.get("version"), f"{field}.version", 100)
        cycle = cycle_of(product, version)
        if product == PRODUCT_DOTNET_FRAMEWORK:
            # Der Versionstext der Registry sagt bei 4.x nicht sicher, welcher Zweig es ist
            # (4.8.1 meldet „4.8.09032“); die Release-Nummer schon.
            release = _count(item.get("release"), f"{field}.release", 10**9)
            cycle = framework_version(release or 0) or cycle
        if not cycle:
            named = _text(item.get("cycle"), f"{field}.cycle", 20)
            cycle = named if _CYCLE.match(named) else ""
        origin = _text(item.get("origin"), f"{field}.origin", 20).casefold()
        source = _text(item.get("source"), f"{field}.source", 30).casefold()
        uses = _uses(item.get("in_use"), f"{field}.in_use")
        # Ohne Version und Zweig sagt ein Eintrag nichts. Die eine Ausnahme: der Hinweis auf das
        # PHP ohne Nummer im Namen (Red-Hat-Familie), den runtimes.resolve dem Paket zuordnet.
        hint = product == PRODUCT_PHP and source == SOURCE_CONFIG and bool(uses)
        if not version and not cycle and not hint:
            continue
        runtime = Runtime(
            product,
            version,
            cycle,
            vendor=_text(item.get("vendor"), f"{field}.vendor"),
            path=_text(item.get("path"), f"{field}.path", 400),
            origin=origin if origin in ORIGIN_TITLES else ORIGIN_UNKNOWN,
            source=source if source in SOURCE_TITLES else "",
            in_use=uses,
            used_by=_text(item.get("used_by"), f"{field}.used_by", 400),
        )
        key = (product, cycle, version, runtime.path.casefold(), uses if not version else ())
        found.setdefault(key, runtime)
    return tuple(sorted(found.values(), key=sort_key))


def _containers(raw: object) -> tuple[str, ...]:
    """Docker oder Podman ist vorhanden (seit 3.72.0); der Inhalt wird nicht inventarisiert."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ReportError("containers: Liste erwartet")
    named = {_text(item, f"containers[{index}]", 20).casefold() for index, item in enumerate(raw)}
    return tuple(name for name in CONTAINER_TITLES if name in named)[:MAX_CONTAINERS]


def parse_state(payload: object) -> StateReport:
    """Prüft das Ergebnis eines kurzen Laufs; liest dieselben Felder wie die volle Meldung.

    Alles andere in der Meldung bleibt unbeachtet: Der kurze Lauf liefert es leer.
    """
    if not isinstance(payload, dict):
        raise ReportError("Objekt erwartet")
    name = normalize(_text(payload.get("name"), "name", MAX_NAME + 1))
    if not name or len(name) > MAX_NAME or is_ip_address(name) or not is_hostname(name):
        raise ReportError("name: ein DNS-Name wird erwartet, am besten der FQDN")
    os_raw = payload.get("os") or {}
    if not isinstance(os_raw, dict):
        raise ReportError("os: Objekt erwartet")
    return StateReport(
        name=name,
        last_boot=_timestamp(os_raw.get("last_boot"), "os.last_boot"),
        reboot_pending=_flag(os_raw.get("reboot_pending"), "os.reboot_pending"),
        disks=_disks(payload.get("disks")),
        services=_services(payload.get("services")),
        tasks=_tasks(payload.get("tasks")),
        events=_events(payload.get("events")),
        fqdn=_text(payload.get("fqdn"), "fqdn", 253),
        load=_load_reading(payload.get("load")),
    )


def parse_report(payload: object) -> Report:
    """Prüft die Meldung eines Systems (Format: docs/systeme.md)."""
    if not isinstance(payload, dict):
        raise ReportError("Objekt erwartet")
    name = normalize(_text(payload.get("name"), "name", MAX_NAME + 1))
    if not name or len(name) > MAX_NAME or is_ip_address(name) or not is_hostname(name):
        raise ReportError("name: ein DNS-Name wird erwartet, am besten der FQDN")
    os_raw = payload.get("os") or {}
    if not isinstance(os_raw, dict):
        raise ReportError("os: Objekt erwartet")
    family = _text(os_raw.get("family"), "os.family", 20).lower() or "other"
    if family not in OS_FAMILIES:
        raise ReportError(f"os.family: eine von {', '.join(OS_FAMILIES)}")
    addresses_raw = payload.get("addresses") or []
    software_raw = payload.get("software") or []
    if not isinstance(addresses_raw, list) or not isinstance(software_raw, list):
        raise ReportError("addresses und software: Listen erwartet")
    if len(addresses_raw) > MAX_ADDRESSES:
        raise ReportError(f"addresses: höchstens {MAX_ADDRESSES}")
    if len(software_raw) > MAX_SOFTWARE:
        raise ReportError(f"software: höchstens {MAX_SOFTWARE}")
    addresses: dict[str, Address] = {}
    for index, raw in enumerate(addresses_raw):
        address = _address(raw, index)
        addresses.setdefault(address.ip, address)
    software: dict[tuple[str, str], Software] = {}
    for index, raw in enumerate(software_raw):
        if not isinstance(raw, dict):
            raise ReportError(f"software[{index}]: Objekt erwartet")
        item_name = _text(raw.get("name"), f"software[{index}].name")
        if not item_name:
            continue
        item = Software(
            item_name,
            _text(raw.get("version"), f"software[{index}].version", 100),
            _text(raw.get("publisher"), f"software[{index}].publisher"),
            _date(raw.get("installed"), f"software[{index}].installed"),
            _text(raw.get("key"), f"software[{index}].key"),
            normalize_guid(_text(raw.get("upgrade_code"), f"software[{index}].upgrade_code")),
        )
        software.setdefault((item.name.casefold(), item.version), item)
    return Report(
        name=name,
        fqdn=_text(payload.get("fqdn"), "fqdn", 253),
        os_family=family,
        os_name=_text(os_raw.get("name"), "os.name"),
        os_version=_text(os_raw.get("version"), "os.version", 100),
        os_build=_text(os_raw.get("build"), "os.build", 100),
        last_boot=_timestamp(os_raw.get("last_boot"), "os.last_boot"),
        last_update=_date(os_raw.get("last_update"), "os.last_update"),
        addresses=tuple(addresses.values()),
        software=tuple(sorted(software.values(), key=lambda s: (s.name.casefold(), s.version))),
        hardware=_hardware(payload.get("hardware")),
        load=_load_reading(payload.get("load")),
        os_display_version=_text(os_raw.get("display_version"), "os.display_version", 40),
        os_revision=_text(os_raw.get("revision"), "os.revision", 20),
        reboot_pending=_flag(os_raw.get("reboot_pending"), "os.reboot_pending"),
        disks=_disks(payload.get("disks")),
        services=_services(payload.get("services")),
        certificates=_certificates(payload.get("certificates")),
        folders=_folders(payload.get("folders")),
        tasks=_tasks(payload.get("tasks")),
        events=_events(payload.get("events")),
        iis=_iis(payload.get("iis")),
        updates=_updates(payload.get("updates")),
        patches=_patches(payload.get("patches")),
        hotfixes=_hotfixes(payload.get("hotfixes")),
        defender=_defender(payload.get("defender")),
        missing=_missing(payload.get("missing")),
        runtimes=_runtimes(payload.get("runtimes")),
        containers=_containers(payload.get("containers")),
    )

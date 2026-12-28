"""Abfrage von Linux-Servern über SSH (seit 2.16.0): Debian und die Red-Hat-Familie.

Eine Quelle für zwei Wege, wie bei Windows (abfrage.ps1): Der Sammelteil linux_abfrage.sh läuft
auf dem Server, die Auswertung unten baut daraus die Meldung. deploy/skripte/linux-abfrage.sh
ist eine Kopie des Sammelteils, deploy/skripte/linux-abfrage.py trägt den Block „Auswertung“
wörtlich; ein Test hält beide gleich.

Das Portal meldet sich mit einem eigenen Schlüssel an (Verwaltung → Anbindungen,
„SSH-Schlüssel erzeugen“). Den Hostschlüssel eines Servers merkt es sich bei der ersten
Verbindung; ein anderer Schlüssel danach bricht die Abfrage ab, bis ihn ein Admin freigibt.
"""

from __future__ import annotations

from pathlib import Path

from ..integrations.ssh.client import HostKeyCheck, SshQueryError, ssh_run

COLLECTOR = (Path(__file__).parent / "linux_abfrage.sh").read_bytes().replace(b"\r\n", b"\n")

# --- Auswertung: Anfang (wörtlich in deploy/skripte/linux-abfrage.py) ---
import re  # noqa: E402
from datetime import UTC, datetime  # noqa: E402

VERSION = 1
"""Format der Zeilen von linux-abfrage.sh, das diese Auswertung versteht."""
MAX_DISKS = 64

# Dienste: Zustand der Unit-Datei → Start wie bei Windows. "Inactive" statt "Stopped": Unter
# Linux ist ein eingeschalteter Dienst, der nicht läuft (z. B. Typ oneshot), oft gewollt; als
# Fehler zählt "Failed" (systemd: failed).
START_TYPES = {
    "enabled": "Automatic",
    "enabled-runtime": "Automatic",
    "disabled": "Disabled",
    "masked": "Disabled",
    "masked-runtime": "Disabled",
}
STATUSES = {"active": "Running", "reloading": "Running", "failed": "Failed"}


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _number(text: str) -> int | None:
    text = text.strip()
    return int(text) if text.isdigit() else None


def _day(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y-%m-%d")


def _service(unit: str, file_state: str, active: str, description: str) -> dict:
    return {
        "name": unit[:-8] if unit.endswith(".service") else unit,
        "display_name": description,
        "status": STATUSES.get(active, "Inactive"),
        "start_type": START_TYPES.get(file_state, "Manual"),
        "account": "",
        "path": "",
        "trigger": False,
    }


def _runtimes(lines: list) -> tuple[list, list] | None:
    """Laufzeiten und Container aus den Zeilen „rt“ (seit 3.72.0); None = Teil nicht gelaufen.

    PHP selbst liest das Portal aus den Paketen. Von hier kommen nur Hinweise, wodurch ein
    Zweig genutzt wird: FPM-Pool, Modul des Apache, Vorgabe der Kommandozeile.
    """
    if ["done"] not in lines:
        return None
    runtimes: list = []
    containers: list = []
    for kind, *values in lines:
        if kind == "java" and len(values) >= 4:
            runtimes.append(
                {
                    "product": "java",
                    "version": values[2] or values[3],
                    "vendor": values[1],
                    "path": values[0],
                    "source": "release-file",
                }
            )
        elif kind == "dotnet" and len(values) >= 2:
            runtimes.append(
                {
                    "product": "dotnet",
                    "version": values[1],
                    "vendor": "",
                    "path": values[0],
                    "source": "dotnet-folder",
                }
            )
        elif kind in ("phpfpm", "phpmod") and values:
            use = "fpm" if kind == "phpfpm" else "mod_php"
            runtimes.append(
                {"product": "php", "cycle": values[0], "source": "config", "in_use": use}
            )
        elif kind == "phpcli" and values:
            branch = re.search(r"php(\d+\.\d+)$", values[0])
            if branch:
                runtimes.append(
                    {
                        "product": "php",
                        "cycle": branch.group(1),
                        "source": "config",
                        "used_by": "Vorgabe der Kommandozeile",
                    }
                )
        elif kind == "container" and values and values[0] not in containers:
            containers.append(values[0])
    return runtimes, containers


def parse_output(text: str, server: str) -> dict:
    """Baut aus den Zeilen von linux-abfrage.sh eine Meldung (Format: docs/systeme.md)."""
    os_info: dict = {}
    host: dict = {}
    hardware: dict = {}
    usage: dict = {}
    addresses: list = []
    disks: dict = {}
    package_dates: dict = {}
    packages: list = []
    unit_files: dict = {}
    units: list = []
    missing: list = []
    runtime_lines: list = []
    ended = False
    version = None
    for line in text.splitlines():
        fields = line.rstrip("\r").split("\t")
        kind, values = fields[0], fields[1:]
        if kind == "version" and values:
            version = values[0]
        elif kind in ("os", "host", "hw", "load") and len(values) >= 2:
            {"os": os_info, "host": host, "hw": hardware, "load": usage}[kind][values[0]] = values[
                1
            ].strip()
        elif kind == "addr" and len(values) >= 2:
            ip, _, prefix = values[1].partition("/")
            if not ip.startswith(("fe80:", "169.254.")):
                addresses.append({"ip": ip, "prefix": prefix})
        elif kind == "disk" and len(values) >= 4:
            size, avail = _number(values[2]), _number(values[3])
            if size and avail is not None:
                disks.setdefault(
                    values[0],
                    {
                        "name": values[0][:64],
                        "label": values[4][:100] if len(values) > 4 else "",
                        "filesystem": values[1][:20],
                        "size": str(size),
                        "free": str(min(avail, size)),
                    },
                )
        elif kind == "pkgdate" and len(values) >= 2:
            package_dates[values[0]] = values[1]
        elif kind == "pkg" and len(values) >= 3:
            packages.append([*values, ""][:4])
        elif kind == "unitfile" and len(values) >= 2:
            unit_files[values[0]] = values[1]
        elif kind == "unit" and len(values) >= 3:
            units.append((values[0], values[1], values[2], values[4] if len(values) > 4 else ""))
        elif kind == "missing" and values and values[0] not in missing:
            missing.append(values[0])
        elif kind == "rt" and values:
            runtime_lines.append([value.strip() for value in values])
        elif kind == "end":
            ended = True
    if version != str(VERSION):
        raise ValueError(f"Sammelteil meldet Format {version!r}, erwartet {VERSION}")
    if not ended:
        raise ValueError("Ausgabe des Sammelteils ist unvollständig")

    now = _number(host.get("now", "")) or int(datetime.now(UTC).timestamp())
    uptime = os_info.get("uptime", "")
    last_boot = _utc(round(now - float(uptime))) if re.fullmatch(r"\d+(\.\d+)?", uptime) else ""
    last_change = _number(os_info.get("last_change", ""))
    fqdn = host.get("fqdn", "").lower()
    short = host.get("short", "").lower()
    listed = server.split("@")[-1].split(":")[0].lower()
    if "." in fqdn:
        name = fqdn
    elif "." in listed and listed.split(".")[0] == short:
        name = listed
    else:
        name = short or fqdn or listed

    software = []
    for package, version_text, publisher, installed in packages:
        if installed.strip().isdigit():
            day = _day(int(installed))
        else:
            day = package_dates.get(package) or package_dates.get(package.split(":")[0], "")
        software.append(
            {
                "name": package,
                "version": version_text,
                "publisher": publisher,
                "installed": day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else "",
                "key": package,
                "upgrade_code": "",
            }
        )

    services = []
    seen = set()
    for unit, load, active, description in units:
        if load != "not-found":
            seen.add(unit)
            services.append(_service(unit, unit_files.get(unit, ""), active, description))
    for unit, state in unit_files.items():
        if unit not in seen:
            services.append(_service(unit, state, "inactive", ""))

    memory_kb = _number(hardware.get("memory_kb", ""))
    available_kb = _number(usage.get("memory_available_kb", ""))
    ordered = sorted(disks.values(), key=lambda d: (d["name"] != "/", -int(d["size"])))
    if len(ordered) > MAX_DISKS:
        missing.append(f"Datenträger über {MAX_DISKS} (nur die größten)")
    report = {
        "name": name,
        "fqdn": fqdn if "." in fqdn else "",
        "os": {
            "family": "linux",
            "name": os_info.get("name", ""),
            "version": os_info.get("version_id", ""),
            "build": os_info.get("kernel", ""),
            "last_boot": last_boot,
            "last_update": _day(last_change) if last_change else "",
            "display_version": os_info.get("codename", ""),
            "revision": "",
            "reboot_pending": {"yes": True, "no": False}.get(os_info.get("reboot", "")),
        },
        "hardware": {
            "cpu": hardware.get("cpu", ""),
            "cores": hardware.get("cores", ""),
            "logical": hardware.get("logical", ""),
            "memory": str(memory_kb * 1024) if memory_kb else "",
        },
        # Seit 3.60.0: Zähler der CPU-Zeit und verfügbarer Arbeitsspeicher (systems/load.py).
        "load": {
            "cpu_idle": usage.get("cpu_idle", ""),
            "cpu_total": usage.get("cpu_total", ""),
            "memory_total": str(memory_kb * 1024) if memory_kb else "",
            "memory_available": str(available_kb * 1024) if available_kb is not None else "",
        },
        "addresses": addresses,
        "software": software,
        "disks": ordered[:MAX_DISKS],
        "services": sorted(services, key=lambda s: s["name"]),
        "missing": missing,
    }
    # Seit 3.72.0. Ohne den Teil (älterer Sammelteil) fehlen die Felder: „nicht gelesen“.
    found = _runtimes(runtime_lines)
    if found is not None:
        report["runtimes"], report["containers"] = found
    return report


# --- Auswertung: Ende ---


# --- Abfrage --------------------------------------------------------------------------------


def ssh_query(
    host: str,
    *,
    username: str,
    stored_key: str,
    port: int,
    timeout: int,
    check_host_key: HostKeyCheck,
) -> dict:
    """Führt den Sammelteil über SSH aus und liefert die Meldung als dict.

    Fehler als SshQueryError mit Grund und einer Meldung ohne Rohdaten des Servers.
    """
    output = ssh_run(
        host,
        username=username,
        stored_key=stored_key,
        port=port,
        timeout=timeout,
        check_host_key=check_host_key,
        script=COLLECTOR.decode("utf-8"),
        end_marker="\nend",
    )
    try:
        return parse_output(output, host)
    except ValueError as exc:
        raise SshQueryError("query", str(exc)) from exc

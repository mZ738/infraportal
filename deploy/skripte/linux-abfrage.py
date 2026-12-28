#!/usr/bin/env python3
"""Fragt Linux-Server (Debian, Red-Hat-Familie) per SSH ab und sendet die Daten an das Portal.

Gegenstück zu system-abfrage.ps1 für Linux (seit Portal 2.16.0). Läuft auf einem
Verwaltungsrechner mit Python 3.8 oder neuer (Windows oder Linux) und dem OpenSSH-Client; auf
den Servern genügt die Grundinstallation. Je Server startet es über SSH den Sammelteil
linux-abfrage.sh (aus demselben Ordner) mit "sh -s", liest dessen Zeilen und baut daraus eine
Meldung im Format der Anwendung "Server / Systeme" (docs/systeme.md). Auf den Servern ändert es
nichts.

Ergebnis im Ausgabeordner:

    systeme.csv      eine Zeile je Server
    software.csv     eine Zeile je Server und Paket
    fehler.csv       Server, die nicht abgefragt werden konnten, mit Grund
    sendefehler.csv  nur mit --portal-url: Datensätze, die das Portal nicht angenommen hat
    json/<name>.json je Server eine Meldung

Serverliste: eine Textdatei, ein Server je Zeile, optional als benutzer@server oder mit
:port. Leere Zeilen und Zeilen, die mit # beginnen, zählen nicht. "localhost" fragt den eigenen
Rechner ohne SSH ab.

SSH: Anmeldung nur mit Schlüssel (BatchMode, kein Passwort). Unbekannte Hostschlüssel lehnt SSH
ab, außer mit --accept-new-hostkeys. --sudo startet den Sammelteil mit "sudo -n"; nötig ist das
nicht.

Rechte: Der Sammelteil braucht kein root und kein sudo. Gemessen an Debian 12 und
13, RHEL 8.10 und 9.9, Rocky Linux 9.9 und AlmaLinux 9.9: Ein Konto ohne besondere Rechte liest
dieselben Werte wie root (Pakete, Dienste samt Zustand, Datenträger, Adressen, Neustart
ausstehend). Es braucht nur eine Shell (/bin/sh) und die Anmeldung per Schlüssel.

Konto auf jedem Linux-Server anlegen (Debian und Red-Hat-Familie gleich), als root:

    useradd --create-home --shell /bin/sh --comment "Abfrage Infrastruktur-Portal" inventar
    install -d -m 700 -o inventar -g inventar /home/inventar/.ssh
    # Öffentlichen Schlüssel eintragen. restrict sperrt Weiterleitungen und Terminal,
    # from= erlaubt die Anmeldung nur vom Verwaltungsrechner (bzw. vom Portal).
    echo 'restrict,from="192.0.2.10" ssh-ed25519 AAAA... inventar@verwaltung' \
        > /home/inventar/.ssh/authorized_keys
    chown inventar:inventar /home/inventar/.ssh/authorized_keys
    chmod 600 /home/inventar/.ssh/authorized_keys

Das Konto hat kein Passwort (useradd setzt keines), eine Anmeldung mit Passwort ist also nicht
möglich. Das Heimverzeichnis unter /home bekommt auf RHEL mit SELinux nach der
Standardrichtlinie den passenden Kontext; unter /var/lib liest sshd die authorized_keys dann
nicht (nicht gemessen). Begrenzt sshd die Konten (AllowUsers oder AllowGroups in
/etc/ssh/sshd_config), dort inventar ergänzen.

Schlüssel auf dem Verwaltungsrechner (ohne Passphrase, weil das Skript ohne Rückfrage läuft;
sonst über ssh-agent):

    ssh-keygen -t ed25519 -f ~/.ssh/inventar -N "" -C inventar@verwaltung

Für die Abfrage durch das Portal erzeugt das Portal einen eigenen Schlüssel (Verwaltung →
Anbindungen, „Linux: Schlüssel des Portals“); dessen öffentlichen Teil statt des obigen
eintragen, mit der Adresse des Portals in from=.

Beispiele:

    python3 linux-abfrage.py --server-file server.txt
    python3 linux-abfrage.py --server-file server.txt --user inventar --identity ~/.ssh/inventar
    python3 linux-abfrage.py --server-file server.txt --portal-url https://portal.firma.example \\
        --token-file token.txt

Exit: 0 alles abgefragt (und gesendet), 2 mindestens ein Server fehlt oder wurde nicht
angenommen, 1 Aufruf falsch.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

COLLECTOR = Path(__file__).with_name("linux-abfrage.sh")
LOCAL_NAMES = ("localhost", ".")

# --- Auswertung: Anfang (wörtlich aus src/infraportal/systems/linux.py) ---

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


def ssh_command(server: str, args: argparse.Namespace) -> list[str]:
    target, _, port = server.partition(":") if server.count(":") == 1 else (server, "", "")
    if "@" not in target and args.user:
        target = f"{args.user}@{target}"
    command = [args.ssh, "-o", "BatchMode=yes", "-o", f"ConnectTimeout={args.connect_timeout}"]
    command += [
        "-o",
        "StrictHostKeyChecking=" + ("accept-new" if args.accept_new_hostkeys else "yes"),
    ]
    if args.identity:
        command += ["-i", args.identity, "-o", "IdentitiesOnly=yes"]
    if port or args.port:
        command += ["-p", port or str(args.port)]
    command += [target, ("sudo -n sh -s" if args.sudo else "sh -s")]
    return command


def query(server: str, args: argparse.Namespace, collector: bytes) -> dict:
    if server.lower() in LOCAL_NAMES:
        command = ["sudo", "-n", "sh", "-s"] if args.sudo else ["sh", "-s"]
    else:
        command = ssh_command(server, args)
    try:
        # Befehl aus festen Teilen und der Serverliste des Admins, ohne Shell.
        done = subprocess.run(  # noqa: S603
            command, input=collector, capture_output=True, timeout=args.timeout, check=False
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"keine Antwort in {args.timeout} s") from None
    except OSError as exc:
        raise RuntimeError(f"nicht gestartet ({type(exc).__name__})") from None
    output = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0 and "\nend" not in output:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        text = reason[-1] if reason else f"Exit {done.returncode}"
        raise RuntimeError(text[:240])
    return parse_output(output, server)


def http_failure(exc: urllib.error.HTTPError) -> str:
    """„HTTP 401 (token_expired)“: Status und, seit Portal 4.0.0, die Kennung ``code`` aus der
    Fehlerantwort (RFC 9457). Nur eine Kennung aus Kleinbuchstaben und _, nie ein anderer Teil
    der Antwort: Das Token steht in der Anfrage."""
    code = ""
    try:
        if exc.fp is not None:
            parsed = json.loads(exc.read(4096).decode("utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("code"), str):
                code = parsed["code"]
    except (OSError, ValueError):
        code = ""
    if re.fullmatch(r"[a-z][a-z_]{0,39}", code):
        return f"HTTP {exc.code} ({code})"
    return f"HTTP {exc.code}"


def send(record: dict, url: str, token: str, context: ssl.SSLContext) -> str:
    """Sendet eine Meldung; liefert "" oder den Grund. Nie die Antwort oder die Ausnahme selbst:
    Das Token steht in der Anfrage."""
    body = json.dumps(record, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        # Nur https:// (main prüft die Adresse); im Test auch http auf localhost.
        with urllib.request.urlopen(request, timeout=60, context=context) as response:  # noqa: S310
            response.read()
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            return http_failure(exc)
    except Exception as exc:
        return f"nicht gesendet ({type(exc).__name__})"
    return ""


# --- Heartbeat-Lauf (seit Portal 3.10.0) ------------------------------------------------------

HEARTBEAT_TIMEOUT = 5.0
HTTP_TIMEOUT = 10.0
HTTP_MAX_BYTES = 1024 * 1024


def status_matches(status: int, codes: str) -> bool:
    """Erwarteter Statuscode? ``codes`` wie „200,401“ oder „2xx,301“; leer heißt 2xx."""
    wanted = [code.strip().lower() for code in (codes or "").split(",") if code.strip()]
    for code in wanted or ["2xx"]:
        if code.endswith("xx") and code[:1].isdigit():
            if status // 100 == int(code[0]):
                return True
        elif code.isdigit() and int(code) == status:
            return True
    return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Weiterleitung nicht folgen: Die 3xx-Antwort selbst zählt (seit Portal 3.64.0)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_get(url: str, follow: bool, verify: bool) -> tuple[int, bytes]:
    """GET mit Status und Antworttext (höchstens HTTP_MAX_BYTES), auch bei Status 4xx/5xx."""
    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    handlers: list[urllib.request.BaseHandler] = [urllib.request.HTTPSHandler(context=context)]
    if not follow:
        handlers.append(_NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, method="GET")  # noqa: S310
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT) as response:
            return response.status, response.read(HTTP_MAX_BYTES)
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read(HTTP_MAX_BYTES) if exc.fp is not None else b""


def split_target(target: str) -> tuple[str, int]:
    host, _, port = target.rpartition(":")
    return host.strip("[]"), int(port)


def probe(job: dict, ping: str) -> tuple[bool, float]:
    """Eine Prüfung ausführen: (erfolgreich, Sekunden).

    Wirft nie; ein Fehler ist „nicht erreichbar“.
    """
    started = time.monotonic()
    ok = False
    try:
        if job["kind"] == "tcp":
            host, port = split_target(job["target"])
            with socket.create_connection((host, port), timeout=HEARTBEAT_TIMEOUT):
                ok = True
        elif job["kind"] == "icmp":
            done = subprocess.run(  # noqa: S603 - fester Aufruf, Ziel aus dem Portal
                [ping, "-n", "-c", "1", "-W", "4", job["target"]],
                capture_output=True,
                timeout=HEARTBEAT_TIMEOUT + 2,
                check=False,
            )
            ok = done.returncode == 0
        elif job["kind"] == "http":
            # Seit Portal 3.64.0: Statuscodes, Text, der fehlen muss, Weiterleitung, Zertifikat.
            # Ein älteres Portal schickt die Felder nicht; dann gilt das Verhalten von vorher.
            status, body = http_get(
                job["target"],
                job.get("follow_redirects", True) is not False,
                job.get("verify_tls", True) is not False,
            )
            ok = status_matches(status, job.get("status_codes") or "")
            text = body.decode("utf-8", "replace")
            if ok and job.get("keyword"):
                ok = job["keyword"] in text
            if ok and job.get("absent"):
                ok = job["absent"] not in text
    except Exception:
        ok = False
    return ok, round(time.monotonic() - started, 3)


def call_portal(url: str, token: str, context: ssl.SSLContext, body: dict | None = None):
    """GET oder POST an das Portal; liefert (Daten, "") oder (None, Grund ohne Wortlaut)."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30, context=context) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8")), ""
    except urllib.error.HTTPError as exc:
        with exc:  # schließt die Fehlerantwort (Python 3.14+ warnt sonst)
            return None, http_failure(exc)
    except Exception as exc:
        return None, f"nicht erreichbar ({type(exc).__name__})"


def fallback(out: Path, reason: str) -> None:
    """Rückfall, wenn das Portal nicht antwortet: Datei im Ausgabeordner und Systemprotokoll.

    Wer den Zulieferer überwacht, sieht es am Ergebnis 3 des Laufs, an der Datei oder im Syslog.
    """
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    (out / "heartbeat-fehler.txt").write_text(f"{stamp} {reason}\n", encoding="utf-8")
    try:
        import syslog

        syslog.openlog("infraportal-heartbeat")
        syslog.syslog(syslog.LOG_ERR, f"Heartbeat-Lauf: Portal {reason}")
    except Exception:  # noqa: S110 - unter Windows gibt es kein syslog
        pass


def heartbeat(args: argparse.Namespace, token: str) -> int:
    """Prüfaufträge holen, prüfen, Ergebnisse melden. 0 = gemeldet, 3 = Portal nicht erreicht."""
    context = ssl.create_default_context(cafile=args.ca_file)
    base = args.portal_url.rstrip("/")
    name = (args.collector or socket.getfqdn()).strip().lower()
    out = args.output_directory
    jobs, problem = call_portal(
        f"{base}/api/v1/systems/checks?collector={urllib.parse.quote(name)}", token, context
    )
    if jobs is None:
        fallback(out, f"Prüfaufträge: {problem}")
        print(f"Prüfaufträge nicht geholt: {problem}")
        return 3
    todo = [(item["server"], job) for item in jobs.get("servers", []) for job in item["jobs"]]
    ping = shutil.which(args.ping) or args.ping
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as pool:
        futures = {pool.submit(probe, job, ping): (server, job) for server, job in todo}
        for future in concurrent.futures.as_completed(futures):
            server, job = futures[future]
            ok, seconds = future.result()
            results.append(
                {
                    "server": server,
                    "check": job["check"],
                    "probe": job["probe"],
                    "success": ok,
                    "duration_seconds": seconds,
                }
            )
    answer, problem = call_portal(
        f"{base}/api/v1/systems/heartbeat", token, context, {"collector": name, "results": results}
    )
    failed = sum(1 for item in results if not item["success"])
    print(f"Zulieferer: {name}")
    print(f"Geprüft: {len(results)}, davon nicht erreichbar: {failed}")
    if answer is None:
        fallback(out, f"Ergebnisse: {problem}")
        print(f"Ergebnisse nicht gemeldet: {problem}")
        return 3
    marker = out / "heartbeat-fehler.txt"
    if marker.exists():
        marker.unlink()
    print(f"Gemeldet: {answer.get('stored', 0)}, unbekannte Server: {answer.get('unknown', 0)}")
    return 0


def read_servers(path: Path) -> list[str]:
    servers = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in servers:
            servers.append(line)
    return servers


def write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server-file", type=Path)
    parser.add_argument("--output-directory", default=Path("linux-abfrage"), type=Path)
    parser.add_argument("--user", help="Konto für SSH, wenn die Serverliste keines nennt")
    parser.add_argument("--identity", help="privater Schlüssel für SSH")
    parser.add_argument("--port", type=int, help="Port für SSH (Vorgabe des SSH-Clients: 22)")
    parser.add_argument("--sudo", action="store_true", help='Sammelteil mit "sudo -n" starten')
    parser.add_argument("--accept-new-hostkeys", action="store_true")
    parser.add_argument("--parallel", type=int, default=8, choices=range(1, 65), metavar="1-64")
    parser.add_argument("--timeout", type=int, default=120, help="Sekunden je Server")
    parser.add_argument("--connect-timeout", type=int, default=15)
    parser.add_argument("--ssh", default="ssh", help="SSH-Client, Vorgabe: ssh aus dem PATH")
    parser.add_argument(
        "--portal-url", help="Adresse des Portals, z. B. https://portal.firma.example"
    )
    parser.add_argument("--token-file", type=Path, help="Datei mit dem API-Token, sonst nichts")
    parser.add_argument("--ca-file", help="Zertifikat der eigenen CA für HTTPS zum Portal")
    parser.add_argument(
        "--state",
        action="store_true",
        help="kurzer Lauf (seit 3.2.0): sendet an /api/v1/systems/state; das Portal übernimmt "
        "daraus nur Neustart, Laufwerke und Dienste und lässt das Inventar stehen",
    )
    parser.add_argument(
        "--heartbeat",
        action="store_true",
        help="Heartbeat-Lauf (seit 3.10.0): holt die Prüfaufträge der Server auf „extern“ vom "
        "Portal, prüft Erreichbarkeit (Port, HTTP, Ping) und meldet die Ergebnisse; braucht "
        "--portal-url und --token-file, keine Serverliste. Als geplante Aufgabe jede Minute",
    )
    parser.add_argument(
        "--collector",
        help="Name dieses Rechners gegenüber dem Portal (Vorgabe: der eigene FQDN)",
    )
    parser.add_argument("--ping", default="ping", help="Ping-Programm, Vorgabe: ping aus dem PATH")
    args = parser.parse_args(argv)

    if args.portal_url and not args.token_file:
        parser.error("--portal-url braucht --token-file")
    if args.portal_url and not args.portal_url.startswith("https://"):
        parser.error("--portal-url muss mit https:// beginnen: Das Token geht in jeder Anfrage mit")
    if args.heartbeat:
        if not args.portal_url:
            parser.error("--heartbeat braucht --portal-url und --token-file")
        token = args.token_file.read_text(encoding="utf-8-sig").strip()
        if not token or any(c.isspace() for c in token):
            parser.error(f"Die Token-Datei darf nur das Token enthalten: {args.token_file}")
        return heartbeat(args, token)
    if args.server_file is None:
        parser.error("--server-file fehlt")
    if not args.server_file.is_file():
        parser.error(f"Serverliste nicht gefunden: {args.server_file}")
    if not COLLECTOR.is_file():
        parser.error(f"Sammelteil fehlt neben dem Skript: {COLLECTOR.name}")
    servers = read_servers(args.server_file)
    if not servers:
        parser.error(f"Die Serverliste enthält keinen Server: {args.server_file}")
    if any(s.lower() not in LOCAL_NAMES for s in servers) and shutil.which(args.ssh) is None:
        parser.error(f"SSH-Client nicht gefunden: {args.ssh}")
    token = ""
    if args.token_file:
        token = args.token_file.read_text(encoding="utf-8-sig").strip()
        if not token or any(c.isspace() for c in token):
            parser.error(f"Die Token-Datei darf nur das Token enthalten: {args.token_file}")

    # Der Sammelteil geht mit Unix-Zeilenenden auf den Server, auch von Windows aus.
    collector = COLLECTOR.read_bytes().replace(b"\r\n", b"\n")
    out = args.output_directory
    (out / "json").mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}
    failures: list[tuple[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as pool:
        futures = {pool.submit(query, server, args, collector): server for server in servers}
        for future in concurrent.futures.as_completed(futures):
            server = futures[future]
            try:
                results[server] = future.result()
            except Exception as exc:
                failures.append((server, str(exc) or type(exc).__name__))

    system_rows, software_rows = [], []
    # Seit 3.10.0: Die Meldung nennt den Rechner, der sie schickt (Zulieferer).
    sender = (args.collector or socket.getfqdn()).strip().lower()
    for _server, record in sorted(results.items()):
        record["collector"] = sender
        file_name = re.sub(r"[^A-Za-z0-9._-]", "_", record["name"]) + ".json"
        (out / "json" / file_name).write_text(
            json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        os_info, hw = record["os"], record["hardware"]
        system_rows.append(
            [
                record["name"],
                record["fqdn"],
                os_info["name"],
                ", ".join(
                    f"{a['ip']}/{a['prefix']}" if a["prefix"] else a["ip"]
                    for a in record["addresses"]
                ),
                os_info["build"],
                {True: "ja", False: "nein"}.get(os_info["reboot_pending"], ""),
                hw["cpu"],
                hw["logical"],
                round(int(hw["memory"]) / 1024**3, 1) if hw["memory"] else "",
                ", ".join(
                    "{} {:.0f}/{:.0f} GB frei".format(
                        d["name"], int(d["free"]) / 1024**3, int(d["size"]) / 1024**3
                    )
                    for d in record["disks"]
                ),
                sum(1 for s in record["services"] if s["status"] == "Failed"),
                ", ".join(record["missing"]),
                os_info["last_boot"],
                os_info["last_update"],
                len(record["software"]),
            ]
        )
        software_rows += [
            [record["name"], p["name"], p["version"], p["publisher"], p["installed"]]
            for p in record["software"]
        ]
    write_csv(
        out / "systeme.csv",
        [
            "Server",
            "FQDN",
            "Betriebssystem",
            "Adressen",
            "Kernel",
            "NeustartAusstehend",
            "Prozessor",
            "LogischeCPUs",
            "ArbeitsspeicherGB",
            "Laufwerke",
            "DiensteFehlgeschlagen",
            "Fehlt",
            "LetzterNeustart",
            "LetzteAenderung",
            "Pakete",
        ],
        system_rows,
    )
    write_csv(
        out / "software.csv",
        ["Server", "Paket", "Version", "Hersteller", "Installiert"],
        software_rows,
    )
    write_csv(out / "fehler.csv", ["Server", "Grund"], [list(f) for f in sorted(failures)])

    print(f"Server in der Liste: {len(servers)}")
    print(f"Abgefragt:           {len(results)}")
    print(f"Nicht abgefragt:     {len(failures)}")
    for server, reason in sorted(failures):
        print(f"  {server}: {reason}")

    send_failures: list[tuple[str, str]] = []
    if args.portal_url:
        context = ssl.create_default_context(cafile=args.ca_file)
        # Der Sammelteil ist für beide Läufe derselbe (er ist leicht); der kurze Lauf
        # unterscheidet sich nur im Endpunkt.
        endpoint = "state" if args.state else "report"
        target = args.portal_url.rstrip("/") + "/api/v1/systems/" + endpoint
        sent = 0
        for record in (results[s] for s in sorted(results)):
            reason = send(record, target, token, context)
            if reason:
                send_failures.append((record["name"], reason))
            else:
                sent += 1
        token = ""
        write_csv(out / "sendefehler.csv", ["Server", "Grund"], [list(f) for f in send_failures])
        print(f"An das Portal gesendet: {sent}")
        print(f"Nicht gesendet:         {len(send_failures)}")
        for name, reason in send_failures:
            print(f"  {name}: {reason}")
    print(f"Ergebnis: {out.resolve()}")
    return 2 if failures or send_failures else 0


if __name__ == "__main__":
    sys.exit(main())

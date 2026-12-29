"""Trägt in requirements.txt zu jeder gepinnten Version die SHA-256 aller Dateien von PyPI ein.

    python deploy/requirements_hashes.py            # requirements.txt neu schreiben
    python deploy/requirements_hashes.py --check    # nur prüfen, Exit 1 bei Abweichung

Mit Prüfsummen installiert pip nur, was dazu passt (``--require-hashes`` im Dockerfile und im
Windows-Paket, seit 2.10.0): Eine ausgetauschte Datei auf dem Index oder einem Spiegel fällt beim
Bau auf, nicht erst im Betrieb. Eingetragen werden alle Dateien der Version (Wheels aller
Plattformen und das Quellpaket), wie es ``pip-compile --generate-hashes`` tut.

Nach jeder geänderten Version einmal laufen lassen, auch nach einem Update von Renovate: Renovate
ändert nur die Versionszeile, nicht die Prüfsummen (bis 3.39.2 stand hier das Gegenteil;
sonst scheitert ``pip install --require-hashes``).

Seit 3.58.0 pflegt das Skript zwei Dateien: requirements.txt (Laufzeit) und
deploy/handbuch/requirements.txt (Werkzeuge, die beim Paketbau das Betriebshandbuch erzeugen und
nicht ausgeliefert werden).

Dazu kommt deploy/texterkennung/requirements.txt: die Bibliothek der Texterkennung
(Dokumentation). Sie steht nicht in requirements.txt, weil sie im Windows-Paket in einem eigenen
Ordner liegt, den install.ps1 mit -SkipOcr weglässt und entfernt; das Portal läuft ohne sie.

Je eine Datei in deploy/ci/ hat ein Werkzeug, das nur die CI installiert (actionlint, coverage,
zizmor).
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "requirements.txt"
PIN = re.compile(r"^(?P<name>[A-Za-z0-9._-]+)==(?P<version>[^\s;\\]+)(?P<marker>\s*;[^\\]*)?")
HEADER = (
    "# Exakte Laufzeit-Abhängigkeiten mit Prüfsummen. Versionen: pip install . && pip freeze\n"
    "# --exclude infraportal; Prüfsummen: python deploy/requirements_hashes.py\n"
)
BUILD_FILE = Path(__file__).resolve().parent / "handbuch" / "requirements.txt"
BUILD_HEADER = (
    "# Werkzeuge für den Bau des Betriebshandbuchs (deploy/handbuch.py), mit Prüfsummen. Nur beim\n"
    "# Paketbau installiert, nicht ausgeliefert. Prüfsummen: python deploy/requirements_hashes.py\n"
)
OCR_FILE = Path(__file__).resolve().parent / "texterkennung" / "requirements.txt"
OCR_HEADER = (
    "# Bibliothek der Texterkennung (Anwendung Dokumentation), mit Prüfsummen. Abwählbar: im\n"
    "# Windows-Paket ein eigener Ordner (install.ps1 -SkipOcr), das Portal läuft ohne sie.\n"
    "# Prüfsummen: python deploy/requirements_hashes.py\n"
)
CI_HEADER = (
    "# Werkzeug für die CI, mit Prüfsummen; nicht ausgeliefert. Prüfsummen:\n"
    "# python deploy/requirements_hashes.py\n"
)
CI_FILES = tuple(
    Path(__file__).resolve().parent / "ci" / f"requirements-{tool}.txt"
    for tool in ("actionlint", "coverage", "zizmor")
)
FILES = (
    (FILE, HEADER),
    (BUILD_FILE, BUILD_HEADER),
    (OCR_FILE, OCR_HEADER),
    *((file, CI_HEADER) for file in CI_FILES),
)


def hashes(name: str, version: str) -> list[str]:
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    with urllib.request.urlopen(url, timeout=30) as response:
        files = json.load(response)["urls"]
    found = sorted({entry["digests"]["sha256"] for entry in files if not entry.get("yanked")})
    if not found:
        raise SystemExit(f"Keine Dateien für {name}=={version} auf PyPI")
    return found


def pins(text: str) -> list[tuple[str, str, str]]:
    result = []
    for line in text.splitlines():
        match = PIN.match(line.strip())
        if match:
            marker = (match.group("marker") or "").strip()
            result.append((match.group("name"), match.group("version"), marker))
    return result


def render(entries: list[tuple[str, str, str]], header: str = HEADER) -> str:
    lines = [header.rstrip("\n")]
    for name, version, marker in entries:
        head = f"{name}=={version}" + (f" {marker}" if marker else "")
        parts = [head, *(f"    --hash=sha256:{digest}" for digest in hashes(name, version))]
        lines.append(" \\\n".join(parts))
    return "\n".join(lines) + "\n"


def main() -> int:
    check = "--check" in sys.argv[1:]
    failed = False
    for file, header in FILES:
        label = file.relative_to(FILE.parent).as_posix()
        raw = file.read_bytes()
        crlf = b"\r\n" in raw
        current = raw.decode("utf-8").replace("\r\n", "\n")
        wanted = render(pins(current), header)
        if check:
            if current != wanted:
                print(f"{label}: Prüfsummen fehlen oder passen nicht zu den Versionen")
                failed = True
            else:
                print(f"{label}: Prüfsummen stimmen")
            continue
        # Zeilenenden der Datei bleiben, wie sie sind (das Repository hat beides).
        file.write_bytes((wanted.replace("\n", "\r\n") if crlf else wanted).encode("utf-8"))
        print(f"{len(pins(wanted))} Pakete mit Prüfsummen geschrieben: {label}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

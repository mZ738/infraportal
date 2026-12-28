"""Kennung, Jahr und Prüfsummen in deploy/sqlite.json zur dort stehenden Version nachziehen.

Renovate hebt nur ``version`` (Quelle: Tags ``version-x.y.z`` des offiziellen Spiegels
github.com/sqlite/sqlite). Den Rest liest dieses Skript aus der maschinenlesbaren Liste im
Quelltext von https://www.sqlite.org/download.html (Zeilen ``PRODUCT,Version,Pfad,Größe,SHA3``):

    python deploy/sqlite_pins.py          # prüfen, Exit 1 bei Abweichung
    python deploy/sqlite_pins.py --write  # eintragen

Die Seite führt nur die jeweils neueste Version. Steht in sqlite.json eine andere, endet das
Skript mit einer Meldung, statt etwas einzutragen.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

PIN_FILE = Path(__file__).with_name("sqlite.json")
DOWNLOAD_PAGE = "https://www.sqlite.org/download.html"
KINDS = ("amalgamation", "dll-win-x64")
_LINE = re.compile(
    r"^PRODUCT,(?P<version>\d+\.\d+\.\d+),(?P<year>\d{4})/sqlite-(?P<kind>[a-z0-9-]+)-"
    r"(?P<id>\d{7})\.zip,\d+,(?P<sha3>[0-9a-f]{64})$"
)


def pins_from_page(page: str, version: str) -> dict[str, object]:
    """Kennung, Jahr und SHA3-256 je Art für ``version`` aus dem Text der Download-Seite."""
    found: dict[str, re.Match[str]] = {}
    listed: set[str] = set()
    for line in page.splitlines():
        match = _LINE.match(line.strip())
        if match is None:
            continue
        listed.add(match["version"])
        if match["version"] == version and match["kind"] in KINDS:
            found[match["kind"]] = match
    missing = [kind for kind in KINDS if kind not in found]
    if missing:
        raise ValueError(
            f"SQLite {version} ({', '.join(missing)}) steht nicht auf der Download-Seite; "
            f"dort: {', '.join(sorted(listed)) or 'nichts gefunden'}"
        )
    ids = {match["id"] for match in found.values()}
    years = {match["year"] for match in found.values()}
    if len(ids) != 1 or len(years) != 1:
        raise ValueError("Kennung oder Jahr der beiden Dateien stimmen nicht überein")
    return {
        "version": version,
        "id": ids.pop(),
        "year": int(years.pop()),
        "sha3_256": {kind: found[kind]["sha3"] for kind in KINDS},
    }


def main(argv: list[str]) -> int:
    current = json.loads(PIN_FILE.read_text(encoding="utf-8"))
    with urllib.request.urlopen(DOWNLOAD_PAGE, timeout=30) as response:
        page = response.read().decode("utf-8", "replace")
    try:
        wanted = pins_from_page(page, current["version"])
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if wanted == current:
        print(f"SQLite {current['version']}: ok")
        return 0
    print(f"SQLite {current['version']}: Kennung, Jahr oder Prüfsummen weichen ab")
    if "--write" in argv:
        text = json.dumps(wanted, indent=2, ensure_ascii=False) + "\n"
        PIN_FILE.write_bytes(text.encode("utf-8"))  # LF, auch unter Windows
        print("eingetragen")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

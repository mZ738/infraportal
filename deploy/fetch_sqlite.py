"""Lädt die in sqlite.json festgelegte SQLite-Version von sqlite.org und prüft die Prüfsumme.

Python bringt SQLite nicht in der aktuellen Version mit: Debian liefert 3.46, das Windows-Paket von
python.org 3.50. Docker baut deshalb aus dem Quellcode, das Windows-Paket tauscht die DLL.

    python fetch_sqlite.py amalgamation <Zielordner>   # sqlite3.c, sqlite3.h
    python fetch_sqlite.py dll-win-x64 <Zielordner>    # sqlite3.dll
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

_WANTED = {"amalgamation": (".c", ".h"), "dll-win-x64": (".dll",)}


def main(kind: str, target: Path) -> int:
    pin = json.loads(Path(__file__).with_name("sqlite.json").read_text(encoding="utf-8"))
    url = f"https://www.sqlite.org/{pin['year']}/sqlite-{kind}-{pin['id']}.zip"
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    actual = hashlib.sha3_256(data).hexdigest()
    if actual != pin["sha3_256"][kind]:
        print(f"Prüfsumme von {url} stimmt nicht: {actual}", file=sys.stderr)
        return 1
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            base = Path(name).name
            if base.startswith("sqlite3") and base.endswith(_WANTED[kind]) and "ext" not in base:
                (target / base).write_bytes(archive.read(name))
                print(f"SQLite {pin['version']}: {target / base}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], Path(sys.argv[2])))

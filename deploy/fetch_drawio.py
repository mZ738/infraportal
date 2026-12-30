"""Lädt draw.io in der Version aus drawio.json und legt die nötigen Dateien ab.

Gebraucht wird nur der Editor zum Einbetten: ohne Vorlagen, Server- und Cloud-Teile, Quelltexte
und fremde Sprachen. Geprüft wird die Prüfsumme über Namen und Inhalt der ausgewählten Dateien;
das Archiv selbst packt GitHub bei jedem Abruf neu.

    python fetch_drawio.py <Zielordner>
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath


def wanted(path: str, pin: dict[str, list[str]]) -> bool:
    if any(path.startswith(prefix) for prefix in pin["skip"]):
        return False
    return path in pin["files"] or any(path.startswith(prefix) for prefix in pin["folders"])


def main(target: Path) -> int:
    pin = json.loads(Path(__file__).with_name("drawio.json").read_text(encoding="utf-8"))
    url = pin["url"].format(version=pin["version"])
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310 - feste https-Adresse aus drawio.json
        archive = io.BytesIO(response.read())
    root = f"drawio-{pin['version']}/"
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        for member in tar:
            if not member.isfile() or ".." in PurePosixPath(member.name).parts:
                continue
            name = member.name.removeprefix(root)
            path = name.removeprefix(pin["webapp"])
            if name == "LICENSE" or (path != name and wanted(path, pin)):
                handle = tar.extractfile(member)
                if handle is not None:
                    found[path] = handle.read()
    total = hashlib.sha256()
    for path in sorted(found):
        total.update(f"{path}\0{hashlib.sha256(found[path]).hexdigest()}\n".encode())
    if total.hexdigest() != pin["sha256"]:
        print(f"Prüfsumme von draw.io stimmt nicht: {total.hexdigest()}", file=sys.stderr)
        return 1
    for path, data in found.items():
        place = target / path
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)
    (target / "VERSION").write_text(pin["version"] + "\n", encoding="ascii")
    print(f"draw.io {pin['version']}: {len(found)} Dateien, {sum(map(len, found.values()))} Bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))

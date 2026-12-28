"""Lädt die in tessdata.json festgelegten Sprachdaten der Texterkennung und prüft die Prüfsumme.

Die Bibliothek tesserocr bringt Tesseract mit, aber keine Sprachdaten. Das Windows-Paket und das
Docker-Image liefern deshalb ``deu.traineddata`` aus tessdata_best mit (Apache-2.0).

    python fetch_tessdata.py <Zielordner>
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path


def main(target: Path) -> int:
    pin = json.loads(Path(__file__).with_name("tessdata.json").read_text(encoding="utf-8"))
    target.mkdir(parents=True, exist_ok=True)
    for entry in pin["files"]:
        url = pin["url"].format(version=pin["version"], file=entry["file"])
        with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - feste https-Adresse aus tessdata.json
            data = response.read()
        actual = hashlib.sha256(data).hexdigest()
        if actual != entry["sha256"]:
            print(f"Prüfsumme von {url} stimmt nicht: {actual}", file=sys.stderr)
            return 1
        (target / entry["file"]).write_bytes(data)
        print(f"tessdata_best {pin['version']}: {target / entry['file']} ({len(data)} Bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))

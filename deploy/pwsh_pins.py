"""SHA-256 in deploy/pwsh.json zur dort stehenden Version nachziehen (seit 3.64.0).

Renovate hebt nur ``version`` (Quelle: Releases von github.com/PowerShell/PowerShell, nur die
LTS-Linie 7.6, siehe renovate.json). Die Prüfsumme liest dieses Skript aus ``hashes.sha256``
des Releases; die Datei liegt dort als UTF-16 mit BOM.

    python deploy/pwsh_pins.py          # prüfen, Exit 1 bei Abweichung
    python deploy/pwsh_pins.py --write  # eintragen
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

PIN_FILE = Path(__file__).with_name("pwsh.json")
RELEASES = "https://github.com/PowerShell/PowerShell/releases/download"
KINDS = ("linux-x64",)


def decode(raw: bytes) -> str:
    """hashes.sha256 als Text; UTF-16 mit BOM, ersatzweise UTF-8."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def sums_from_list(text: str, version: str) -> dict[str, str]:
    """SHA-256 je Art aus den Zeilen ``<sha256> *powershell-<Version>-<Art>.tar.gz``."""
    found = {}
    for kind in KINDS:
        name = re.escape(f"powershell-{version}-{kind}.tar.gz")
        match = re.search(rf"^([0-9a-fA-F]{{64}})\s+\*?{name}\s*$", text, re.MULTILINE)
        if match is None:
            raise ValueError(f"powershell-{version}-{kind}.tar.gz steht nicht in hashes.sha256")
        found[kind] = match.group(1).lower()
    return found


def main(argv: list[str]) -> int:
    current = json.loads(PIN_FILE.read_text(encoding="utf-8"))
    version = current["version"]
    url = f"{RELEASES}/v{version}/hashes.sha256"
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (feste Adresse)
        text = decode(response.read())
    try:
        wanted = sums_from_list(text, version)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if wanted == current["sha256"]:
        print(f"PowerShell {version}: ok")
        return 0
    print(f"PowerShell {version}: Prüfsumme weicht ab")
    if "--write" in argv:
        current["sha256"] = wanted
        text = json.dumps(current, indent=2, ensure_ascii=False) + "\n"
        PIN_FILE.write_bytes(text.encode("utf-8"))  # LF, auch unter Windows
        print("eingetragen")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

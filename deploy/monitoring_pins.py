"""Prüfsummen in deploy/monitoring-bundle.json aus den GitHub-Releases nachziehen (seit 3.0.0).

Renovate hebt die Versionen in monitoring-bundle.json und docker-compose.yml; die SHA-256 der
Windows-Zip kann es nicht berechnen. Dieses Skript liest sie aus sha256sums.txt des Releases:

    python deploy/monitoring_pins.py          # prüfen, Exit 1 bei Abweichung
    python deploy/monitoring_pins.py --write  # Prüfsummen eintragen
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

PIN_FILE = Path(__file__).with_name("monitoring-bundle.json")


def zip_name(component: dict[str, str]) -> str:
    return f"{component['name']}-{component['version']}.windows-amd64.zip"


def download_url(component: dict[str, str]) -> str:
    """Adresse der Windows-Zip; Grafana (seit 3.38.0) liegt nicht bei den GitHub-Releases."""
    if component.get("download"):
        return component["download"].replace("{version}", component["version"])
    return (
        f"https://github.com/{component['repo']}/releases/download/"
        f"v{component['version']}/{zip_name(component)}"
    )


def release_sha256(component: dict[str, str]) -> str:
    if component.get("download"):
        # Grafana legt die Prüfsumme als eigene Datei neben den Download: nur der Hash.
        url = download_url(component) + ".sha256"
        with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - feste Adresse
            value = response.read(200).decode("ascii").split()[0].lower()
        if len(value) != 64:
            raise SystemExit(f"keine SHA-256 in {url}")
        return value
    url = (
        f"https://github.com/{component['repo']}/releases/download/"
        f"v{component['version']}/sha256sums.txt"
    )
    with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - feste Adresse
        text = response.read().decode("ascii")
    wanted = zip_name(component)
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == wanted:
            return parts[0].lower()
    raise SystemExit(f"{wanted} fehlt in {url}")


def main(argv: list[str]) -> int:
    data = json.loads(PIN_FILE.read_text(encoding="utf-8"))
    changed = False
    for component in data["components"]:
        actual = release_sha256(component)
        if actual != component["sha256"]:
            print(f"{zip_name(component)}: {component['sha256']} -> {actual}")
            component["sha256"] = actual
            changed = True
        else:
            print(f"{zip_name(component)}: ok")
    if changed and "--write" in argv:
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        PIN_FILE.write_bytes(text.encode("utf-8"))  # LF, auch unter Windows
        print("eingetragen")
        return 0
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

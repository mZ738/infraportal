"""Woher dieser Stand stammt: beim Bauen geschrieben, im Quellstand nicht vorhanden."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

_BUILD_FILE = Path(__file__).with_name("_build.json")
# Seit 3.58.0: Das Betriebshandbuch entsteht beim Paketbau (deploy/handbuch.py) und liegt neben
# dem Programm. Im Quellstand fehlt es; die Seite Info zeigt den Link dann nicht.
HANDBOOK_FILE = Path(__file__).with_name("betriebshandbuch.pdf")


@dataclass(frozen=True)
class BuildInfo:
    commit: str | None = None
    date: str | None = None


def read_build_info(path: Path = _BUILD_FILE) -> BuildInfo:
    """Fehlt die Datei oder ist sie unlesbar, sind die Angaben schlicht unbekannt."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        commit, date = data.get("commit"), data.get("date")
    except (OSError, ValueError, AttributeError):
        return BuildInfo()
    return BuildInfo(
        commit=commit[:10] if isinstance(commit, str) and commit else None,
        date=date if isinstance(date, str) and date else None,
    )


def handbook_path() -> Path | None:
    """Das mitgelieferte Betriebshandbuch, oder None, wenn dieser Stand keines enthält."""
    return HANDBOOK_FILE if HANDBOOK_FILE.is_file() else None


def asset_version() -> str:
    """Kennung für Adressen statischer Dateien (?v=...): wechselt mit Version und Build, verrät
    aber vor der Anmeldung keine Versionsnummer."""
    import hashlib

    from . import __version__

    info = read_build_info()
    raw = f"{__version__}|{info.commit or ''}|{info.date or ''}"
    return hashlib.sha256(raw.encode()).hexdigest()[:10]

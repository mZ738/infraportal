"""Einmal-Code der Ersteinrichtung: Nur wer auf den Server kommt, kann den ersten Admin anlegen.

Eine offene Einrichtungsseite gehört sonst dem, der sie zuerst findet. Der Code liegt in einer Datei
neben der Datenbank und übersteht Neustarts; nach der Einrichtung ist er weg.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

_FILE_NAME = "setup-code.txt"


def code_path(database_path: Path) -> Path:
    return database_path.parent / _FILE_NAME


def ensure_code(path: Path) -> str:
    """Der vorhandene Code oder ein neuer: 64 Bit, in Vierergruppen gut abzutippen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = secrets.token_hex(8)
    code = "-".join(raw[start : start + 4] for start in range(0, len(raw), 4))
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = path.read_text(encoding="ascii").strip()
        if existing:
            return existing
        path.unlink()
        return ensure_code(path)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(code + "\n")
    return code


def clear_code(path: Path) -> None:
    path.unlink(missing_ok=True)


def normalize_code(value: str) -> str:
    return value.strip().lower()

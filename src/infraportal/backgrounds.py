"""Hintergrundbild je Design (seit 3.53.0).

Die Verwaltung legt je Design (Hell, Grau, Dunkel) fest: kein Bild, das mitgelieferte Bild oder
ein eigenes. Jeder Benutzer wählt im Konto „Bild der Verwaltung“ (Vorgabe), „Mitgeliefertes Bild“
oder „Kein Bild“.
Das Design „Wie das System“ nimmt das Bild von Hell oder Dunkel, je nach Einstellung des Systems.

Die Seite trägt die Designs mit Bild als ``data-bg`` am ``<html>``; base.css setzt das Bild nur,
wenn das aktive Design darin steht. ``data-bg-src="bundled"`` nimmt statt des Bildes der
Verwaltung die mitgelieferte Datei. Ausgeliefert wird es über ``/-/background/<design>``.
Die mitgelieferten Bilder liegen in ``static/backgrounds`` und stammen aus
``deploy/skripte/hintergruende.py``. Hochgeladene Bilder liegen in der Datenbank.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .db import Database, from_db_timestamp, to_db_timestamp, utc_now

BACKGROUND_THEMES: dict[str, str] = {"light": "Hell", "grey": "Grau", "dark": "Dunkel"}
"""Designs mit eigenem Bild, in der Reihenfolge der Seite. „Wie das System“ hat keins."""

SOURCE_NONE = "none"
SOURCE_BUNDLED = "bundled"
SOURCE_CUSTOM = "custom"
SOURCES: dict[str, str] = {
    SOURCE_NONE: "Kein Bild",
    SOURCE_BUNDLED: "Mitgeliefertes Bild",
    SOURCE_CUSTOM: "Eigenes Bild",
}

USER_ADMIN = ""
USER_BUNDLED = "bundled"
USER_NONE = "none"
USER_CHOICES: dict[str, str] = {
    USER_ADMIN: "Bild der Verwaltung",
    USER_BUNDLED: "Mitgeliefertes Bild",
    USER_NONE: "Kein Bild",
}
"""Wahl im Konto, gilt im jeweils aktiven Design. Leer (Vorgabe) = das Bild, das die Verwaltung
für das Design festgelegt hat (auch keins); bundled = immer das mitgelieferte Bild."""

MAX_BACKGROUND_BYTES = 5 * 1024 * 1024
BUNDLED_DIR = Path(__file__).resolve().parent / "static" / "backgrounds"

MEDIA_TYPES: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "svg": "image/svg+xml",
}


def image_kind(data: bytes) -> str | None:
    """Art eines hochgeladenen Bildes nach seinem Inhalt: png, jpg, webp oder None.

    SVG nimmt das Portal zum Hochladen nicht an: Eine SVG-Datei kann Skript enthalten, das beim
    direkten Aufruf der Adresse liefe. Die mitgelieferten SVG-Bilder sind eigene Dateien.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@dataclass(frozen=True)
class Background:
    """Festlegung der Verwaltung für ein Design."""

    theme: str
    source: str
    kind: str = ""
    size: int = 0
    updated_at: str = ""
    updated_by: str = ""


@dataclass(frozen=True)
class BackgroundImage:
    data: bytes
    media_type: str
    etag: str


class BackgroundStore:
    def __init__(self, database: Database, bundled_dir: Path = BUNDLED_DIR) -> None:
        self._db = database
        self._bundled_dir = bundled_dir

    def overview(self) -> dict[str, Background]:
        """Je Design die Festlegung; fehlt eine Zeile, gilt „Kein Bild“."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT theme, source, kind, length(data) AS size, updated_at, updated_by"
                " FROM backgrounds"
            ).fetchall()
        found = {
            row["theme"]: Background(
                theme=row["theme"],
                source=row["source"],
                kind=row["kind"],
                size=row["size"] or 0,
                updated_at=row["updated_at"],
                updated_by=row["updated_by"],
            )
            for row in rows
            if row["theme"] in BACKGROUND_THEMES
        }
        return {
            theme: found.get(theme, Background(theme, SOURCE_NONE)) for theme in BACKGROUND_THEMES
        }

    def themes(self) -> str:
        """Die Designs mit Bild, durch Leerzeichen getrennt (Wert von ``data-bg``)."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT theme FROM backgrounds").fetchall()
        present = {row["theme"] for row in rows}
        return " ".join(theme for theme in BACKGROUND_THEMES if theme in present)

    def image(self, theme: str) -> BackgroundImage | None:
        """Das Bild eines Designs; None ohne Festlegung oder wenn die Datei fehlt."""
        if theme not in BACKGROUND_THEMES:
            return None
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT source, kind, data, updated_at FROM backgrounds WHERE theme = ?", (theme,)
            ).fetchone()
        if row is None:
            return None
        if row["source"] == SOURCE_CUSTOM:
            data, kind = bytes(row["data"] or b""), row["kind"]
        else:
            path = self._bundled_dir / f"{theme}.svg"
            if not path.is_file():
                return None
            data, kind = path.read_bytes(), "svg"
        if not data or kind not in MEDIA_TYPES:
            return None
        digest = hashlib.sha256(data).hexdigest()[:20]
        return BackgroundImage(data, MEDIA_TYPES[kind], f'"{digest}"')

    def set_none(self, theme: str) -> None:
        self._check(theme)
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM backgrounds WHERE theme = ?", (theme,))

    def set_bundled(self, theme: str, actor: str) -> None:
        self._check(theme)
        self._store(theme, SOURCE_BUNDLED, None, "", actor)

    def set_custom(self, theme: str, data: bytes, actor: str) -> None:
        """Eigenes Bild; ValueError bei unbekannter Art oder zu großer Datei."""
        self._check(theme)
        if len(data) > MAX_BACKGROUND_BYTES:
            raise ValueError("Das Bild ist größer als 5 MB")
        kind = image_kind(data)
        if kind is None:
            raise ValueError("Nur PNG, JPEG oder WebP")
        self._store(theme, SOURCE_CUSTOM, data, kind, actor)

    @staticmethod
    def _check(theme: str) -> None:
        if theme not in BACKGROUND_THEMES:
            raise ValueError("Unbekanntes Design")

    def _store(self, theme: str, source: str, data: bytes | None, kind: str, actor: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO backgrounds (theme, source, data, kind, updated_at,"
                " updated_by) VALUES (?, ?, ?, ?, ?, ?)",
                (theme, source, data, kind, to_db_timestamp(utc_now()), actor),
            )


def updated_label(background: Background, name: Callable[[str], str] = str) -> str:
    """„10.12.2026 von Muster, Kim“ für die Seite der Verwaltung; leer ohne Festlegung.
    ``name`` macht aus dem gespeicherten Benutzernamen den Anzeigenamen (people.py)."""
    if not background.updated_at:
        return ""
    when = from_db_timestamp(background.updated_at).strftime("%d.%m.%Y")
    return f"{when} von {name(background.updated_by)}" if background.updated_by else when

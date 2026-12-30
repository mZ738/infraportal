"""draw.io als Zeichenprogramm im Browser, für die Anwendung Dokumentation.

Das Portal liefert die Dateien selbst aus, ohne Anmeldung wie seine übrigen statischen Dateien:
Der Rahmen schickt keine Sitzung mit. Ohne die Dateien gibt es den Knopf „Zeichnung“ nicht. Eine
Zeichnung ist ein PNG, in dem draw.io seine bearbeitbare Fassung mitspeichert (Textfeld
``mxfile``): überall ein gewöhnliches Bild, im Editor wieder zu öffnen.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import override
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

FOLDER = "drawio"
VERSION_FILE = "VERSION"
DRAWING_SUFFIX = ".drawio.png"
_PNG = b"\x89PNG\r\n\x1a\n"
_FIELD = b"mxfile\x00"

DRAWIO_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' data: blob:; "
    "form-action 'none'; frame-ancestors 'self'; base-uri 'none'; "
    "sandbox allow-scripts allow-modals allow-downloads"
)
"""Nur für die Dateien von draw.io. ``sandbox`` ohne ``allow-same-origin`` gibt dem Rahmen eine
eigene, leere Herkunft: kein Zugriff auf Seite, Sitzung und Speicher des Portals. draw.io setzt
Stile im Element (``unsafe-inline`` nur für Stile); Skripttext in der Seite bleibt gesperrt."""

DRAWIO_HEADERS = {
    "Content-Security-Policy": DRAWIO_CSP,
    "X-Frame-Options": "SAMEORIGIN",
    # Der Rahmen hat eine fremde Herkunft; ohne diese beiden lädt er seine eigenen Dateien nicht.
    # Es sind die öffentlichen Dateien von draw.io, keine Daten des Portals.
    "Cross-Origin-Resource-Policy": "cross-origin",
    "Access-Control-Allow-Origin": "*",
}


@dataclass(frozen=True)
class Drawio:
    folder: Path
    version: str

    @property
    def path(self) -> str:
        return f"/-/static/drawio/{self.version}"

    @property
    def page(self) -> str:
        return f"{self.path}/index.html"


class _Files(StaticFiles):
    """Die Dateien mit ihren eigenen Headern. Die Adresse trägt die Version, der Browser darf
    sie deshalb behalten."""

    @override
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.update(DRAWIO_HEADERS)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def mount(app: FastAPI) -> None:
    """Hängt draw.io ein, wenn es mitgeliefert ist; vor dem Einhängen von ``/-/static``."""
    drawio = find_drawio()
    if drawio is not None:
        app.mount(drawio.path, _Files(directory=drawio.folder), name="drawio")


def find_drawio() -> Drawio | None:
    """Der mitgelieferte Ordner: neben ``site-packages`` (Windows-Paket) oder aus
    ``DRAWIO_DIR`` (Docker-Image)."""
    folders = [Path(__file__).resolve().parents[2] / FOLDER]
    configured = os.environ.get("DRAWIO_DIR", "").strip()
    if configured:
        folders.insert(0, Path(configured))
    for folder in folders:
        try:
            version = (folder / VERSION_FILE).read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if version.replace(".", "").isdigit() and (folder / "index.html").is_file():
            return Drawio(folder, version)
    return None


def drawing_source(data: bytes) -> str:
    """Die eingebettete Zeichnung (XML) eines PNG: das Textfeld ``mxfile``; leer ohne eines."""
    if not data.startswith(_PNG):
        return ""
    at = len(_PNG)
    while at + 8 <= len(data):
        size = int.from_bytes(data[at : at + 4], "big")
        if data[at + 4 : at + 8] == b"IEND":
            return ""
        if data[at + 4 : at + 8] == b"tEXt" and data[at + 8 : at + 8 + len(_FIELD)] == _FIELD:
            value = data[at + 8 + len(_FIELD) : at + 8 + size]
            return unquote(value.decode("latin-1"))
        at += 12 + size
    return ""


def is_drawing(data: bytes) -> bool:
    return bool(drawing_source(data))

"""Dokumentation: Texterkennung aus Fotos mit Tesseract (seit 3.52.0, Stufe C).

Zwei Wege, in dieser Reihenfolge:

1. Die Bibliothek ``tesserocr`` (bringt Tesseract mit). Sie ist keine Pflicht-Abhängigkeit: Im
   Windows-Paket liegt sie in einem eigenen Ordner, den ``install.ps1 -SkipOcr`` weglässt. Das
   Portal lädt sie deshalb erst hier und läuft ohne sie.
2. Das Programm ``tesseract``, wenn es auf dem Server installiert ist: je Bild ein Aufruf
   (``tesseract <Bild> stdout -l deu``).

Sind beide da, liest das Programm die Bilder, die die Bibliothek nicht öffnen kann (im
Docker-Image GIF). Fehlt beides, bleibt die Funktion aus. Der Text liegt in der Tabelle
``doc_images``. Die Erkennung läuft auf dem Server des Portals; kein Bild verlässt ihn.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from types import ModuleType

from ..db import Database, from_db_timestamp, to_db_timestamp
from .extract import MAX_TEXT_CHARS, fold
from .repository import snippet_of

PROGRAM = "tesseract"
LIBRARY = "tesserocr"
DEFAULT_LANGUAGES = "deu"
MAX_IMAGE_BYTES = 25 * 1024 * 1024
TIMEOUT_SECONDS = 90
_LANGUAGES = re.compile(r"[A-Za-z_]{3,20}(\+[A-Za-z_]{3,20}){0,4}")
_BLANK_LINES = re.compile(r"\n{3,}")
UNREADABLE = "Texterkennung fehlgeschlagen (Bild nicht lesbar)"
_LIBRARY_TURN = threading.Lock()
"""Die Bibliothek erkennt ein Bild nach dem anderen: Der stündliche Lauf und ein Klick auf
„Text jetzt erkennen“ laufen in verschiedenen Threads."""


def check_languages(raw: str) -> str:
    """Sprachen wie ``deu`` oder ``deu+eng``; wirft ValueError bei anderer Form."""
    value = raw.strip() or DEFAULT_LANGUAGES
    if _LANGUAGES.fullmatch(value) is None:
        raise ValueError("Sprachen wie deu oder deu+eng")
    return value


@dataclass(frozen=True)
class Engine:
    """Das Programm Tesseract."""

    command: tuple[str, ...]
    """Das Programm, davor bei Bedarf ein Interpreter (nur in Tests)."""
    languages: str = DEFAULT_LANGUAGES


@dataclass(frozen=True)
class Library:
    """Die Bibliothek tesserocr mit dem Ordner ihrer Sprachdaten."""

    tessdata: Path
    languages: str = DEFAULT_LANGUAGES
    version: str = ""
    """Version der Bibliothek und des enthaltenen Tesseract, für die Anzeige."""
    fallback: Engine | None = None
    """Das Programm, wenn es auch da ist: Es liest die Bilder, die die Bibliothek nicht öffnen
    kann."""


Way = Library | Engine
"""Womit erkannt wird: die Bibliothek oder das Programm."""


def windows_default() -> str:
    """Wo Tesseract unter Windows üblicherweise liegt: ``Programme\\Tesseract-OCR``.

    Dorthin installieren es der Installer der UB Mannheim und die Pakete 3.55.0 bis 3.57.0;
    er trägt das Programm nicht in den Suchpfad ein. Leer außerhalb von Windows.
    """
    base = os.environ.get("PROGRAMFILES", "") if os.name == "nt" else ""
    return str(Path(base) / "Tesseract-OCR" / "tesseract.exe") if base else ""


def load_library() -> ModuleType | None:
    """Das Modul tesserocr; None, wenn es fehlt oder sich nicht laden lässt."""
    try:
        return importlib.import_module(LIBRARY)
    except Exception:  # fehlt oder lädt nicht (DLL): dann ohne Bibliothek
        return None


def tessdata_folders(module: ModuleType) -> list[Path]:
    """Wo Sprachdaten liegen können: zuerst der mitgelieferte Ordner ``tessdata`` neben der
    Bibliothek (Windows-Paket), dann der Ordner aus ``TESSDATA_PREFIX`` (so benennt ihn
    Tesseract selbst; im Docker-Image gesetzt, sonst für weitere Sprachen)."""
    folders = []
    origin = getattr(module, "__file__", None)
    if origin:
        folders.append(Path(origin).resolve().parent.parent / "tessdata")
    configured = os.environ.get("TESSDATA_PREFIX", "").strip()
    if configured:
        folders.append(Path(configured))
    return folders


def find_library(languages: str = DEFAULT_LANGUAGES) -> Library | None:
    """Die Bibliothek, wenn sie sich mit den Sprachdaten aller Sprachen starten lässt."""
    module = load_library()
    if module is None:
        return None
    for folder in tessdata_folders(module):
        try:
            if not all((folder / f"{name}.traineddata").is_file() for name in languages.split("+")):
                continue
            with module.PyTessBaseAPI(path=str(folder), lang=languages):
                tesseract = str(module.PyTessBaseAPI.Version())
            return Library(
                folder, languages, f"{LIBRARY} {module.__version__}, Tesseract {tesseract}"
            )
        except Exception:  # noqa: S112 - dieser Ordner taugt nicht: nächster, sonst das Programm
            continue
    return None


def find_program(configured: str, languages: str = DEFAULT_LANGUAGES) -> Engine | None:
    """Tesseract am eingestellten Pfad, sonst im Suchpfad, sonst unter ``Programme\\Tesseract-OCR``;
    None, wenn es fehlt."""
    program = configured.strip() or shutil.which(PROGRAM) or windows_default()
    try:
        if not program or not Path(program).is_file():
            return None
    except OSError:
        return None
    return Engine((program,), languages)


def find(configured: str, languages: str = DEFAULT_LANGUAGES) -> Way | None:
    """Der Weg der Erkennung: die Bibliothek (mit dem Programm als Rückfall je Bild, wenn es
    auch da ist), sonst das Programm (``configured`` ist sein eingestellter Pfad), sonst None."""
    library = find_library(languages)
    program = find_program(configured, languages)
    return replace(library, fallback=program) if library else program


def describe(way: Way | None) -> str:
    """Der aktive Weg in einem Satzteil, für Anzeige und Protokoll."""
    if isinstance(way, Library):
        extra = "; Programm Tesseract als Rückfall" if way.fallback else ""
        return f"Bibliothek {way.version}, Sprachen {way.languages}{extra}"
    if isinstance(way, Engine):
        return f"Programm Tesseract, Sprachen {way.languages}"
    return "aus"


@dataclass(frozen=True)
class Recognized:
    text: str
    problem: str = ""


def tidy(text: str) -> str:
    """Zeilen bleiben Zeilen (für die Übernahme in ein Dokument), ohne Leerraum am Rand."""
    lines = [" ".join(line.split()) for line in text.replace("\r", "").split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()[:MAX_TEXT_CHARS]


def recognize(way: Way, path: Path) -> Recognized:
    """Text eines Bildes. Wirft nie: Ein Problem steht im Ergebnis."""
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            return Recognized("", f"größer als {MAX_IMAGE_BYTES // (1024 * 1024)} MiB")
    except OSError as exc:
        return Recognized("", f"Texterkennung nicht ausführbar ({type(exc).__name__})")
    if isinstance(way, Engine):
        return _with_program(way, path)
    result = _with_library(way, path)
    if result.problem == UNREADABLE and way.fallback is not None:
        # Nur dieses eine Bild, und nur wenn die Bibliothek es nicht öffnen kann: nicht nach
        # einer Zeitüberschreitung und nicht bei „kein Text erkannt“.
        return _with_program(way.fallback, path)
    return result


def _with_program(engine: Engine, path: Path) -> Recognized:
    try:
        done = subprocess.run(  # noqa: S603 - festes Programm, Argumente als Liste, keine Shell
            [*engine.command, str(path), "stdout", "-l", engine.languages],
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Recognized("", f"Texterkennung nach {TIMEOUT_SECONDS} s abgebrochen")
    except OSError as exc:
        return Recognized("", f"Texterkennung nicht ausführbar ({type(exc).__name__})")
    if done.returncode != 0:
        return Recognized("", f"Texterkennung fehlgeschlagen (Code {done.returncode})")
    text = tidy(done.stdout.decode("utf-8", errors="replace"))
    return Recognized(text, "" if text else "kein Text erkannt")


@contextlib.contextmanager
def _plain_name(path: Path) -> Iterator[Path]:
    """Der Pfad, wie die Bibliothek ihn öffnen kann.

    Sie reicht den Namen als UTF-8 an die C-Laufzeit; unter Windows erwartet die den Zeichensatz
    des Systems und findet eine Datei mit Umlaut im Pfad nicht (gemessen mit
    tesserocr 2.13.0). Solche Bilder liest sie aus einer Kopie mit schlichtem Namen.
    """
    if os.name != "nt" or str(path).isascii():
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="ocr-") as folder:
        copy = Path(folder) / f"bild{path.suffix.lower() if path.suffix.isascii() else ''}"
        shutil.copyfile(path, copy)
        yield copy


def _with_library(library: Library, path: Path) -> Recognized:
    """Liest das Bild als Datei (ohne Pillow) mit einer eigenen Instanz je Aufruf: Eine Instanz
    darf nicht von mehreren Threads zugleich benutzt werden, und sie neu anzulegen kostet
    Bruchteile der Erkennung selbst. Während der Erkennung gibt die Bibliothek die Sperre des
    Interpreters frei (gemessen): Das Portal antwortet weiter."""
    module = load_library()
    if module is None:
        return Recognized("", "Texterkennung nicht ausführbar (Bibliothek fehlt)")
    try:
        with (
            _LIBRARY_TURN,
            _plain_name(path) as readable,
            module.PyTessBaseAPI(path=str(library.tessdata), lang=library.languages) as api,
        ):
            started = time.monotonic()
            try:
                api.SetImageFile(str(readable))
            except Exception:  # die Bibliothek meldet ein unlesbares Bild uneinheitlich
                return Recognized("", UNREADABLE)
            if not api.Recognize(TIMEOUT_SECONDS * 1000):
                if time.monotonic() - started >= TIMEOUT_SECONDS:
                    return Recognized("", f"Texterkennung nach {TIMEOUT_SECONDS} s abgebrochen")
                return Recognized("", "Texterkennung fehlgeschlagen (Bibliothek)")
            text = tidy(str(api.GetUTF8Text()))
    except Exception as exc:  # kein Fehler der Bibliothek darf den Lauf abbrechen
        return Recognized("", f"Texterkennung fehlgeschlagen ({type(exc).__name__})")
    return Recognized(text, "" if text else "kein Text erkannt")


@dataclass(frozen=True)
class ImageText:
    team: str
    path: str
    text: str
    problem: str
    recognized_at: datetime

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]


@dataclass(frozen=True)
class PhotoHit:
    image: ImageText
    snippet: str


class ImageRepository:
    """Erkannter Text je Bild. Ein Bild ist kein Dokument: keine Nummer, kein Status."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def known(self, team: str) -> dict[str, tuple[int, str | None]]:
        """Pfad (klein) → Größe und Änderungszeit des Stands, der erkannt wurde."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT path, size, modified_at FROM doc_images WHERE team = ? COLLATE NOCASE",
                (team,),
            ).fetchall()
        return {row["path"].casefold(): (row["size"], row["modified_at"]) for row in rows}

    def get(self, path: str) -> ImageText | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT team, path, text, problem, recognized_at FROM doc_images"
                " WHERE path = ? COLLATE NOCASE",
                (path,),
            ).fetchone()
        return _image(row) if row else None

    def put(
        self,
        team: str,
        path: str,
        size: int,
        modified: datetime | None,
        result: Recognized,
        now: datetime,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO doc_images (team, path, size, modified_at, text, folded, problem,"
                " recognized_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (path) DO UPDATE SET team = excluded.team, size = excluded.size,"
                " modified_at = excluded.modified_at, text = excluded.text,"
                " folded = excluded.folded, problem = excluded.problem,"
                " recognized_at = excluded.recognized_at",
                (
                    team,
                    path,
                    size,
                    to_db_timestamp(modified) if modified else None,
                    result.text,
                    fold(result.text),
                    result.problem,
                    to_db_timestamp(now),
                ),
            )

    def prune(self, team: str, present: set[str]) -> int:
        """Entfernt den Text von Bildern, die es nicht mehr gibt; ``present`` sind Pfade (klein)."""
        gone = [path for path in self.known(team) if path not in present]
        with self._db.transaction() as conn:
            for path in gone:
                conn.execute("DELETE FROM doc_images WHERE path = ? COLLATE NOCASE", (path,))
        return len(gone)

    def search(self, terms: tuple[str, ...], team: str = "", limit: int = 50) -> list[PhotoHit]:
        """Bilder, in deren erkanntem Text oder Pfad alle Wörter vorkommen."""
        if not terms:
            return []
        clauses: list[str] = []
        values: list[object] = []
        for term in terms:
            like = (
                "%" + term.casefold().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            )
            clauses.append("(folded LIKE ? ESCAPE '!' OR LOWER(path) LIKE ? ESCAPE '!')")
            values += [like, like]
        if team:
            clauses.append("team = ? COLLATE NOCASE")
            values.append(team)
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT team, path, text, problem, recognized_at FROM doc_images WHERE "  # noqa: S608 - feste Bausteine, Werte als Platzhalter
                + " AND ".join(clauses)
                + " ORDER BY path COLLATE NOCASE LIMIT ?",
                (*values, limit),
            ).fetchall()
        return [PhotoHit(_image(row), snippet_of(row["text"], terms)) for row in rows]


def _image(row: sqlite3.Row) -> ImageText:
    return ImageText(
        row["team"],
        row["path"],
        row["text"],
        row["problem"],
        from_db_timestamp(row["recognized_at"]),
    )

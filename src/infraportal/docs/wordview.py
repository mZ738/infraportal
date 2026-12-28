"""Dokumentation: Word-Dateien (``.docx``) als Seite zeigen, nur lesend.

Umgewandelt wird mit mammoth. mammoth säubert
nichts; deshalb baut ``clean_html`` die Ausgabe aus einer festen Liste von Elementen und
Attributen neu auf. Bilder aus dem Dokument kommen als ``data:``-Adresse in die Seite, Dateien
außerhalb des Dokuments liest mammoth nie (``external_file_access`` bleibt aus).

Vor der Umwandlung wird das ZIP geprüft: Größe ausgepackt, Zahl der Teile, kein XML mit DTD.
Ergebnisse werden je Datei, Größe und Änderungszeit im Speicher gehalten.
"""

from __future__ import annotations

import base64
import contextlib
import re
import threading
import zipfile
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import mammoth
from markupsafe import Markup

WORD_SUFFIX = ".docx"
MAX_DOCX_BYTES = 25 * 1024 * 1024
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_PARTS = 5000
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_BYTES = 25 * 1024 * 1024
CACHE_ENTRIES = 16

_IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
_SAFE_LINK = re.compile(r"^(https?://|mailto:)", re.IGNORECASE)
_DATA_IMAGE = re.compile(r"^data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+$")
_SPAN = re.compile(r"^[1-9][0-9]?$")

# Überschriften rücken eine Stufe nach unten: Die Seite hat schon ihre h1.
_RENAME = {"h1": "h2", "h2": "h3", "h3": "h4", "h4": "h5", "h5": "h6", "b": "strong", "i": "em"}
_KEEP = {
    "p", "h2", "h3", "h4", "h5", "h6", "strong", "em", "u", "s", "sub", "sup", "br",
    "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td", "a", "img", "blockquote",
}  # fmt: skip
_VOID = {"br", "img"}
_DROP_CONTENT = {"script", "style", "template", "iframe", "object", "svg", "math"}


class WordError(Exception):
    """Die Datei lässt sich nicht als Seite zeigen; die Meldung nennt den Grund."""


@dataclass(frozen=True)
class WordView:
    html: Markup
    """Schon gesäubert (``clean_html``)."""
    images_left_out: int = 0


class _Cleaner(HTMLParser):
    """Baut HTML neu auf: Was nicht in ``_KEEP`` steht, verliert sein Element, nicht seinen
    Text. Der Stapel merkt sich auch verworfene Elemente, damit ihr Ende nichts anderes
    schließt."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[tuple[str, bool]] = []
        self.skip = 0

    def _attributes(self, tag: str, values: dict[str, str]) -> str | None:
        """Die erlaubten Attribute als Text; None, wenn das Element so nicht bleiben darf."""
        if tag == "a":
            href = values.get("href", "").strip()
            if not _SAFE_LINK.match(href):
                return None  # Sprungmarken und alles andere: nur der Text bleibt
            return f' href="{escape(href)}" rel="noopener noreferrer"'
        if tag == "img":
            src = values.get("src", "")
            if not _DATA_IMAGE.match(src):
                return None
            return f' src="{src}" alt="{escape(values.get("alt", ""))}" loading="lazy"'
        if tag in ("td", "th"):
            return "".join(
                f' {name}="{values[name]}"'
                for name in ("colspan", "rowspan")
                if _SPAN.match(values.get(name, ""))
            )
        return ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROP_CONTENT:
            self.skip += 1
            return
        if self.skip:
            return
        name = _RENAME.get(tag, tag)
        kept = None
        if name in _KEEP:
            kept = self._attributes(name, {key: value or "" for key, value in attrs})
        if kept is not None:
            self.out.append(f"<{name}{kept}>")
        if name not in _VOID:
            self.open.append((name, kept is not None))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if _RENAME.get(tag, tag) not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROP_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        name = _RENAME.get(tag, tag)
        if name in _VOID or all(item[0] != name for item in self.open):
            return
        while self.open:
            last, kept = self.open.pop()
            if kept:
                self.out.append(f"</{last}>")
            if last == name:
                break

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(escape(data, quote=False))

    def result(self) -> str:
        while self.open:
            last, kept = self.open.pop()
            if kept:
                self.out.append(f"</{last}>")
        return "".join(self.out)


def clean_html(raw: str) -> str:
    """Nur erlaubte Elemente und Attribute; aller Text bleibt, maskiert."""
    cleaner = _Cleaner()
    cleaner.feed(raw)
    cleaner.close()
    return cleaner.result()


def _check(path: Path) -> None:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise WordError(f"nicht lesbar ({type(exc).__name__})") from None
    if size > MAX_DOCX_BYTES:
        raise WordError(f"größer als {MAX_DOCX_BYTES // (1024 * 1024)} MiB")
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > MAX_PARTS:
                raise WordError("zu viele Teile im Dokument")
            if sum(item.file_size for item in members) > MAX_UNPACKED_BYTES:
                raise WordError("ausgepackt zu groß")
            for item in members:
                if item.filename.lower().endswith((".xml", ".rels")):
                    head = archive.read(item)
                    # Kein DTD, keine Entitäten: Ein Word-Dokument braucht sie nicht.
                    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
                        raise WordError("enthält eine DTD")
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError, ValueError):
        raise WordError("keine gültige Word-Datei") from None


def convert(path: Path) -> WordView:
    """Wandelt die Datei in sicheres HTML; wirft ``WordError`` mit dem Grund."""
    _check(path)
    budget = {"left": MAX_IMAGES_BYTES, "dropped": 0}

    # Any: mammoth baut seine Klassen mit cobble, deren Felder kennt die Typprüfung nicht.
    def image(picture: Any) -> dict[str, str]:
        kind = (picture.content_type or "").lower()
        if kind not in _IMAGE_TYPES:
            budget["dropped"] += 1
            return {}
        with picture.open() as stream:
            data = stream.read(MAX_IMAGE_BYTES + 1)
        if len(data) > min(MAX_IMAGE_BYTES, budget["left"]):
            budget["dropped"] += 1
            return {}
        budget["left"] -= len(data)
        return {"src": f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"}

    try:
        with path.open("rb") as handle:
            result = mammoth.convert_to_html(
                handle, convert_image=mammoth.images.img_element(image)
            )
    except WordError:
        raise
    except Exception as exc:  # jede kaputte Datei ist ein Vermerk, kein Fehler
        raise WordError(f"nicht umwandelbar ({type(exc).__name__})") from None
    return WordView(Markup(clean_html(result.value)), budget["dropped"])  # noqa: S704 - gesäubert


class WordCache:
    """Zuletzt umgewandelte Dateien, je Pfad, Größe und Änderungszeit."""

    def __init__(self, size: int = CACHE_ENTRIES) -> None:
        self._size = size
        self._items: OrderedDict[tuple[str, int, int], WordView | str] = OrderedDict()
        self._lock = threading.Lock()

    def view(self, path: Path) -> WordView:
        try:
            stat = path.stat()
        except OSError as exc:
            raise WordError(f"nicht lesbar ({type(exc).__name__})") from None
        return self.view_keyed(
            (str(path), stat.st_size, stat.st_mtime_ns), lambda: contextlib.nullcontext(path)
        )

    def view_keyed(
        self,
        key: tuple[str, int, int],
        local: Callable[[], contextlib.AbstractContextManager[Path]],
    ) -> WordView:
        """Wie ``view``, mit Schlüssel (Ort, Größe, Änderungszeit in ns) von außen; ``local``
        liefert die Datei erst, wenn sie umgewandelt werden muss (über SMB eine Kopie)."""
        with self._lock:
            known = self._items.get(key)
            if known is not None:
                self._items.move_to_end(key)
        if known is None:
            try:
                with local() as path:
                    known = convert(path)
            except WordError as exc:
                known = str(exc)
            except OSError as exc:
                raise WordError(f"nicht lesbar ({type(exc).__name__})") from None
            with self._lock:
                self._items[key] = known
                while len(self._items) > self._size:
                    self._items.popitem(last=False)
        if isinstance(known, str):
            raise WordError(known)
        return known

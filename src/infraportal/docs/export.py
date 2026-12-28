"""Dokumentation: Notfall-Export (seit 3.52.0, Stufe C).

Ein ZIP mit allem, was man ohne das Portal braucht: jede Datei im Original und zu jedem
Markdown-Dokument eine eigenständige HTML-Seite, die jeder Browser ohne Netz öffnet. Links
zwischen den Dokumenten, Bilder und ``#docs/…``-Verweise zeigen auf die Dateien im ZIP.
Archivierte Dokumente, Versionen und Vorlagen bleiben draußen.
"""

from __future__ import annotations

import posixpath
import shutil
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from html import escape
from typing import IO
from urllib.parse import quote, unquote

from ..tasklinks import Ref, Resolved
from .markdown import Resolve, references, render
from .repository import Doc
from .store import MAX_INDEX_ENTRIES, TEMPLATES_DIR, Entry, Store, StoreError

MAX_EXPORT_BYTES = 2 * 1024 * 1024 * 1024
PAGE_SUFFIX = ".html"
INDEX_NAME = "Inhalt.html"
_SKIPPED_DIRS = frozenset({TEMPLATES_DIR.casefold()})

_STYLE = """
:root { color-scheme: light dark; }
body { font: 16px/1.5 system-ui, "Segoe UI", sans-serif; margin: 0 auto; padding: 16px;
  max-width: 60rem; }
header { border-bottom: 1px solid #8884; margin-bottom: 1em; padding-bottom: 0.5em; }
header p, .meta { color: #666; font-size: 0.9rem; margin: 0.2em 0; }
h1 { margin: 0.2em 0; }
pre { overflow-x: auto; padding: 8px; background: #8881; border-radius: 4px; }
code { font-family: Consolas, monospace; }
table { border-collapse: collapse; }
th, td { border: 1px solid #8886; padding: 4px 8px; text-align: left; }
.align-center { text-align: center; }
.align-right { text-align: right; }
li.check { list-style: none; margin-left: -1.3rem; }
img { max-width: 100%; height: auto; }
blockquote { margin-left: 0; padding: 2px 12px; border-left: 3px solid #8886; }
.callout { margin: 0 0 0.8em; padding: 8px 12px; border-left: 4px solid #2357c6;
  background: #2357c61a; border-radius: 4px; }
.callout-title { margin: 0 0 0.3em; font-weight: 700; }
.callout-tip { border-left-color: #1d6b37; background: #1d6b371a; }
.callout-warning { border-left-color: #b07800; background: #b078001f; }
.callout-caution { border-left-color: #b42318; background: #b423181a; }
ul.files { list-style: none; padding-left: 0; }
ul.files li { padding: 3px 0; }
@media print { header a { display: none; } }
"""


class ExportError(StoreError):
    """Der Export ist so nicht möglich; die Meldung ist für den Benutzer."""


def _zip_time(entry: Entry) -> tuple[int, int, int, int, int, int]:
    """Änderungszeit für den ZIP-Eintrag in lokaler Zeit; ZIP kennt nichts vor 1980."""
    if entry.modified is None:
        return (1980, 1, 1, 0, 0, 0)
    moment = entry.modified.astimezone()
    if moment.year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    return (moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second)


@dataclass(frozen=True)
class ExportResult:
    files: int
    pages: int
    problems: tuple[str, ...]


def collect(store: Store, folder: tuple[str, ...], hidden: Iterable[str]) -> list[Entry]:
    """Alle Dateien unter ``folder``, ohne Archiviertes und ohne Vorlagen."""
    skip = set(hidden)
    found: list[Entry] = []

    def walk(parts: tuple[str, ...]) -> None:
        for item in store.children(parts):
            if len(found) >= MAX_INDEX_ENTRIES:
                raise ExportError(
                    f"Der Ordner hat mehr als {MAX_INDEX_ENTRIES} Dateien; bitte einen"
                    " Unterordner exportieren."
                )
            if item.is_dir:
                if item.name.casefold() not in _SKIPPED_DIRS:
                    walk((*parts, item.name))
            elif item.rel.casefold() not in skip:
                found.append(item)

    walk(folder)
    return found


def _page(title: str, head: str, body: str, home: str) -> str:
    return (
        '<!doctype html>\n<html lang="de">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape(title)}</title>\n<style>{_STYLE}</style>\n</head>\n<body>\n"
        f"<header>{f'<p><a href="{escape(home)}">← Inhalt</a></p>' if home else ''}"
        f"<h1>{escape(title)}</h1>{head}</header>\n<main>{body}</main>\n</body>\n</html>\n"
    )


def _url(target: str, start: str) -> str:
    return quote(posixpath.relpath(target, start or "."))


def write_zip(
    store: Store,
    folder: tuple[str, ...],
    target: IO[bytes],
    *,
    docs: Iterable[Doc] = (),
    hidden: Iterable[str] = (),
    stamp: str = "",
) -> ExportResult:
    """Schreibt den Export von ``folder`` nach ``target``.

    ``docs`` sind die Zeilen der Tabelle (für Titel, Status, Prüfung und ``#docs/…``),
    ``hidden`` die Pfade archivierter Dokumente (klein), ``stamp`` der Zeitpunkt für die Anzeige.
    """
    entries = collect(store, folder, hidden)
    if sum(entry.size for entry in entries) > MAX_EXPORT_BYTES:
        raise ExportError(
            f"Der Ordner ist größer als {MAX_EXPORT_BYTES // 1024**3} GiB; bitte einen"
            " Unterordner exportieren."
        )
    by_rel = {entry.rel.casefold(): entry for entry in entries}
    known_docs = {doc.path.casefold(): doc for doc in docs}
    by_token = {doc.token: doc for doc in known_docs.values() if doc.path.casefold() in by_rel}
    cut = len(folder) - 1

    def arc(entry: Entry, *, page: bool = False) -> str:
        """Name im ZIP: ab dem exportierten Ordner; die Seite zu einem Dokument daneben."""
        name = "/".join(entry.rel.split("/")[cut:])
        return name + PAGE_SUFFIX if page and entry.is_markdown else name

    def resolver(current: Entry, *, images: bool) -> Resolve:
        here = posixpath.dirname(current.rel)
        start = posixpath.dirname(arc(current))

        def resolve(link: str) -> str | None:
            path, _, anchor = link.partition("#")
            path = unquote(path)
            wanted = posixpath.normpath(
                path.strip("/") if path.startswith("/") else posixpath.join(here, path)
            )
            found = by_rel.get(wanted.casefold())
            if found is None or (images and not found.is_image):
                return None
            url = _url(arc(found, page=not images), start)
            return f"{url}#{quote(anchor)}" if anchor and found.is_markdown else url

        return resolve

    def refs_of(text: str, current: Entry) -> Mapping[Ref, Resolved]:
        start = posixpath.dirname(arc(current))
        known: dict[Ref, Resolved] = {}
        for ref in references(text):
            doc = by_token.get(ref.token)
            if doc is not None:
                found = by_rel[doc.path.casefold()]
                known[ref] = Resolved(doc.title, _url(arc(found, page=True), start), "Dokument")
        return known

    def facts(entry: Entry) -> str:
        doc = known_docs.get(entry.rel.casefold())
        pieces = [entry.rel]
        if doc is not None:
            pieces.append(doc.status_title)
            if doc.owner_name:
                pieces.append(f"zuständig: {doc.owner_name}")
            if doc.review_until is not None:
                pieces.append(f"geprüft bis {doc.review_until.strftime('%d.%m.%Y')}")
        if stamp:
            pieces.append(f"Stand des Exports: {stamp}")
        return " · ".join(pieces)

    problems: list[str] = []
    pages = files = 0
    listing: dict[str, list[str]] = {}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            parts = tuple(entry.rel.split("/"))
            doc = known_docs.get(entry.rel.casefold())
            title = doc.title if doc is not None else entry.name
            shown = arc(entry)
            try:
                # Über einen Strom statt archive.write: die Datei kann auf einer SMB-Freigabe
                # liegen. Zeitstempel wie bei archive.write (lokale Zeit der Datei).
                info = zipfile.ZipInfo(shown, _zip_time(entry))
                info.compress_type = zipfile.ZIP_DEFLATED
                with store.open_file(parts) as source, archive.open(info, "w") as sink:
                    shutil.copyfileobj(source, sink, 1024 * 1024)
                files += 1
            except (OSError, StoreError) as exc:
                problems.append(f"{entry.rel}: nicht lesbar ({type(exc).__name__})")
                continue
            if entry.is_markdown:
                try:
                    text = store.read(parts).text
                except StoreError as exc:
                    problems.append(f"{entry.rel}: {exc}")
                else:
                    body = render(
                        text,
                        refs_of(text, entry),
                        link=resolver(entry, images=False),
                        image=resolver(entry, images=True),
                    )
                    home = _url(INDEX_NAME, posixpath.dirname(shown))
                    head = f"<p>{escape(facts(entry))}</p>"
                    archive.writestr(
                        arc(entry, page=True), _page(title, head, str(body.html), home)
                    )
                    pages += 1
                    shown = arc(entry, page=True)
            state = ""
            if doc is not None and not entry.is_image:
                state = f' <span class="meta">{escape(doc.status_title)}</span>'
            listing.setdefault(posixpath.dirname(arc(entry)), []).append(
                f'<li><a href="{escape(quote(shown))}">{escape(title)}</a>{state}</li>'
            )
        name = folder[-1]
        sections = "".join(
            f'<h2>{escape(where)}</h2>\n<ul class="files">{"".join(items)}</ul>\n'
            for where, items in sorted(listing.items(), key=lambda pair: pair[0].casefold())
        )
        note = (
            f"<p>{pages} Dokumente als Seite, {files} Dateien im Original."
            f"{f' Stand: {escape(stamp)}.' if stamp else ''} Dieses Archiv funktioniert ohne"
            " das Portal: entpacken und diese Datei öffnen.</p>"
        )
        if problems:
            note += (
                "<p>Nicht enthalten:</p><ul>"
                + "".join(f"<li>{escape(item)}</li>" for item in problems)
                + "</ul>"
            )
        archive.writestr(
            INDEX_NAME,
            _page(f"Notfall-Export: {name}", note, sections or "<p>Keine Dateien.</p>", ""),
        )
    return ExportResult(files, pages, tuple(problems))

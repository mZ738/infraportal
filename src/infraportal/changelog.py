"""Release-Notizen aus dem mitgelieferten CHANGELOG.md als HTML.

Die Notizen sollen auch ohne Internetzugang lesbar sein. Deshalb liegt
CHANGELOG.md im Paket und das Portal zeigt es selbst an. Umgesetzt ist genau das Markdown, das
die Datei nutzt (Keep a Changelog): Überschriften ``##``/``###``, Aufzählungen ``- `` mit
eingerückten Folgezeilen, Absätze, ``**fett**``, ```Code``` und ``[Text](URL)``. Aller Text wird
vorher maskiert; erzeugt werden nur diese wenigen Elemente.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from pathlib import Path

from markupsafe import Markup

CHANGELOG_PATH = Path(__file__).with_name("CHANGELOG.md")

_VERSION_HEADING = re.compile(r"^\[(?P<version>[^\]]+)\](?:\s*-\s*(?P<date>\S+))?\s*$")
_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


@dataclass(frozen=True)
class Release:
    version: str
    date: str
    anchor: str
    body: Markup
    count: int = 0
    """Zahl der Einträge (Zeilen ``- ``), für die Zeile der eingeklappten Version."""


_PLACEHOLDER = re.compile("\ue000(\\d+)\ue001")


def _inline(text: str) -> str:
    """Maskiert und setzt dann Code, Fettdruck und externe Links.

    Code wird zuerst durch Platzhalter (Zeichen aus dem privaten Unicode-Bereich) ersetzt, damit
    Fettdruck auch über Code hinweg greift (``**in `portal.env`:**``) und Code unangetastet bleibt.
    """
    codes: list[str] = []

    def keep(match: re.Match[str]) -> str:
        codes.append(f"<code>{escape(match.group(1))}</code>")
        return f"\ue000{len(codes) - 1}\ue001"

    clean = text.replace("\ue000", "").replace("\ue001", "")
    chunk = escape(_CODE.sub(keep, clean), quote=False)
    chunk = _BOLD.sub(r"<strong>\1</strong>", chunk)
    chunk = _LINK.sub(
        lambda m: f'<a href="{escape(m.group(2))}" rel="noopener noreferrer">{m.group(1)}</a>',
        chunk,
    )
    return _PLACEHOLDER.sub(lambda m: codes[int(m.group(1))], chunk)


def _render_block(lines: list[str], *, headings: bool = True) -> str:
    html: list[str] = []
    items: list[str] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            html.append(f"<p>{_inline(' '.join(paragraph))}</p>")
            paragraph.clear()

    def flush_items() -> None:
        if items:
            html.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + "</ul>")
            items.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            flush_items()
        elif headings and line.startswith("### "):
            flush_paragraph()
            flush_items()
            html.append(f"<h3>{_inline(line[4:].strip())}</h3>")
        elif line.startswith("- "):
            flush_paragraph()
            items.append(stripped[2:])
        elif items and line.startswith(" "):
            items[-1] += " " + stripped
        else:
            flush_items()
            paragraph.append(stripped)
    flush_paragraph()
    flush_items()
    return "".join(html)


def render_text(text: str) -> Markup:
    """Freier Text mit der Auszeichnung der Release-Notizen, ohne Überschriften (für die
    Neuigkeiten, news.py): Absätze, Aufzählungen ``- ``, ``**fett**``, ```Code``` und
    ``[Text](URL)``. Aller Text wird maskiert."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # Sicher: _render_block maskiert jeden Text und erzeugt nur die genannten Elemente.
    return Markup(_render_block(lines, headings=False))  # noqa: S704


def parse(text: str) -> tuple[Markup, tuple[Release, ...]]:
    """Einleitung und Versionen, neueste zuerst wie in der Datei."""
    intro: list[str] = []
    releases: list[tuple[str, str, list[str]]] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            match = _VERSION_HEADING.match(line[3:].strip())
            version = match.group("version") if match else line[3:].strip()
            date = (match.group("date") or "") if match else ""
            releases.append((version, date, []))
        elif releases:
            releases[-1][2].append(line)
        else:
            intro.append(line)
    # Sicher: _render_block maskiert jeden Text und erzeugt nur die oben genannten Elemente.
    return Markup(_render_block(intro)), tuple(  # noqa: S704
        Release(
            v,
            d,
            anchor_for(v),
            Markup(_render_block(body)),  # noqa: S704
            sum(1 for line in body if line.startswith("- ")),
        )
        for v, d, body in releases
    )


def anchor_for(version: str) -> str:
    return "v" + re.sub(r"[^0-9A-Za-z.-]", "-", version)


@lru_cache(maxsize=1)
def load() -> tuple[Markup, tuple[Release, ...]]:
    """Aus dem Paket gelesen; fehlt die Datei, eine leere Liste statt eines Fehlers.

    Seit 2026-12-06 stehen ältere Hauptversionen in ``changelog-archiv/<n>.x.md``. Sie folgen
    absteigend nach der aktuellen Datei; ihr Vorspann wird nicht angezeigt.
    """
    try:
        intro, releases = parse(CHANGELOG_PATH.read_text(encoding="utf-8"))
    except OSError:
        return Markup(""), ()
    for path in archive_paths():
        try:
            releases += parse(path.read_text(encoding="utf-8"))[1]
        except OSError:
            continue
    return intro, releases


def archive_paths() -> list[Path]:
    """Die Archivdateien, neueste Hauptversion zuerst."""
    folder = CHANGELOG_PATH.with_name("changelog-archiv")
    paths = [p for p in folder.glob("*.x.md") if p.name.split(".")[0].isdigit()]
    return sorted(paths, key=lambda p: int(p.name.split(".")[0]), reverse=True)

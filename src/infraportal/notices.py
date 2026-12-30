"""Seite „Lizenzen“ (seit 3.58.0): Lizenz des Portals, Softwareliste, fremde Bestandteile.

Die Texte liegen im Paket: die Lizenz des Portals in den Metadaten der Installation, die beiden
Markdown-Dateien im Ordner ``lizenzen``. Die Softwareliste dort ist erzeugt
(``deploy/software_liste.py``), nie von Hand geändert.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from importlib.metadata import distributions
from pathlib import Path
from typing import Any

from markupsafe import Markup

FOLDER = Path(__file__).with_name("lizenzen")
SOFTWARE_LIST = "software-liste.md"
THIRD_PARTY = "THIRD_PARTY_NOTICES.md"

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Erste Zeile eines Lizenztexts ("MIT License"); sie steht in der Zeile des eingeklappten Texts.
_LICENSE_NAME = re.compile(r"^[A-Za-z0-9 .\-]{2,40} License$")
# Überschrift ``###`` der Quelle: darunter steht in THIRD_PARTY_NOTICES.md ein Lizenztext.
_FOLD_TAG = "h3"

# Spalten, die ohne Anmeldung fehlen: Aus den Versionen ließe sich der Stand des Portals ablesen.
_VERSION_COLUMNS = frozenset({"Version", "Hinweise"})
_SINCE = re.compile(r" \(seit \d+(?:\.\d+){2}\)")
_VERSION = re.compile(r"(?<![\d.])(?!127\.0\.0\.1\b)\d+(?:\.\d+){2,}(?:rc\d+)?")


@dataclass(frozen=True)
class Notices:
    own: str
    """Lizenztext des Portals mit Copyright-Vermerk; leer, wenn die Installation keinen hat."""
    software: Markup
    third_party: Markup


def own_license() -> str:
    # In einer Entwicklungsumgebung steht neben der Installation oft noch src/infraportal.egg-info,
    # und die enthält den Text nicht: Es zählt die erste Angabe, die ihn hat.
    for found in distributions(name="infraportal"):
        text = found.read_text("licenses/LICENSE")
        if text:
            return text.strip()
    return ""


def render(text: str, *, fold_texts: bool = False) -> Markup:
    """Markdown der beiden Dateien als HTML.

    Überschriften rücken eine Ebene tiefer (die Seite hat ihre eigene erste), Tabellen bekommen
    die Klasse des Portals und einen Rahmen zum Blättern, Verweise auf Dateien des Repositorys
    bleiben als Text stehen: Im Portal führen sie nirgends hin.

    ``fold_texts`` (für die fremden Bestandteile): Jeder Abschnitt unter einer
    Überschrift ``###`` wird ein ``<details>``; in der Zeile stehen der Name samt Version und,
    wenn der Abschnitt einen Lizenztext enthält, dessen erste Zeile (die Lizenzart).
    """
    from markdown_it import MarkdownIt
    from markdown_it.token import Token

    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = md.parse(_COMMENT.sub("", text))
    result: list[Any] = []

    def block(html: str) -> None:
        fixed = Token("html_block", "", 0)
        fixed.content = html
        result.append(fixed)

    folded = False
    for index, token in enumerate(tokens):
        if fold_texts and token.type == "heading_open":
            if folded:
                block("</details>\n")
            folded = token.tag == _FOLD_TAG
            if folded:
                block('<details class="license-text">\n<summary>')
                continue
        if fold_texts and folded and token.type == "heading_close" and token.tag == _FOLD_TAG:
            name = _license_name(tokens[index + 1 :])
            kind = f' <span class="muted license-kind">· {escape(name)}</span>' if name else ""
            block(f"{kind}</summary>\n")
            continue
        if token.type in ("heading_open", "heading_close"):
            token.tag = f"h{min(6, int(token.tag[1]) + 1)}"
        if token.type == "table_open":
            token.attrSet("class", "api")
            block('<div class="table-scroll">\n')
        if token.type == "inline" and token.children:
            token.children = _links(token.children)
        result.append(token)
        if token.type == "table_close":
            block("</div>\n")
    if folded:
        block("</details>\n")
    # Sicher: html ist aus, der Renderer maskiert jeden Text; die html_block oben sind fest, der
    # Name der Lizenz ist maskiert.
    return Markup(md.renderer.render(result, md.options, {}))  # noqa: S704


def _license_name(tokens: list[Any]) -> str:
    """Die Lizenzart des Abschnitts, der mit ``tokens`` beginnt: der erste Absatz, der wie die
    erste Zeile eines Lizenztexts aussieht; leer, wenn bis zur nächsten Überschrift keiner kommt."""
    for token in tokens:
        if token.type == "heading_open":
            break
        if token.type == "inline" and _LICENSE_NAME.match(token.content.strip()):
            return str(token.content.strip())
    return ""


def _links(children: list[Any]) -> list[Any]:
    kept: list[Any] = []
    dropped = 0
    for child in children:
        if child.type == "link_open":
            href = str(child.attrGet("href") or "")
            if not href.startswith(("https://", "http://")):
                dropped += 1
                continue
            child.attrSet("rel", "noopener noreferrer")
        elif child.type == "link_close" and dropped:
            dropped -= 1
            continue
        kept.append(child)
    return kept


def without_versions(text: str) -> str:
    """Die Markdown-Texte ohne genaue Versionen, für die Seite ohne Anmeldung.

    Name, Lizenz, Quelle und Lizenztext bleiben, denn die verlangen die Lizenzen.
    """
    lines: list[str] = []
    dropped: set[int] | None = None
    for line in text.splitlines():
        if not line.startswith("|"):
            dropped = None
        else:
            cells = line.strip().strip("|").split("|")
            if dropped is None:
                dropped = {i for i, cell in enumerate(cells) if cell.strip() in _VERSION_COLUMNS}
            kept = [cell for i, cell in enumerate(cells) if i not in dropped]
            line = "|" + "|".join(kept) + "|"
        lines.append(_VERSION.sub("…", _SINCE.sub("", line)))
    return "\n".join(lines) + "\n"


def _read(name: str, *, versions: bool, fold_texts: bool = False) -> Markup:
    try:
        text = (FOLDER / name).read_text(encoding="utf-8")
    except OSError:
        return Markup("")
    return render(text if versions else without_versions(text), fold_texts=fold_texts)


@lru_cache(maxsize=2)
def load(*, versions: bool = True) -> Notices:
    """Fehlt eine Datei, bleibt ihr Abschnitt leer statt eines Fehlers."""
    return Notices(
        own_license(),
        _read(SOFTWARE_LIST, versions=versions),
        _read(THIRD_PARTY, versions=versions, fold_texts=True),
    )

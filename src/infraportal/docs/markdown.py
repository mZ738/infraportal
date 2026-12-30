"""Dokumentation: Markdown als HTML.

Gelesen wird mit markdown-it-py nach CommonMark, dazu Tabellen und Durchgestrichenes. HTML im
Dokument ist abgeschaltet und bleibt
Text. Zwischen Lesen und Ausgeben ändert diese Datei die erkannten Bausteine:

- Überschriften stehen eine Ebene tiefer (``#`` wird ``<h2>``), weil der Name des Dokuments
  die Überschrift der Seite ist, und bekommen einen Anker.
- Links und Bilder zeigen nur auf das, was es im Ordnerbaum gibt (``Resolve``), oder nach
  außen (http, https, mailto). Alles andere bleibt Text.
- ``#``-Verweise (``tasklinks``) werden zu Links mit dem Namen des Eintrags.
- Ein Zitat, das mit ``[!HINWEIS]`` beginnt, wird eine Hinweisbox; ``- [ ]`` ein Kästchen.
- Tabellen: Ausrichtung als Klasse statt als ``style`` (die CSP erlaubt kein Inline-CSS).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.token import Token
from markupsafe import Markup

from ..drawio import DRAWING_SUFFIX
from ..tasklinks import Ref, Resolved, parse, pieces

_MD = MarkdownIt("commonmark", {"html": False, "xhtmlOut": False}).enable(
    ["table", "strikethrough"]
)
_CHECK = re.compile(r"^\[([ xX])\]\s+")
_CALLOUT = re.compile(r"^\[!([A-Za-zÄÖÜäöü]{3,12})\][ \t]*")
CALLOUTS = {
    "hinweis": ("note", "Hinweis"),
    "note": ("note", "Hinweis"),
    "info": ("note", "Hinweis"),
    "tipp": ("tip", "Tipp"),
    "tip": ("tip", "Tipp"),
    "wichtig": ("important", "Wichtig"),
    "important": ("important", "Wichtig"),
    "warnung": ("warning", "Warnung"),
    "warning": ("warning", "Warnung"),
    "achtung": ("caution", "Achtung"),
    "caution": ("caution", "Achtung"),
}
"""Hinweisboxen: ``> [!HINWEIS]`` in der ersten Zeile eines Zitats, deutsch oder wie bei
GitHub. Wert: Klasse und Überschrift."""
_SLUG = re.compile(r"[^a-z0-9äöüß]+")
_EXTERNAL = ("http://", "https://", "mailto:")
_ALIGN = {
    "text-align:left": "align-left",
    "text-align:center": "align-center",
    "text-align:right": "align-right",
}
_BREAKS = ("softbreak", "hardbreak")
_OWN = "infraportal"

Resolve = Callable[[str], str | None]
"""Adresse für ein Ziel im Ordnerbaum (relativ zum Dokument), None wenn es das nicht gibt."""


@dataclass(frozen=True)
class Heading:
    level: int
    anchor: str
    text: str


@dataclass(frozen=True)
class Rendered:
    html: Markup
    headings: tuple[Heading, ...]


def _text(content: str) -> Token:
    return Token("text", "", 0, content=content)


def _raw(html: str, *, block: bool = False) -> Token:
    """Fertiges HTML aus dieser Datei. Aus dem Dokument kommt so etwas nie: HTML ist dort
    abgeschaltet, und was der Parser dennoch so nennt, macht ``_Renderer`` vorher zu Text."""
    kind = "html_block" if block else "html_inline"
    return Token(kind, "", 0, content=html, block=block, meta={_OWN: True})


def _plain(children: list[Token]) -> str:
    parts: list[str] = []
    for child in children:
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type == "image":
            parts.append(_plain(child.children or []))
        elif child.type in _BREAKS:
            parts.append(" ")
    return "".join(parts).strip()


def _drop_prefix(children: list[Token], length: int) -> None:
    """Nimmt die ersten ``length`` Zeichen aus dem Text am Anfang der Zeile."""
    for child in children:
        if length <= 0 or child.type != "text":
            return
        cut = min(length, len(child.content))
        child.content = child.content[cut:]
        length -= cut


class _Renderer:
    def __init__(
        self, known: Mapping[Ref, Resolved], link: Resolve | None, image: Resolve | None
    ) -> None:
        self._known = known
        self._link = link
        self._image = image
        self._anchors: dict[str, int] = {}
        self.headings: list[Heading] = []

    # --- Text in einer Zeile -------------------------------------------------------------

    def _refs(self, content: str) -> list[Token]:
        out: list[Token] = []
        for piece in pieces(content):
            if isinstance(piece, str):
                out.append(_text(piece))
                continue
            written, ref = piece
            found = self._known.get(ref)
            if found is None:
                out.append(_text(written))
                continue
            attrs: dict[str, str | int | float] = {
                "class": "task-ref",
                "href": found.href,
                "title": f"{found.label} {ref.token}",
            }
            out.append(Token("link_open", "a", 1, attrs=attrs))
            out.append(_text(found.name or ref.token))
            out.append(Token("link_close", "a", -1))
        return out

    def _image_token(self, token: Token) -> Token:
        target = str(token.attrGet("src") or "")
        href = self._image(target) if self._image else None
        if href is None:
            return _text(f"![{token.content}]({unquote(target)})")
        token.attrSet("src", href)
        if unquote(target).lower().endswith(DRAWING_SUFFIX):
            token.attrSet("class", "drawing")
        token.attrSet("loading", "lazy")
        return token

    def _harmless(self, child: Token) -> Token:
        if child.type == "image":
            return self._image_token(child)
        if child.type == "html_inline" and not child.meta.get(_OWN):
            return _text(child.content)
        return child

    def inline(self, children: list[Token]) -> list[Token]:
        out: list[Token] = []
        index = 0
        while index < len(children):
            child = children[index]
            index += 1
            if child.type == "text":
                out.extend(self._refs(child.content))
            elif child.type == "link_open":
                end = index
                while end < len(children) and children[end].type != "link_close":
                    end += 1
                out.extend(self._link_tokens(child, children[index:end]))
                index = end + 1
            else:
                out.append(self._harmless(child))
        return out

    def _link_tokens(self, opening: Token, label: list[Token]) -> list[Token]:
        """Der Text eines Links wird nicht nach ``#``-Verweisen durchsucht: Ein Link im Link
        wäre kein gültiges HTML."""
        target = str(opening.attrGet("href") or "")
        shown = [self._harmless(child) for child in label]
        if target.lower().startswith(_EXTERNAL):
            opening.attrSet("rel", "noopener noreferrer")
            return [opening, *shown, Token("link_close", "a", -1)]
        href = self._link(target) if self._link else None
        if href is not None:
            opening.attrSet("href", href)
            return [opening, *shown, Token("link_close", "a", -1)]
        if opening.markup == "autolink":
            return shown
        return [_text("["), *shown, _text(f"]({unquote(target)})")]

    # --- Blöcke --------------------------------------------------------------------------

    def _anchor(self, text: str) -> str:
        slug = _SLUG.sub("-", text.lower()).strip("-") or "abschnitt"
        count = self._anchors.get(slug, 0) + 1
        self._anchors[slug] = count
        return f"h-{slug}" if count == 1 else f"h-{slug}-{count}"

    def _callout(self, tokens: list[Token], index: int) -> tuple[list[Token], int] | None:
        """Ein Zitat ab ``index`` als Hinweisbox: die neuen Bausteine und die Stelle hinter dem
        Zitat; None, wenn es ein gewöhnliches Zitat ist."""
        if index + 2 >= len(tokens) or tokens[index + 1].type != "paragraph_open":
            return None
        first = tokens[index + 2]
        match = _CALLOUT.match(first.content)
        kind = CALLOUTS.get(match.group(1).casefold()) if match else None
        if match is None or kind is None:
            return None
        end = index + 1
        while not (
            tokens[end].type == "blockquote_close" and tokens[end].level == tokens[index].level
        ):
            end += 1
        children = first.children or []
        _drop_prefix(children, match.end())
        split = next((n for n, c in enumerate(children) if c.type in _BREAKS), len(children))
        title, rest = children[:split], children[split + 1 :]
        if not _plain(title):
            title = [_text(kind[1])]
        out = [
            _raw(f'<div class="callout callout-{kind[0]}" role="note">\n', block=True),
            Token("paragraph_open", "p", 1, attrs={"class": "callout-title"}),
            Token("inline", "", 0, children=self.inline(title)),
            Token("paragraph_close", "p", -1),
        ]
        body = tokens[index + 4 : end]
        if rest:
            first.children = rest
            body = [tokens[index + 1], first, tokens[index + 3], *body]
        out.extend(self.blocks(body))
        out.append(_raw("</div>\n", block=True))
        return out, end + 1

    def blocks(self, tokens: list[Token]) -> list[Token]:
        out: list[Token] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if token.type == "html_block" and not token.meta.get(_OWN):
                out.append(_text(token.content))
            elif token.type == "blockquote_open":
                box = self._callout(tokens, index - 1)
                if box is None:
                    out.append(token)
                else:
                    out.extend(box[0])
                    index = box[1]
            elif token.type in ("heading_open", "heading_close"):
                level = min(int(token.tag[1:]) + 1, 6)
                token.tag = f"h{level}"
                if token.type == "heading_open":
                    title = _plain(tokens[index].children or [])
                    anchor = self._anchor(title)
                    token.attrSet("id", anchor)
                    self.headings.append(Heading(level, anchor, title))
                out.append(token)
            elif token.type == "list_item_open":
                self._check(token, tokens, index)
                out.append(token)
            elif token.type == "table_open":
                out.extend((_raw('<div class="table-wrap">\n', block=True), token))
            elif token.type == "table_close":
                out.extend((token, _raw("</div>\n", block=True)))
            elif token.type in ("th_open", "td_open"):
                align = _ALIGN.get(str(token.attrs.pop("style", "")).replace(" ", ""))
                if align:
                    token.attrSet("class", align)
                if token.type == "th_open":
                    token.attrSet("scope", "col")
                out.append(token)
            elif token.type == "inline":
                token.children = self.inline(token.children or [])
                out.append(token)
            else:
                out.append(token)
        return out

    @staticmethod
    def _check(item: Token, tokens: list[Token], index: int) -> None:
        """``- [ ]`` und ``- [x]``: ein Kästchen zum Lesen, kein Formularfeld."""
        if index + 1 >= len(tokens) or tokens[index + 1].type != "inline":
            return
        line = tokens[index + 1]
        match = _CHECK.match(line.content)
        if match is None:
            return
        done = match.group(1) != " "
        children = line.children or []
        _drop_prefix(children, match.end())
        box = f'<span title="{"erledigt" if done else "offen"}">{"☑" if done else "☐"}</span> '
        line.children = [_raw(box), *children]
        item.attrSet("class", "check")


def tokens(text: str) -> list[Token]:
    """Die erkannten Bausteine eines Dokuments, unverändert (für ``readability``)."""
    return _MD.parse(text, {})


def references(text: str) -> list[Ref]:
    """Die ``#``-Verweise eines Dokuments (ohne die in Code)."""
    return parse(text)


def render(
    text: str,
    known: Mapping[Ref, Resolved] | None = None,
    *,
    link: Resolve | None = None,
    image: Resolve | None = None,
) -> Rendered:
    """``known`` sind die aufgelösten Verweise (``RefNames.lookup``); alle anderen bleiben Text."""
    renderer = _Renderer(known or {}, link, image)
    tokens = renderer.blocks(_MD.parse(text, {}))
    html = _MD.renderer.render(tokens, _MD.options, {})
    # HTML im Dokument ist abgeschaltet; rohes HTML erzeugt nur diese Datei (``_raw``).
    return Rendered(Markup(html), tuple(renderer.headings))  # noqa: S704

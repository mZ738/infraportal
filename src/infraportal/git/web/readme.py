"""Git: die README eines Ordners unter der Dateiliste (seit 3.56.0).

Markdown ohne HTML: Was im Repository steht, wird nie als Markup der Seite übernommen.
Relative Links zeigen auf die Dateien des Repositorys, Bilder auf deren Rohinhalt.
"""

from __future__ import annotations

import posixpath
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from markdown_it import MarkdownIt
from markupsafe import Markup

from ..repository import RepoRow
from ..store import Entry
from .common import href

if TYPE_CHECKING:
    from .refs import Linker

NAMES = ("readme.md", "readme.markdown", "readme.txt", "readme")
"""In dieser Reihenfolge; Groß- und Kleinschreibung zählt nicht."""
_MARKDOWN = (".md", ".markdown")


def pick(entries: Sequence[Entry]) -> Entry | None:
    """Die README unter den Einträgen eines Ordners, sonst None."""
    files = {item.name.casefold(): item for item in entries if not item.is_dir and not item.kind}
    for name in NAMES:
        if name in files:
            return files[name]
    return None


def is_markdown(entry: Entry) -> bool:
    return entry.name.casefold().endswith(_MARKDOWN)


def _target(raw: str, base: Sequence[str]) -> tuple[str, ...] | None:
    """Pfad im Repository für einen relativen Link, sonst None (Adresse, Anker, außerhalb)."""
    if not raw or raw.startswith(("#", "/", "\\")) or ":" in raw.split("/")[0]:
        return None
    path = raw.split("#")[0].split("?")[0]
    if not path:
        return None
    joined = posixpath.normpath(posixpath.join("/".join(base), path))
    if joined.startswith("..") or joined == ".":
        return None
    return tuple(part for part in joined.split("/") if part and part != ".")


def render(
    text: str,
    repo: RepoRow,
    base: Sequence[str],
    at: str | None,
    refs: Linker | None = None,
) -> Markup:
    """Markdown als HTML; Links und Bilder relativ zum Ordner ``base``. Mit ``refs``
    werden ``#``-Verweise zu Links (seit 3.56.0, Merge Requests)."""
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    tokens = md.parse(text)

    def fix(items: Sequence[Any]) -> None:
        for token in items:
            if refs is not None and token.type == "inline" and token.children:
                token.children = refs.tokens(token.children)
            if token.children:
                fix(token.children)
            attr = "href" if token.type == "link_open" else "src" if token.type == "image" else ""
            if not attr:
                continue
            parts = _target(str(token.attrGet(attr) or ""), base)
            if parts is None:
                continue
            if attr == "src":
                token.attrSet(attr, href(repo, "raw", parts, at))
            else:
                anchor = str(token.attrGet(attr)).partition("#")[2]
                page = "tree" if raw_is_folder(str(token.attrGet(attr))) else "blob"
                token.attrSet(attr, href(repo, page, parts, at) + (f"#{anchor}" if anchor else ""))

    fix(tokens)
    return Markup(md.renderer.render(tokens, md.options, {}))  # noqa: S704 - html ist aus


def raw_is_folder(raw: str) -> bool:
    """Ein Link auf einen Ordner endet mit einem Schrägstrich; die Blob-Seite leitet sonst um."""
    return raw.split("#")[0].split("?")[0].endswith("/")

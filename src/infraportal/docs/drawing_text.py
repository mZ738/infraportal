"""Beschriftungen einer Zeichnung aus der Fassung, die draw.io im PNG mitspeichert.

Das ist der Text, wie er geschrieben wurde. Die Texterkennung verliert bei Zeichnungen Text an
Pfeilen und verwechselt Zeichen in Servernamen.
"""

from __future__ import annotations

import base64
import binascii
import zlib
from html.parser import HTMLParser
from typing import override
from urllib.parse import unquote
from xml.etree import ElementTree

from ..drawio import drawing_source

MAX_XML_BYTES = 20 * 1024 * 1024
_BREAKS = frozenset({"br", "div", "p", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "hr"})
_SILENT = frozenset({"style", "script"})


class _Plain(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._silent = 0

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BREAKS:
            self.parts.append(" ")
        self._silent += tag in _SILENT

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in _BREAKS:
            self.parts.append(" ")
        self._silent -= tag in _SILENT

    @override
    def handle_data(self, data: str) -> None:
        if self._silent <= 0:
            self.parts.append(data)


def _plain(label: str) -> str:
    parser = _Plain()
    parser.feed(label)
    parser.close()
    return " ".join("".join(parser.parts).split())


def _parse(xml: str) -> ElementTree.Element | None:
    # draw.io schreibt weder DTD noch Entitäten; damit gibt es auch keine, die sich aufblähen.
    if len(xml) > MAX_XML_BYTES or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        return None
    try:
        return ElementTree.fromstring(xml)  # noqa: S314 - DTD und Entitäten oben ausgeschlossen
    except ElementTree.ParseError:
        return None


def _packed(text: str) -> ElementTree.Element | None:
    """Eine Seite in der gepackten Schreibweise: Base64, Deflate, Prozent-Kodierung."""
    try:
        unpack = zlib.decompressobj(-zlib.MAX_WBITS)
        data = unpack.decompress(base64.b64decode(text, validate=True), MAX_XML_BYTES)
        return _parse(unquote(data.decode("utf-8")))
    except (binascii.Error, zlib.error, ValueError):
        return None


def drawing_text(data: bytes) -> str:
    """Eine Zeile je Beschriftung, dazu die Namen der Seiten, wenn es mehrere sind; leer, wenn
    ``data`` keine lesbare Zeichnung ist."""
    source = drawing_source(data)
    root = _parse(source) if source else None
    if root is None:
        return ""
    pages = list(root.iter("diagram")) or [root]
    lines: list[str] = []
    for page in pages:
        if len(pages) > 1 and page.get("name"):
            lines.append(_plain(page.get("name", "")))
        body = page if len(page) or not (page.text or "").strip() else _packed(page.text or "")
        if body is None:
            continue
        for node in body.iter():
            # Eine Form mit eigenen Angaben trägt den Text am umgebenden Element als ``label``.
            line = _plain(node.get("value" if node.tag == "mxCell" else "label") or "")
            if line:
                lines.append(line)
    return "\n".join(dict.fromkeys(lines))

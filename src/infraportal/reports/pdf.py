"""Management-Summary als PDF-Datei (seit 3.68.0), für den Anhang des Berichts-Abos.

Die Seiten der Berichte werden weiter über den Druckdialog des Browsers zur PDF. Das Abo braucht
aber eine Datei, die das Portal selbst erzeugt. Die Summary ist nur Text und farbige Punkte;
dafür reicht ein kleiner Schreiber nach PDF 1.4 mit den Standardschriften Helvetica und
Helvetica-Bold (WinAnsi, deckt die deutschen Umlaute und „“ ab). Keine neue Abhängigkeit.

Was WinAnsi nicht kennt (z. B. Pfeile), ersetzt ``_text`` durch Ähnliches; Zeilen bricht der
Schreiber nach der geschätzten Breite um (Helvetica, im Mittel eine halbe Schriftgröße je
Zeichen), nicht exakt.
"""

from __future__ import annotations

import textwrap
import zlib
from dataclasses import dataclass, field

from ..team_term import TERM
from .summary import ACT, NONE, OK, RULES, WATCH, Summary

PAGE_WIDTH, PAGE_HEIGHT = 595, 842
"""A4 in Punkt."""
MARGIN = 56
BOTTOM = 64
COLORS = {
    OK: (0.16, 0.52, 0.27),
    WATCH: (0.80, 0.55, 0.05),
    ACT: (0.76, 0.15, 0.15),
    NONE: (0.55, 0.55, 0.55),
}
_REPLACE = {
    "↗": "+",
    "↘": "-",
    "→": "=",
    chr(0x2212): "-",
    "✓": "",
    "✕": "",
    chr(0x202F): " ",
    chr(0x00A0): " ",
}


def _text(value: str) -> bytes:
    """Text als PDF-String in WinAnsi, mit Escapes."""
    for old, new in _REPLACE.items():
        value = value.replace(old, new)
    raw = value.encode("cp1252", errors="replace")
    return b"(" + raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


@dataclass
class _Page:
    ops: list[bytes] = field(default_factory=list)
    links: list[tuple[float, float, float, float, str]] = field(default_factory=list)


class _Writer:
    def __init__(self) -> None:
        self.pages: list[_Page] = [_Page()]
        self.y = PAGE_HEIGHT - MARGIN

    @property
    def page(self) -> _Page:
        return self.pages[-1]

    def room(self, height: float) -> None:
        if self.y - height < BOTTOM:
            self.pages.append(_Page())
            self.y = PAGE_HEIGHT - MARGIN

    def line(
        self,
        value: str,
        *,
        size: float = 10,
        bold: bool = False,
        x: float = MARGIN,
        gray: float = 0.0,
        link: str = "",
    ) -> None:
        self.room(size * 1.5)
        self.y -= size * 1.4
        font = b"/F2" if bold else b"/F1"
        self.page.ops.append(
            b"BT %s %.1f Tf %.2f g %.1f %.1f Td %s Tj ET"
            % (font, size, gray, x, self.y, _text(value))
        )
        if link:
            width = len(value) * size * 0.5
            self.page.links.append((x, self.y - 2, x + width, self.y + size, link))

    def para(self, value: str, *, size: float = 10, x: float = MARGIN, gray: float = 0.0) -> None:
        chars = int((PAGE_WIDTH - MARGIN - x) / (size * 0.5))
        for part in textwrap.wrap(value, chars) or [""]:
            self.line(part, size=size, x=x, gray=gray)

    def light(self, light: str, title: str, *, size: float = 12) -> None:
        """Ein farbiger Punkt, daneben der Titel (fett): die Farbe ist nie allein."""
        self.room(size * 1.8)
        self.y -= size * 1.6
        r, g, b = COLORS[light]
        cx, cy, radius = MARGIN + size * 0.45, self.y + size * 0.33, size * 0.45
        k = radius * 0.5523
        self.page.ops.append(
            b"%.2f %.2f %.2f rg %.1f %.1f m %.1f %.1f %.1f %.1f %.1f %.1f c"
            b" %.1f %.1f %.1f %.1f %.1f %.1f c %.1f %.1f %.1f %.1f %.1f %.1f c"
            b" %.1f %.1f %.1f %.1f %.1f %.1f c f"
            % (
                r,
                g,
                b,
                cx + radius,
                cy,
                cx + radius,
                cy + k,
                cx + k,
                cy + radius,
                cx,
                cy + radius,
                cx - k,
                cy + radius,
                cx - radius,
                cy + k,
                cx - radius,
                cy,
                cx - radius,
                cy - k,
                cx - k,
                cy - radius,
                cx,
                cy - radius,
                cx + k,
                cy - radius,
                cx + radius,
                cy - k,
                cx + radius,
                cy,
            )
        )
        self.page.ops.append(
            b"BT /F2 %.1f Tf 0 g %.1f %.1f Td %s Tj ET"
            % (size, MARGIN + size * 1.4, self.y, _text(title))
        )

    def gap(self, height: float) -> None:
        self.y -= height

    def bytes(self) -> bytes:
        objects: list[bytes] = []
        count = len(self.pages)
        first_page = 5
        kids = b" ".join(b"%d 0 R" % (first_page + 2 * i) for i in range(count))
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        objects.append(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, count))
        objects.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        )
        objects.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold"
            b" /Encoding /WinAnsiEncoding >>"
        )
        annotations: list[bytes] = []
        for index, page in enumerate(self.pages):
            stream = zlib.compress(b"\n".join(page.ops))
            content = first_page + 2 * index + 1
            annots = b""
            if page.links:
                refs = []
                for x1, y1, x2, y2, uri in page.links:
                    annotations.append(
                        b"<< /Type /Annot /Subtype /Link /Rect [%.1f %.1f %.1f %.1f]"
                        b" /Border [0 0 0] /A << /S /URI /URI %s >> >>"
                        % (x1, y1, x2, y2, _text(uri))
                    )
                    refs.append(b"%d 0 R" % (first_page + 2 * count + len(annotations) - 1))
                annots = b" /Annots [%s]" % b" ".join(refs)
            objects.append(
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d]"
                b" /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R%s >>"
                % (PAGE_WIDTH, PAGE_HEIGHT, content, annots)
            )
            objects.append(
                b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream"
                % (len(stream), stream)
            )
        objects.extend(annotations)
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        for offset in offsets:
            out += b"%010d 00000 n \n" % offset
        out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
            len(objects) + 1,
            xref,
        )
        return bytes(out)


def render(
    summary: Summary,
    *,
    portal_title: str,
    link: str,
    created: str,
    note: tuple[str, str] | None = None,
) -> bytes:
    """Die Summary als PDF: Kopf, Gesamtampel, je Bereich Ampel und Sätze, Regeln, Link.
    ``note``: Anmerkung zum Zeitraum als Text und „Name, Zeitpunkt“."""
    period = summary.period
    out = _Writer()
    out.line(portal_title, size=10, gray=0.4)
    out.line(f"Management-Summary {period.title}", size=20, bold=True)
    scope = f", {TERM.one} {summary.team}" if summary.team else ""
    out.line(
        f"{period.first:%d.%m.%Y} bis {period.last:%d.%m.%Y}{scope}. Stand {created}.",
        size=10,
        gray=0.4,
    )
    out.gap(10)
    out.light(summary.light, f"Gesamt: {summary.light_title}", size=14)
    out.para(summary.headline, x=MARGIN + 20)
    if note:
        out.gap(8)
        out.line("Anmerkung", size=11, bold=True)
        for part in note[0].split("\n"):
            out.para(part)
        out.para(note[1], size=9, gray=0.4)
    out.gap(8)
    for area in summary.areas:
        value = f" · {area.figure}" if area.figure else ""
        out.light(area.light, f"{area.title}: {area.light_title}{value}")
        for sentence in area.sentences:
            out.para(sentence, x=MARGIN + 17)
    for hint in summary.notes:
        out.gap(6)
        out.para(hint, size=9, gray=0.4)
    out.gap(12)
    out.line("So wird bewertet", size=11, bold=True)
    shown = {area.app for area in summary.areas}
    for app, title, rule in RULES:
        if app in shown:
            out.para(f"{title}: {rule}", size=9, gray=0.25)
    if link:
        out.gap(10)
        out.line("Im Portal ansehen:", size=9, gray=0.4)
        out.line(link, size=9, link=link)
    return out.bytes()

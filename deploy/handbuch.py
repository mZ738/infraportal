"""Erzeugt das Betriebshandbuch als PDF aus den Markdown-Dateien des Repositorys.

    python deploy/handbuch.py                      # build/betriebshandbuch.pdf
    python deploy/handbuch.py --output <Datei>     # anderes Ziel (Paketbau)
    python deploy/handbuch.py --list               # Gliederung ausgeben, kein PDF

Aufbau und Reihenfolge stehen in docs/betriebshandbuch/handbuch.json. Jedes Kapitel ist eine
Markdown-Datei, die es im Repository ohnehin gibt (docs/, deploy/), oder ein erzeugtes Kapitel
(Einstellungen aus dem Programm, siehe deploy/handbuch_einstellungen.py). Das Handbuch hat damit
keinen eigenen Text, der neben der Dokumentation veralten könnte.

Werkzeuge: markdown-it-py (ohnehin Abhängigkeit des Portals) und fpdf2 mit den Schriften unter
deploy/handbuch/fonts (deploy/handbuch/requirements.txt). Das PDF entsteht beim
Paketbau und wird nicht eingecheckt. Gleiche Quellen ergeben dieselbe Datei: Das Datum im PDF
ist das des Release im CHANGELOG.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "docs" / "betriebshandbuch" / "handbuch.json"
FONTS = ROOT / "deploy" / "handbuch" / "fonts"
DEFAULT_OUTPUT = ROOT / "build" / "betriebshandbuch.pdf"
PRODUCT = "Infrastruktur-Portal"

CODE_WIDTH = 96
"""Zeichen je Zeile in Codeblöcken; längere Zeilen werden umbrochen und mit ↪ fortgesetzt."""
TOC_DEPTH = 3
"""Tiefe des Inhaltsverzeichnisses: 1 Teil, 2 Kapitel, 3 Abschnitt."""
TOC_LINE = 5.2
BODY_SIZE = 9.5
TABLE_SIZE = 7.5
CODE_SIZE = 7.2
CODE_LINE = 3.5

INK = "#1b2733"
ACCENT = "#1f4e79"
MUTED = "#5b6770"


@dataclass
class Chapter:
    number: int
    title: str
    source: str
    """Pfad der Markdown-Datei ab Repository oder ``erzeugt:<Name>``."""
    markdown: str
    part: str


@dataclass
class Part:
    letter: str
    title: str
    intro: str
    chapters: list[Chapter] = field(default_factory=list)


def portal_version() -> str:
    text = (ROOT / "src" / "infraportal" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise SystemExit("Version in src/infraportal/__init__.py nicht gefunden")
    return match[1]


def release_date(version: str) -> datetime:
    """Datum des Release aus dem CHANGELOG; daraus wird das feste Datum im PDF."""
    text = (ROOT / "src" / "infraportal" / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(
        rf"^## \[{re.escape(version)}\] - (\d{{4}})-(\d{{2}})-(\d{{2}})", text, re.MULTILINE
    )
    if not match:
        raise SystemExit(f"CHANGELOG.md nennt kein Datum für {version}")
    return datetime(int(match[1]), int(match[2]), int(match[3]), 12, 0, tzinfo=UTC)


def _generated(name: str) -> str:
    if name == "einstellungen":
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import handbuch_einstellungen

        return handbuch_einstellungen.render()
    raise SystemExit(f"handbuch.json: unbekanntes erzeugtes Kapitel {name!r}")


def _first_heading(markdown: str, source: str) -> str:
    match = re.search(r"^# (.+)$", markdown, re.MULTILINE)
    if not match:
        raise SystemExit(f"{source}: keine Überschrift der ersten Ebene")
    return match[1].strip()


def load() -> list[Part]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    parts = []
    number = 0
    for index, entry in enumerate(manifest["teile"]):
        part = Part(chr(ord("A") + index), entry["titel"], entry.get("einleitung", ""))
        for item in entry["kapitel"]:
            number += 1
            if "erzeugt" in item:
                source = f"erzeugt:{item['erzeugt']}"
                markdown = _generated(item["erzeugt"])
            else:
                source = item["datei"]
                path = ROOT / source
                if not path.is_file():
                    raise SystemExit(f"handbuch.json: {source} gibt es nicht")
                markdown = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            title = item.get("titel") or _first_heading(markdown, source)
            part.chapters.append(Chapter(number, title, source, markdown, part.title))
        parts.append(part)
    return parts


# --- Markdown nach HTML ---------------------------------------------------------------------


def _wrap_code(text: str) -> str:
    lines = []
    for line in text.rstrip("\n").split("\n"):
        while len(line) > CODE_WIDTH:
            cut = line.rfind(" ", CODE_WIDTH // 2, CODE_WIDTH)
            cut = cut if cut > 0 else CODE_WIDTH
            lines.append(line[:cut])
            line = "  ↪ " + line[cut:].lstrip()
        lines.append(line)
    return "\n".join(lines) + "\n"


def _text_of(token) -> str:
    return token.content if token.children is None else "".join(c.content for c in token.children)


def _column_widths(tokens: list, start: int) -> list[int]:
    """Spaltenbreiten in Prozent nach dem Inhalt.

    Jede Spalte bekommt zuerst so viel, dass ihr längstes Wort (bis 16 Zeichen) nicht mitten
    im Wort umbricht; der Rest verteilt sich nach der Länge der Texte.
    """
    lengths: list[list[int]] = []
    words: list[int] = []
    column = 0
    for token in tokens[start:]:
        if token.type == "table_close":
            break
        if token.type == "tr_open":
            column = 0
        elif token.type == "inline":
            text = " ".join(_text_of(token).split())
            if column >= len(lengths):
                lengths.append([])
                words.append(0)
            lengths[column].append(min(len(text), 90))
            words[column] = max(words[column], *(len(word) for word in text.split()), 0)
            column += 1
    # Ein Zeichen der Tabellenschrift braucht knapp 1 % der Satzbreite, dazu der Innenabstand.
    floors = [min(word, 16) * 0.95 + 2.5 for word in words]
    scale = min(1.0, 100 / sum(floors)) if floors else 1.0
    floors = [floor * scale for floor in floors]
    weights = [sum(sizes) / len(sizes) + max(sizes) * 0.35 for sizes in lengths]
    spare = max(0.0, 100 - sum(floors))
    total = sum(weights) or 1
    pairs = zip(floors, weights, strict=True)
    widths = [round(floor + spare * weight / total) for floor, weight in pairs]
    widths[widths.index(max(widths))] += 100 - sum(widths)
    return widths


@dataclass
class Table:
    widths: list[int]
    rows: list[list[tuple[str, str]]]
    """Je Zelle Text und, wenn die Zelle genau ein Link ist, dessen Ziel."""


def _cell_of(token) -> tuple[str, str]:
    children = token.children or []
    links = [str(c.attrGet("href") or "") for c in children if c.type == "link_open"]
    visible = [c for c in children if c.type not in ("link_open", "link_close")]
    text = "".join(c.content if c.type != "softbreak" else " " for c in visible)
    inside_link = len(links) == 1 and children[0].type == "link_open"
    whole = inside_link and children[-1].type == "link_close"
    return " ".join(text.split()), (links[0] if whole else "")


class Converter:
    """Wandelt die Dateien in HTML, das fpdf2 setzen kann, und löst Verweise auf."""

    def __init__(self, parts: list[Part]) -> None:
        from markdown_it import MarkdownIt

        self.md = MarkdownIt("commonmark").enable("table")
        self.by_source = {c.source: c for part in parts for c in part.chapters}

    def _link_note(self, chapter: Chapter, href: str) -> str | None:
        """Text, der einen Verweis auf eine Datei ersetzt; None lässt den Link stehen."""
        if re.match(r"[a-z][a-z0-9+.-]*:", href):
            return None
        target = href.split("#", 1)[0]
        if not target:
            return ""
        base = (ROOT / chapter.source).parent if ":" not in chapter.source else ROOT
        try:
            relative = (base / target).resolve().relative_to(ROOT).as_posix()
        except ValueError:
            return ""
        other = self.by_source.get(relative)
        if other is None:
            return f" (im Repository: {relative})"
        if other is chapter:
            return ""
        return f" (Kapitel {other.number} „{other.title}“)"

    def tokens(self, chapter: Chapter) -> list:
        from markdown_it.token import Token

        tokens = self.md.parse(chapter.markdown)
        result = []
        skip_title = True
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token.type in ("html_block",):
                index += 1
                continue
            if token.type == "heading_open" and token.tag == "h1" and skip_title:
                # Die Überschrift des Kapitels setzt das Handbuch selbst, mit Nummer.
                skip_title = False
                index += 3
                continue
            if token.type in ("heading_open", "heading_close"):
                token.tag = f"h{min(6, int(token.tag[1]) + 1)}"
                if token.type == "heading_open":
                    # Reiner Text: fpdf2 macht aus einer Überschrift mit Auszeichnung (Code,
                    # fett) mehrere Einträge der Gliederung.
                    title = Token("text", "", 0)
                    title.content = _text_of(tokens[index + 1])
                    tokens[index + 1].children = [title]
            elif token.type == "fence" or token.type == "code_block":
                token.content = _wrap_code(token.content)
                token.info = ""
            if token.type == "paragraph_open":
                token.attrs = {"line-height": "1.3"}
            if token.type == "inline" and token.children:
                children = []
                pending: list[str | None] = []
                for child in token.children:
                    if child.type in ("html_inline", "image"):
                        continue
                    if child.type == "link_open":
                        note = self._link_note(chapter, str(child.attrGet("href") or ""))
                        shown = "".join(
                            c.content for c in token.children[token.children.index(child) + 1 :]
                        ).split(")")[0]
                        if note and note.startswith(" (im Repository: ") and note[17:-1] in shown:
                            note = ""
                        pending.append(note)
                        if note is None:
                            children.append(child)
                        continue
                    if child.type == "link_close":
                        note = pending.pop() if pending else None
                        if note is None:
                            children.append(child)
                        elif note:
                            extra = Token("text", "", 0)
                            extra.content = note
                            children.append(extra)
                        continue
                    children.append(child)
                token.children = children
            result.append(token)
            index += 1
        return result

    def segments(self, chapter: Chapter) -> list[tuple[str, object]]:
        """Der Inhalt in Stücken: ``("text", html)``, ``("table", Table)``, ``("code", str)``.

        Tabellen setzt das Handbuch selbst: fpdf2 nimmt in einer HTML-Zelle keine weiteren
        Auszeichnungen an (``NotImplementedError`` bei ``<code>`` in ``<td>``, Stand 2.9.0).
        """
        from markdown_it.token import Token

        tokens = self.tokens(chapter)
        found: list[tuple[str, list]] = []
        inside = False
        nested: list[list[str]] | None = None
        for index, token in enumerate(tokens):
            # Eine Tabelle in einem Listenpunkt kann die Liste nicht unterbrechen: Sie wird zu
            # einem Absatz je Zeile, „Spalte: Wert“.
            if token.type == "table_open" and token.level > 0:
                nested = []
                continue
            if nested is not None:
                if token.type == "tr_open":
                    nested.append([])
                elif token.type == "inline":
                    nested[-1].append(_cell_of(token)[0])
                elif token.type == "table_close":
                    head, *body = nested
                    block = Token("html_block", "", 0)
                    block.content = "".join(
                        "<p>"
                        + " · ".join(
                            f"<b>{html.escape(name)}:</b> {html.escape(value)}"
                            for name, value in zip(head, row, strict=False)
                            if value
                        )
                        + "</p>"
                        for row in body
                    )
                    found[-1][1].append(block)
                    nested = None
                continue
            if token.type == "table_open":
                inside = True
                found.append(("table", [_column_widths(tokens, index)]))
                continue
            if token.type == "table_close":
                inside = False
                continue
            if inside:
                rows = found[-1][1]
                if token.type == "tr_open":
                    rows.append([])
                elif token.type == "inline":
                    rows[-1].append(_cell_of(token))
                continue
            # Codeblöcke außerhalb von Listen setzt das Handbuch selbst: fpdf2 gibt ``<pre>``
            # keinen eigenen Zeilenabstand, die Zeilen berühren sich.
            if token.type in ("fence", "code_block") and token.level == 0:
                found.append(("code", [token.content]))
                continue
            if not found or found[-1][0] != "text":
                found.append(("text", []))
            found[-1][1].append(token)
        result: list[tuple[str, object]] = []
        for kind, group in found:
            if kind == "table":
                result.append((kind, Table(group[0], group[1:])))
            elif kind == "code":
                result.append((kind, group[0]))
            else:
                result.append((kind, self.md.renderer.render(group, self.md.options, {})))
        return result

    def headings(self, chapter: Chapter) -> list[tuple[int, str]]:
        """Ebene (nach dem Einrücken unter das Kapitel) und Text jeder Überschrift."""
        tokens = self.tokens(chapter)
        return [
            (int(token.tag[1]), _text_of(tokens[index + 1]))
            for index, token in enumerate(tokens)
            if token.type == "heading_open"
        ]


# --- PDF ------------------------------------------------------------------------------------


class _Glyphs(logging.Handler):
    """Sammelt Zeichen, die keine der Schriften kennt; sie fehlten sonst still im PDF."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def build(output: Path) -> dict[str, int]:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos
    from fpdf.fonts import FontFace, TextStyle

    parts = load()
    converter = Converter(parts)
    version = portal_version()
    released = release_date(version)
    stand = released.strftime("%d.%m.%Y")

    expected = []
    for part in parts:
        expected.append(f"Teil {part.letter}: {part.title}")
        for chapter in part.chapters:
            expected.append(f"{chapter.number} {chapter.title}")
            expected += [name for level, name in converter.headings(chapter) if level <= TOC_DEPTH]
    entries = len(expected)

    class Handbuch(FPDF):
        running = ""

        def header(self) -> None:
            if self.page_no() == 1:
                return
            self.set_font("DejaVu", "", 7.5)
            self.set_text_color(MUTED)
            self.set_y(9)
            self.cell(0, 4, f"Betriebshandbuch {PRODUCT} {version}")
            self.set_x(self.l_margin)
            self.cell(0, 4, self.running, align="R")
            self.set_draw_color("#c9d1d9")
            self.set_line_width(0.2)
            self.line(self.l_margin, 14, self.w - self.r_margin, 14)
            self.set_text_color(INK)
            self.set_y(self.t_margin)

        def footer(self) -> None:
            if self.page_no() == 1:
                return
            self.set_y(-12)
            self.set_font("DejaVu", "", 7.5)
            self.set_text_color(MUTED)
            self.cell(0, 4, f"Stand {stand}")
            self.set_x(self.l_margin)
            self.cell(0, 4, f"Seite {self.page_no()}", align="R")
            self.set_text_color(INK)

    pdf = Handbuch(format="A4", unit="mm")
    glyphs = _Glyphs()
    logging.getLogger("fpdf").addHandler(glyphs)
    pdf.set_margins(20, 20, 18)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_font("DejaVu", "", FONTS / "DejaVuSans.ttf")
    pdf.add_font("DejaVu", "B", FONTS / "DejaVuSans-Bold.ttf")
    pdf.add_font("DejaVu", "I", FONTS / "DejaVuSans-Oblique.ttf")
    pdf.add_font("DejaVu", "BI", FONTS / "DejaVuSans-Bold.ttf")
    for style in ("", "B", "I", "BI"):
        pdf.add_font("DejaVuMono", style, FONTS / "DejaVuSansMono.ttf")
    pdf.set_title(f"Betriebshandbuch {PRODUCT} {version}")
    pdf.set_subject("Installation, Betrieb, Sicherung, Update und Störungsbehebung")
    pdf.set_author(PRODUCT)
    pdf.set_creator("deploy/handbuch.py")
    pdf.set_lang("de-DE")
    pdf.set_creation_date(released)

    def heading(size: float, top: float, bottom: float) -> TextStyle:
        return TextStyle(
            font_family="DejaVu",
            font_style="B",
            font_size_pt=size,
            color=ACCENT,
            t_margin=top,
            b_margin=bottom,
        )

    styles = {
        "h1": heading(22, 0, 1.5),
        "h2": heading(17, 2, 1.2),
        "h3": heading(13, 5, 1.5),
        "h4": heading(11, 4, 1),
        "h5": heading(10, 3, 1),
        "h6": heading(9.5, 3, 1),
        "a": FontFace(color="#1a56a8"),
        "code": FontFace(family="DejaVuMono", size_pt=BODY_SIZE - 1, color="#7a1f3d"),
        "pre": TextStyle(
            font_family="DejaVuMono", font_size_pt=7.2, color="#22303c", t_margin=2, b_margin=2
        ),
        "blockquote": TextStyle(color=MUTED, t_margin=2, b_margin=2, l_margin=6),
    }

    def write(markup: str, size: float = BODY_SIZE) -> None:
        pdf.set_font("DejaVu", "", size)
        pdf.set_text_color(INK)
        pdf.write_html(markup, tag_styles=styles, ul_bullet_char="•", font_family="DejaVu")

    def write_table(table: Table) -> None:
        pdf.set_font("DejaVu", "", TABLE_SIZE)
        pdf.set_text_color(INK)
        pdf.set_draw_color("#c9d1d9")
        pdf.set_fill_color("#ffffff")
        pdf.set_line_width(0.15)
        pdf.ln(1)
        with pdf.table(
            col_widths=tuple(table.widths),
            text_align="LEFT",
            line_height=3.7,
            padding=(1.1, 1.2),
            borders_layout="HORIZONTAL_LINES",
            headings_style=FontFace(emphasis="BOLD", color=ACCENT, fill_color="#eef2f6"),
            v_align="T",
        ) as grid:
            for cells in table.rows:
                row = grid.row()
                for text, link in cells:
                    row.cell(text, link=link or None)
                for _ in range(len(table.widths) - len(cells)):
                    row.cell("")
        pdf.ln(2)

    def write_code(text: str) -> None:
        pdf.set_font("DejaVuMono", "", CODE_SIZE)
        pdf.set_text_color("#22303c")
        pdf.set_fill_color("#f3f5f7")
        pdf.ln(1.5)
        pdf.multi_cell(
            0,
            CODE_LINE,
            text.rstrip(),
            fill=True,
            padding=(1.5, 2),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        pdf.ln(2.5)

    # Titelseite
    pdf.add_page()
    pdf.set_fill_color(ACCENT)
    pdf.rect(0, 0, pdf.w, 96, style="F")
    pdf.set_text_color("#ffffff")
    pdf.set_xy(20, 44)
    pdf.set_font("DejaVu", "B", 30)
    pdf.cell(0, 14, "Betriebshandbuch", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("DejaVu", "", 16)
    pdf.cell(0, 9, PRODUCT, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(INK)
    pdf.set_xy(20, 112)
    pdf.set_font("DejaVu", "B", 12)
    pdf.cell(0, 7, f"Version {version}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("DejaVu", "", 10.5)
    pdf.cell(0, 6, f"Stand {stand}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(8)
    pdf.set_font("DejaVu", "", BODY_SIZE)
    pdf.multi_cell(
        0,
        5,
        "Installation, Konfiguration, Regelbetrieb, Datensicherung, Update, Störungsbehebung und "
        "Wiederanlauf, getrennt nach Docker und Windows Server mit IIS. Die Beschreibung der "
        "Anwendungen gilt für beide Varianten.\n\n"
        "Dieses Handbuch gehört zu genau dieser Version und wird mit ihr ausgeliefert. Im Portal "
        "öffnet es die Seite Info.",
    )
    pdf.set_y(-40)
    pdf.set_text_color(MUTED)
    pdf.set_font("DejaVu", "", 8)
    pdf.multi_cell(
        0,
        4,
        "Dieses Dokument enthält keine Zugangsdaten, Servernamen oder Adressen eines Betreibers. "
        "Betreiberspezifische Angaben stehen im Betreiberblatt (Kapitel 3) und werden dort von "
        "Hand ergänzt.",
    )
    pdf.set_text_color(INK)

    # Inhaltsverzeichnis: Die Seitenzahl steht vorher fest, sonst stimmten die Fußzeilen nicht.
    usable = pdf.h - pdf.t_margin - 18 - 14
    per_page = int(usable // TOC_LINE) - 2
    toc_pages = math.ceil(entries / per_page)

    def render_toc(doc: FPDF, outline: list) -> None:
        last_page = doc.page_no() + toc_pages - 1
        doc.set_xy(doc.l_margin, doc.t_margin)
        doc.set_font("DejaVu", "B", 17)
        doc.set_text_color(ACCENT)
        doc.cell(0, 10, "Inhalt", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        doc.ln(4)
        doc.set_text_color(INK)
        shown = [item for item in outline if item.level < TOC_DEPTH]
        if len(shown) != entries:
            names = [item.name for item in shown]
            extra = [name for name in names if name not in expected]
            missing = [name for name in expected if name not in names]
            raise SystemExit(
                f"Inhaltsverzeichnis: {len(shown)} Einträge, erwartet {entries}; "
                f"unerwartet {extra[:5]}, fehlend {missing[:5]}"
            )
        for item in shown:
            doc.set_font("DejaVu", "B" if item.level == 0 else "", 10 if item.level == 0 else 9)
            indent = (0, 4, 11)[item.level]
            width = doc.w - doc.l_margin - doc.r_margin
            number = str(item.page_number)
            name = item.name
            while doc.get_string_width(name) > width - indent - 14 and len(name) > 8:
                name = name[:-2].rstrip() + "…"
            link = doc.add_link(page=item.page_number)
            doc.set_x(doc.l_margin + indent)
            doc.cell(width - indent - 12, TOC_LINE, name, link=link)
            doc.cell(12, TOC_LINE, number, align="R", link=link)
            doc.ln(TOC_LINE)
        # Die reservierten Seiten sind vorsichtig gerechnet; fpdf2 verlangt genau diese Zahl.
        while doc.page_no() < last_page:
            doc.add_page()

    pdf.add_page()
    pdf.running = "Inhalt"
    pdf.insert_toc_placeholder(render_toc, pages=toc_pages)

    for part in parts:
        lead = f"<h1>Teil {part.letter}: {html.escape(part.title)}</h1>"
        if part.intro:
            lead += f"<p><i>{html.escape(part.intro)}</i></p>"
        for chapter in part.chapters:
            pdf.running = f"{chapter.number} {chapter.title}"
            # Nach dem Inhaltsverzeichnis steht fpdf2 schon auf einer neuen Seite.
            if chapter.number > 1:
                pdf.add_page()
            # Überschrift und erster Absatz in einem Zug: Jeder Aufruf von write_html beginnt
            # sonst mit eigenem Abstand.
            lead += f"<h2>{chapter.number} {html.escape(chapter.title)}</h2>"
            for kind, content in converter.segments(chapter):
                if kind == "table":
                    if lead:
                        write(lead)
                        lead = ""
                    write_table(content)
                elif kind == "code":
                    if lead:
                        write(lead)
                        lead = ""
                    write_code(content)
                else:
                    write(lead + content)
                    lead = ""
            if lead:
                write(lead)
                lead = ""

    output.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(output))
    logging.getLogger("fpdf").removeHandler(glyphs)
    missing = sorted({m for m in glyphs.messages if "missing" in m.lower() or "glyph" in m.lower()})
    if missing:
        raise SystemExit("Zeichen fehlen in der Schrift:\n" + "\n".join(missing[:20]))
    return {"seiten": pdf.pages_count, "kapitel": sum(len(p.chapters) for p in parts)}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Betriebshandbuch als PDF erzeugen")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--list", action="store_true", help="nur die Gliederung ausgeben")
    args = parser.parse_args(argv)
    if args.list:
        for part in load():
            print(f"Teil {part.letter}: {part.title}")
            for chapter in part.chapters:
                print(f"  {chapter.number:2d} {chapter.title}  [{chapter.source}]")
        return 0
    result = build(args.output)
    print(f"{args.output}: {result['seiten']} Seiten, {result['kapitel']} Kapitel")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Dokumentation: Ist ein Dokument für Maschinen lesbar?

Feste Regeln, keine Auswertung durch ein Sprachmodell: Später soll ein Programm aus den
Dokumenten arbeiten können, und was hier auffällt, behindert es. Jede Regel hat einen
benannten Schwellwert und einen Satz, der sagt, was zu tun ist.

Zwei Teile, damit keine Seite Dateien liest:

- **Inhalt** (``content_findings``): aus der Datei, beim Lesen des Textes für die Suche. Das
  Ergebnis wird je Stand der Datei gespeichert (Tabelle ``doc_readability``).
- **Titel** (``title_findings``): Er steht schon in der Datenbank und wird beim Anzeigen
  gelesen; ein umbenanntes Dokument verliert den Hinweis deshalb sofort.

Bewertet wird nur, was keine andere Stelle zeigt: Text, Gliederung,
Bilder, Titel. Schlagwörter, zuständige Person, „geprüft bis“ und Verweise ins Leere stehen am
Dokument und in ihren eigenen Listen der Pflegeliste; hier zählen sie nicht. Die Stufe hängt
damit nur am Dokument selbst und ist für jeden Benutzer dieselbe.

Geprüft wird nur, was der Auszug des Formats hergibt: Markdown ganz, Word (``.docx``) mit
Überschriften und Bildern, PDF nur über Text, Seitenzahl und gescannte Seiten (``scan``). Ob
ein Bild eine Tabelle zeigt, lässt sich nicht feststellen und wird nicht behauptet. Nichts hier
schreibt in ein Protokoll.
"""

from __future__ import annotations

import io
import itertools
import json
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from .extract import (
    MAX_XML_BYTES,
    SOURCE_MARKDOWN,
    SOURCE_NONE,
    SOURCE_PDF,
    SOURCE_SCAN,
    SOURCE_WORD,
    Extracted,
)
from .markdown import tokens

RULES_VERSION = 1
"""Stand der Regeln für den Inhalt. Wer eine Regel oder einen Schwellwert ändert, zählt hoch:
Dann prüft der stündliche Lauf alle Dokumente neu. Die Regel ``SCAN`` kam ohne
Hochzählen dazu: Ihren Befund schreibt die Texterkennung selbst, wenn sie ein PDF gelesen hat."""

SPARSE_CHARS_PER_PAGE = 40
"""PDF: Weniger Zeichen je Seite gelten als „kaum Text“ (gescannt, nur Stempel oder Kopfzeile).
Ein Hinweis, kein „nicht lesbar“: Auch ein echtes PDF mit einem Satz
liegt darunter."""
NO_HEADING_MIN_CHARS = 1500
"""Erst ab so viel Text (etwa eine halbe Seite) fehlt eine Überschrift."""
LONG_SECTION_CHARS = 6000
"""Ein Abschnitt ohne Zwischenüberschrift mit mehr Zeichen (etwa zwei Seiten) ist zu lang."""
MOSTLY_IMAGES_MIN = 3
"""Ab so vielen Bildern wird geprüft, ob das Dokument überwiegend aus Bildern besteht."""
MOSTLY_IMAGES_CHARS_PER_IMAGE = 150
"""Weniger Zeichen Text je Bild: überwiegend Bilder."""
MIN_TITLE_LETTERS = 3
"""Ein Titel mit weniger Buchstaben sagt nichts („1“, „A2“)."""
VAGUE_TITLE = re.compile(
    r"(?:kopie von\s+)?(?:neues?\s+)?"
    r"(?:dokument|document|doc|neu|new|unbenannt|untitled|ohne titel|scan|kopie|copy|test"
    r"|entwurf|draft|datei|file|img|image|bild|text)"
    r"[\s_.\-]*[(\[]?\d*[)\]]?",
    re.IGNORECASE,
)
"""Titel, die nur aus einem Allerweltswort und höchstens einer Nummer bestehen."""

LEVEL_GOOD = "gut"
LEVEL_HINTS = "hinweise"
LEVEL_UNREADABLE = "nichtlesbar"
LEVEL_PENDING = "offen"
LEVEL_TITLES = {
    LEVEL_GOOD: "gut",
    LEVEL_HINTS: "mit Hinweisen",
    LEVEL_UNREADABLE: "nicht lesbar",
    LEVEL_PENDING: "noch nicht geprüft",
}
LEVEL_SYMBOLS = {LEVEL_GOOD: "✓", LEVEL_HINTS: "⚠", LEVEL_UNREADABLE: "✕", LEVEL_PENDING: "…"}
"""Zeichen neben dem Wort: Die Stufe hängt nie nur an der Farbe."""

NO_TEXT = "no_text"
NO_EXTRACT = "no_extract"
EMPTY = "empty"
SPARSE = "sparse"
NO_HEADING = "no_heading"
HEADING_SKIP = "heading_skip"
LONG_SECTION = "long_section"
IMAGE_NO_ALT = "image_no_alt"
MOSTLY_IMAGES = "mostly_images"
SCAN = "scan"
"""PDF mit gescannten Seiten: Zahlen (erkannt, gescannt, Seiten) und was unerkannt blieb."""
VAGUE = "vague_title"

UNREADABLE = frozenset({NO_TEXT, NO_EXTRACT, EMPTY})
"""Diese Befunde machen ein Dokument „nicht lesbar“: Es kommt gar kein Text heraus."""

_DOCUMENT_SUFFIX = re.compile(r"\.(md|docx?|pdf)$", re.IGNORECASE)
_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_HEADING_NAME = re.compile(r"(?:heading|überschrift|berschrift)\s*([1-9])", re.IGNORECASE)
_PICTURES = (f"{_WORD_NS}drawing", f"{_WORD_NS}pict")
_MAX_STYLE_DEPTH = 10


@dataclass(frozen=True)
class Finding:
    """Ein Befund: die Regel und ihre Zahlen. Nie Text aus dem Dokument."""

    code: str
    args: tuple[int | str, ...] = ()


@dataclass(frozen=True)
class Facts:
    """Was sich am Aufbau einer Datei zählen lässt; None heißt: bei diesem Format unbekannt."""

    headings: tuple[int, ...] | None = None
    """Ebenen der Überschriften in ihrer Reihenfolge."""
    longest_section: int = 0
    """Zeichen im längsten Stück zwischen zwei Überschriften."""
    images: int | None = None
    images_without_alt: int | None = None
    pages: int = 0
    """Seiten eines PDF; 0 = unbekannt."""
    scanned: int = 0
    """Seiten eines PDF, die gescannt sind (ein Bild statt Text); nur nach der Texterkennung."""
    recognized: int = 0
    """Gescannte Seiten, deren Text die Texterkennung geliefert hat."""
    scan_note: str = ""
    """Welche gescannten Seiten unerkannt blieben und warum (``scan.describe_gaps``)."""


@dataclass(frozen=True)
class Rating:
    level: str
    reasons: tuple[str, ...] = ()
    """Was die Stufe begründet."""

    @property
    def title(self) -> str:
        return LEVEL_TITLES[self.level]

    @property
    def symbol(self) -> str:
        return LEVEL_SYMBOLS[self.level]

    @property
    def flagged(self) -> bool:
        """Steht in der Pflegeliste: nicht lesbar oder mit Hinweisen."""
        return self.level in (LEVEL_HINTS, LEVEL_UNREADABLE)


PENDING = Rating(LEVEL_PENDING)


# --- Aufbau der Datei ----------------------------------------------------------------------------


def markdown_facts(text: str) -> Facts:
    """Überschriften, Abschnittslängen und Bilder eines Markdown-Textes (CommonMark, wie die
    Anzeige; ``#`` in einem Codeblock ist keine Überschrift)."""
    lines = text.splitlines()
    levels: list[int] = []
    starts: list[int] = []
    images = without_alt = 0
    for token in tokens(text):
        if token.type == "heading_open" and token.map:
            levels.append(int(token.tag[1:]))
            starts.append(token.map[0])
        for child in token.children or ():
            if child.type == "image":
                images += 1
                without_alt += not child.content.strip()
    edges = [0, *starts, len(lines)]
    longest = max(
        sum(len(line) for line in lines[edges[i] : edges[i + 1]]) for i in range(len(edges) - 1)
    )
    return Facts(tuple(levels), longest, images, without_alt)


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML_BYTES:
        raise ValueError("Dokument zu groß")
    data = archive.read(info)
    # Kein DTD, keine Entitäten: wie in extract.docx_text.
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Dokument mit DTD")
    return ElementTree.fromstring(data)  # noqa: S314 - DTD und Entitäten oben ausgeschlossen


def _outline(node: ElementTree.Element | None) -> int | None:
    """Ebene aus ``w:outlineLvl`` (0 bis 8 sind Überschriften, 9 ist Fließtext)."""
    found = node.find(f"{_WORD_NS}pPr/{_WORD_NS}outlineLvl") if node is not None else None
    raw = found.get(f"{_WORD_NS}val", "") if found is not None else ""
    return int(raw) + 1 if raw.isdigit() and int(raw) < 9 else None


def _style_levels(styles: ElementTree.Element | None) -> dict[str, int]:
    """Formatvorlage → Ebene der Überschrift: nach Gliederungsebene oder Name („heading 1“
    heißt die Vorlage in jeder Sprache von Word), auch geerbt über „basiert auf“."""
    own: dict[str, int] = {}
    parents: dict[str, str] = {}
    for style in styles.iter(f"{_WORD_NS}style") if styles is not None else ():
        ident = style.get(f"{_WORD_NS}styleId", "")
        name = style.find(f"{_WORD_NS}name")
        based = style.find(f"{_WORD_NS}basedOn")
        if based is not None:
            parents[ident] = based.get(f"{_WORD_NS}val", "")
        level = _outline(style)
        match = _HEADING_NAME.fullmatch(name.get(f"{_WORD_NS}val", "") if name is not None else "")
        if level is None and match:
            level = int(match.group(1))
        if level is not None:
            own[ident] = level
    levels = dict(own)
    for ident in parents:
        current = ident
        for _ in range(_MAX_STYLE_DEPTH):
            if current in own:
                levels[ident] = own[current]
                break
            current = parents.get(current, "")
            if not current:
                break
    return levels


def docx_facts(data: bytes) -> Facts:
    """Überschriften (nach Formatvorlage), Abschnittslängen und Bilder einer Word-Datei. Fett
    gesetzter Text ohne Überschrift-Vorlage ist für ein Programm keine Überschrift."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        body = _xml(archive, "word/document.xml")
        styles = _style_levels(_xml(archive, "word/styles.xml"))
    if body is None:
        raise ValueError("kein Dokument")
    levels: list[int] = []
    longest = current = 0
    for paragraph in body.iter(f"{_WORD_NS}p"):
        size = sum(len(node.text or "") for node in paragraph.iter(f"{_WORD_NS}t"))
        level = _outline(paragraph)
        style = paragraph.find(f"{_WORD_NS}pPr/{_WORD_NS}pStyle")
        if level is None and style is not None:
            ident = style.get(f"{_WORD_NS}val", "")
            match = _HEADING_NAME.fullmatch(ident)
            level = styles.get(ident, int(match.group(1)) if match else None)
        if level is not None and size:
            levels.append(level)
            longest = max(longest, current)
            current = 0
        else:
            current += size
    images = sum(1 for node in body.iter() if node.tag in _PICTURES)
    return Facts(tuple(levels), max(longest, current), images, None)


def facts_of(path: Path, found: Extracted) -> Facts:
    """Der Aufbau zur gelesenen Datei. Wirft nie: Was sich nicht lesen lässt, bleibt unbekannt."""
    try:
        if found.source == SOURCE_MARKDOWN:
            raw = path.read_bytes()
            try:
                return markdown_facts(raw.decode("utf-8-sig"))
            except UnicodeDecodeError:
                return markdown_facts(raw.decode("cp1252", errors="replace"))
        if found.source == SOURCE_WORD:
            return docx_facts(path.read_bytes())
    except Exception:  # noqa: S110 - eine kaputte Datei darf den Lauf nicht anhalten
        pass
    return Facts(pages=found.pages)


# --- Regeln --------------------------------------------------------------------------------------


def _skips(levels: Sequence[int]) -> tuple[int, int, int]:
    """(Zahl der Sprünge, von Ebene, auf Ebene) für Überschriften, die eine Ebene auslassen."""
    jumps = [(a, b) for a, b in itertools.pairwise(levels) if b > a + 1]
    return (len(jumps), *jumps[0]) if jumps else (0, 0, 0)


def content_findings(found: Extracted, facts: Facts) -> tuple[Finding, ...]:
    """Befunde aus dem Inhalt. Ist kein Text zu gewinnen, bleibt es bei diesem einen Befund."""
    if found.problem:
        return (Finding(NO_TEXT, (found.problem,)),)
    if found.source == SOURCE_NONE:
        return (Finding(NO_EXTRACT),)
    size = len(found.text)
    if not size:
        return (Finding(EMPTY),)
    findings: list[Finding] = []
    pdf = found.source in (SOURCE_PDF, SOURCE_SCAN)
    if pdf and facts.scanned:
        # Statt „kaum Text“: Hier steht fest, dass Seiten gescannt sind, und welche fehlen.
        findings.append(
            Finding(SCAN, (facts.recognized, facts.scanned, facts.pages, facts.scan_note))
        )
    elif pdf and facts.pages and size < SPARSE_CHARS_PER_PAGE * facts.pages:
        findings.append(Finding(SPARSE, (size, facts.pages)))
    if facts.headings is not None:
        if not facts.headings:
            if size >= NO_HEADING_MIN_CHARS:
                findings.append(Finding(NO_HEADING))
        else:
            count, before, after = _skips(facts.headings)
            if count:
                findings.append(Finding(HEADING_SKIP, (count, before, after)))
            if facts.longest_section > LONG_SECTION_CHARS:
                findings.append(Finding(LONG_SECTION, (facts.longest_section,)))
    if facts.images_without_alt:
        findings.append(Finding(IMAGE_NO_ALT, (facts.images_without_alt,)))
    if (
        facts.images is not None
        and facts.images >= MOSTLY_IMAGES_MIN
        and size < MOSTLY_IMAGES_CHARS_PER_IMAGE * facts.images
    ):
        findings.append(Finding(MOSTLY_IMAGES, (facts.images, size)))
    return tuple(findings)


def is_vague(title: str) -> bool:
    """Sagt der Titel nichts? Die Endung der Datei zählt nicht mit."""
    stem = _DOCUMENT_SUFFIX.sub("", title).strip()
    if sum(char.isalpha() for char in stem) < MIN_TITLE_LETTERS:
        return True
    return VAGUE_TITLE.fullmatch(stem) is not None


def title_findings(title: str) -> tuple[Finding, ...]:
    """Befund aus dem Titel: ein Hinweis, nie „nicht lesbar“."""
    return (Finding(VAGUE),) if is_vague(title) else ()


# --- Sätze ---------------------------------------------------------------------------------------


def _no_text(problem: str) -> str:
    """Der Vermerk aus extract.py mit dem, was zu tun ist."""
    low = problem.lower()
    if "gescannt" in low:
        todo = "das PDF mit Texterkennung neu erzeugen oder den Inhalt als Markdown ablegen"
    elif "kennwort" in low:
        todo = "den Kennwortschutz entfernen und die Datei neu ablegen"
    elif "größer als" in low:
        todo = "die Datei teilen oder verkleinern"
    elif "bibliothek" in low:
        todo = "die Installation des Portals prüfen lassen"
    else:
        todo = "die Datei öffnen, prüfen und neu speichern"
    # Ohne Klammer in der Klammer: „kein Text (vermutlich gescannt)“, „nicht lesbar (…)“.
    # „gescannt und nicht erkannt, Seite 1 (…)“ aus scan.py bleibt, wie es ist.
    if "vermutlich gescannt" in low:
        why = "vermutlich gescannt"
    elif low.startswith("nicht lesbar"):
        why = f"Datei {problem}"
    else:
        why = problem
    return f"Kein Text zu gewinnen, {why}: {todo}."


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def describe(finding: Finding) -> str:
    """Ein Satz je Befund: was auffällt und was zu tun ist."""
    code, args = finding.code, finding.args
    if code == NO_TEXT:
        return _no_text(str(args[0]) if args else "nicht lesbar")
    if code == SPARSE and len(args) == 2:
        return (
            f"Nur {args[0]} Zeichen Text auf {_plural(int(args[1]), 'Seite', 'Seiten')}:"
            " Ist das PDF gescannt, mit Texterkennung neu erzeugen oder den Inhalt als"
            " Markdown ablegen."
        )
    if code == SCAN and len(args) == 4:
        todo = "das PDF mit Textebene neu erzeugen oder den Inhalt als Markdown ablegen."
        pages = _plural(int(args[2]), "Seite", "Seiten")
        if not args[0]:
            return f"{args[1]} von {pages} gescannt und nicht erkannt, {args[3]}: {todo}"
        gaps = f", nicht erkannt: {args[3]}" if args[3] else ""
        return (
            f"Der Text von {args[0]} von {pages} stammt aus der Texterkennung und kann Fehler"
            f" enthalten{gaps}: {todo}"
        )
    if code == HEADING_SKIP and len(args) == 3:
        return (
            f"Überschriftenebenen übersprungen ({_plural(int(args[0]), 'Stelle', 'Stellen')},"
            f" zuerst von Ebene {args[1]} auf {args[2]}): die Ebenen ohne Lücke verwenden."
        )
    if code == LONG_SECTION and args:
        return (
            f"Ein Abschnitt hat {args[0]} Zeichen ohne Zwischenüberschrift (mehr als"
            f" {LONG_SECTION_CHARS}): mit Zwischenüberschriften gliedern."
        )
    if code == IMAGE_NO_ALT and args:
        return (
            f"{_plural(int(args[0]), 'Bild', 'Bilder')} ohne Beschreibung: in der eckigen"
            " Klammer des Bildes beschreiben, was es zeigt."
        )
    if code == MOSTLY_IMAGES and len(args) == 2:
        return (
            f"Überwiegend Bilder ({_plural(int(args[0]), 'Bild', 'Bilder')}, {args[1]} Zeichen"
            " Text): das Wesentliche der Bilder auch als Text schreiben."
        )
    return _FIXED.get(code, "Unbekannter Befund: bitte neu prüfen lassen.")


_FIXED = {
    NO_EXTRACT: (
        "Aus diesem Format liest das Portal keinen Text (altes Word-Format): als .docx oder"
        " Markdown ablegen."
    ),
    EMPTY: "Das Dokument enthält keinen Text: Inhalt ergänzen oder das Dokument archivieren.",
    NO_HEADING: (
        "Keine Überschrift erkannt: den Text mit Überschriften gliedern (in Word mit den"
        " Formatvorlagen für Überschriften)."
    ),
    VAGUE: "Der Titel sagt nichts über den Inhalt: die Datei sprechend benennen.",
}


# --- Ablage und Ergebnis -------------------------------------------------------------------------


def dump(findings: Sequence[Finding]) -> str:
    """Befunde als Text für die Datenbank."""
    return json.dumps([[item.code, *item.args] for item in findings], ensure_ascii=False)


def load(raw: str) -> tuple[Finding, ...]:
    """Befunde aus der Datenbank; was sich nicht lesen lässt, zählt als kein Befund."""
    try:
        rows = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(rows, list):
        return ()
    return tuple(
        Finding(row[0], tuple(arg for arg in row[1:] if isinstance(arg, int | str)))
        for row in rows
        if isinstance(row, list) and row and isinstance(row[0], str)
    )


def rate(content: Sequence[Finding] | None, title: str) -> Rating:
    """Die Stufe eines Dokuments. Ohne gespeicherten Befund zum Inhalt: noch nicht geprüft,
    auch wenn der Titel schon etwas hergäbe (keine halbe Stufe)."""
    if content is None:
        return PENDING
    findings = (*content, *title_findings(title))
    if not findings:
        return Rating(LEVEL_GOOD)
    unreadable = any(item.code in UNREADABLE for item in findings)
    return Rating(
        LEVEL_UNREADABLE if unreadable else LEVEL_HINTS,
        tuple(describe(item) for item in findings),
    )

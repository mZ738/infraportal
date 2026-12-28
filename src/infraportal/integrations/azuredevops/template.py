"""Ticket-Vorlagen: Kommentare, eine Zeile "Titel: ...", darunter die Beschreibung.

Eine Zeile, die mit "Regel:" beginnt, wiederholt sich je Eintrag, sofern die Anwendung
wiederholte Platzhalter kennt. Werte werden in der Beschreibung HTML-maskiert.
"""

from __future__ import annotations

import html
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ...env import ConfigError

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_TITLE_PREFIX = "Titel:"
_REPEAT_PREFIX = "Regel:"


@dataclass(frozen=True)
class TicketTemplate:
    title: str
    lines: tuple[str, ...]

    def render(
        self, values: Mapping[str, str], rows: Sequence[Mapping[str, str]] = ()
    ) -> tuple[str, str]:
        """Titel als Text und Beschreibung mit HTML-maskierten Werten."""
        title = _PLACEHOLDER.sub(lambda m: " ".join(values[m.group(1)].split()), self.title)

        def fill(line: str, source: Mapping[str, str]) -> str:
            return _PLACEHOLDER.sub(lambda m: html.escape(source[m.group(1)]), line)

        body: list[str] = []
        for line in self.lines:
            if line.startswith(_REPEAT_PREFIX) and rows:
                template = line[len(_REPEAT_PREFIX) :].strip()
                body.extend(fill(template, {**values, **row}) for row in rows)
            else:
                body.append(fill(line, values))
        return title, "\n".join(body).strip()


MAX_TEMPLATE_LENGTH = 20_000


def read_template_file(source: Path) -> str:
    """Text einer Vorlagendatei: die mitgelieferte oder eine, die das Portal einmalig übernimmt."""
    try:
        return source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Ticket-Vorlage nicht lesbar: {source}") from exc


def parse_template(
    text: str, placeholders: Collection[str], repeated: Collection[str] = ()
) -> TicketTemplate:
    """Prüft eine Vorlage. ``repeated`` sind die Platzhalter der "Regel:"-Zeilen."""
    if len(text) > MAX_TEMPLATE_LENGTH:
        raise ConfigError(f"Ticket-Vorlage: höchstens {MAX_TEMPLATE_LENGTH} Zeichen")
    lines = text.splitlines()
    while lines and (not lines[0].strip() or lines[0].lstrip().startswith("#")):
        lines.pop(0)
    if not lines or not lines[0].startswith(_TITLE_PREFIX):
        raise ConfigError(f'Ticket-Vorlage: Es fehlt die Zeile "{_TITLE_PREFIX} ..."')
    title = lines[0][len(_TITLE_PREFIX) :].strip()
    body = lines[1:]
    if not title:
        raise ConfigError("Ticket-Vorlage: Der Titel ist leer")
    allowed = set(placeholders)
    used = set(_PLACEHOLDER.findall(title))
    for line in body:
        found = set(_PLACEHOLDER.findall(line))
        if repeated and line.startswith(_REPEAT_PREFIX):
            found -= set(repeated)
        used |= found
    unknown = sorted(used - allowed)
    if unknown:
        raise ConfigError(f"Ticket-Vorlage: unbekannte Platzhalter: {', '.join(unknown)}")
    return TicketTemplate(title, tuple(body))

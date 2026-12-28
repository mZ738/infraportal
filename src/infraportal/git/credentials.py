"""Git: Hinweis auf Zugangsdaten im Klartext (seit 3.65.0).

Prüft Text auf Kennwörter, Token und private Schlüssel, die als Wert in einer Datei stehen. Das
Ergebnis ist eine Warnung, keine Sperre: Der Editor markiert die Zeile, Speichern fragt einmal
nach („Trotzdem speichern“), ein Push wird angenommen und meldet die Fundstellen als
``remote:``-Zeilen. Gemeldet werden nur Art, Zeile und Spalte, **nie der Wert**: Die Meldung
landet in Seiten, Protokollen und der Ausgabe von git.

Eigene, enge Regeln statt einer Bibliothek. Lieber ein Fund zu wenig als Warnungen, die man sich
abgewöhnt.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

MAX_FINDINGS = 20
"""Mehr Fundstellen je Datei zeigt niemand an; die erste genügt zum Handeln."""

_NAME = (
    r"[\w.-]*?(?:passwor[dt]|kennwort|passwd|pwd|secret|token|api[_-]?key"
    r"|client[_-]?secret|access[_-]?key)\d*(?![\w.-])"
)
"""Namen von Variablen und Schlüsseln, die einen geheimen Wert tragen. Der Name muss auf das
Schlüsselwort enden: ``dbPassword`` ja, ``secretName``, ``tokenUrl``, ``max_tokens`` nein."""

_PLACEHOLDER = re.compile(
    r"""^(?:
        [$%<{\[(!@&*]               # Variable, Platzhalter, YAML-Tag (!secret), Verweis
      | .*\$\{                      # ${...} irgendwo im Wert
      | (?i:https?|file)://         # Adresse statt Wert
      | (?:x+|\*+|\.+|-+|_+|\#+)$   # xxx, ***, ...
      | (?i:changeme|change[_-]?me|todo|tbd|none|null|true|false|yes|no|on|off
           |example|beispiel|geheim|secret|password|passwort|kennwort|dummy|test
           |placeholder|platzhalter|your[_-].*|dein[_-].*)$
    )""",
    re.VERBOSE,
)

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("privater Schlüssel", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    (
        "GitHub-Token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    ),
    ("GitLab-Token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("AWS-Schlüssel", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack-Token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    (
        "JSON Web Token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ),
    (
        "Schlüssel in Verbindungszeichenfolge",
        re.compile(r"(?i)\bAccountKey=(?P<value>[A-Za-z0-9+/]{40,}={0,2})"),
    ),
    (
        "Kennwort in einer Adresse",
        re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:(?P<value>[^/\s@'\"]{3,})@"),
    ),
    (
        "Kennwort für ConvertTo-SecureString",
        re.compile(
            r"(?i)ConvertTo-SecureString\s+(?:-String\s+)?(?P<q>[\"'])(?P<value>[^\"'\r\n]{3,})(?P=q)"
        ),
    ),
    (
        "Kennwort als Parameter",
        re.compile(
            r"(?i)\s-(?:password|passwort|kennwort|token|secret|apikey|clientsecret)\s+(?P<q>[\"'])(?P<value>[^\"'\r\n]{3,})(?P=q)"
        ),
    ),
    (
        "Kennwort als Wert",
        re.compile(
            rf"(?i)(?<![\w.-])\$?{_NAME}[\"']?\s*(?::|=|:=)\s*(?P<q>[\"'])(?P<value>[^\"'\r\n]{{3,}})(?P=q)"
        ),
    ),
    (
        "Kennwort als Wert",
        # YAML, INI, .env: Schlüssel am Zeilenanfang, Wert ohne Anführungszeichen.
        re.compile(
            rf"(?i)^\s*(?:-\s+)?(?:export\s+)?{_NAME}\s*[:=]\s*(?P<value>[^\s\"'#;]{{3,}})\s*(?:[#;].*)?$"
        ),
    ),
    (
        # Nach den Regeln oben: Bei ``password=…`` am Zeilenanfang meldet die genauere.
        "Kennwort in Verbindungszeichenfolge",
        re.compile(r"(?i)(?:^|[;\"'\s])(?:password|pwd)\s*=\s*(?P<value>[^;'\"\s]{3,})"),
    ),
)


@dataclass(frozen=True)
class Finding:
    """Eine Fundstelle; ``line`` und ``column`` zählen ab 1. Der Wert selbst wird nie gehalten."""

    line: int
    column: int
    end: int
    """Spalte hinter dem Fund (für die Markierung im Editor)."""
    kind: str

    @property
    def message(self) -> str:
        return f"{self.kind} im Klartext? Zugangsdaten gehören nicht ins Repository."

    def as_dict(self) -> dict[str, object]:
        return {"line": self.line, "column": self.column, "end": self.end, "message": self.message}


def _plausible(value: str) -> bool:
    value = value.strip()
    return len(value) >= 3 and not _PLACEHOLDER.match(value)


def _line(number: int, text: str) -> Iterator[Finding]:
    stripped = text.lstrip()
    for kind, pattern in _RULES:
        for match in pattern.finditer(text):
            value = match.groupdict().get("value")
            if value is not None and not _plausible(value):
                continue
            if kind == "Kennwort als Wert" and stripped.startswith(("#", "//", ";", "rem ", "::")):
                continue  # auskommentierte Beispiele
            start = match.start("value") if value is not None else match.start()
            stop = match.end("value") if value is not None else match.end()
            yield Finding(number, start + 1, stop + 1, kind)
            break  # je Regel ein Fund je Zeile


def scan(text: str) -> list[Finding]:
    """Alle Fundstellen im Text, nach Zeile; höchstens ``MAX_FINDINGS``."""
    found: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if len(line) > 4000:
            continue  # minifizierte Dateien, Datenzeilen
        seen: set[tuple[int, int]] = set()
        for finding in _line(number, line):
            span = (finding.column, finding.end)
            if any(a <= span[0] < b for a, b in seen):
                continue  # dieselbe Stelle nach einer zweiten Regel
            seen.add(span)
            found.append(finding)
            if len(found) >= MAX_FINDINGS:
                return found
    return found


def scan_bytes(data: bytes, limit: int) -> list[Finding]:
    """Wie :func:`scan` für eine Datei; Binärdateien und zu große Dateien prüft es nicht."""
    if len(data) > limit or b"\x00" in data[:8000]:
        return []
    return scan(data.decode("utf-8", "replace"))


def report(findings: Iterable[tuple[str, Finding]], limit: int = 10) -> list[str]:
    """Zeilen für git (``remote: …``): Pfad, Zeile, Art; nie der Wert."""
    items = list(findings)
    if not items:
        return []
    lines = [f"Hinweis: {len(items)} mögliche Zugangsdaten im Klartext (Push angenommen):"]
    lines += [f"  {path}:{f.line}:{f.column}  {f.kind}" for path, f in items[:limit]]
    if len(items) > limit:
        lines.append(f"  … und {len(items) - limit} weitere")
    lines.append(
        "Zugangsdaten gehören nicht ins Repository; einmal gepusht, stehen sie im Verlauf."
    )
    return lines

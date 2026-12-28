"""Wer „Verwaltung → X“ schreibt, nennt eine Seite, die es in der Verwaltung gibt.

Anlass (3.58.0): Nach den Umbauten der Verwaltung (3.16.0 Seitenleiste, 3.19.0 vier Seiten statt
„Portal“, 3.36.0 Zugänge unter „Anbindungen“) nannten Doku, Vorlagen und Meldungen an 25 Stellen
noch Wege wie „Verwaltung → Einstellungen → …“ oder „Verwaltung → API“. Die Seiten kommen hier
aus der Seitenleiste selbst und aus der Liste der Anwendungen, nicht aus einer zweiten Liste.
"""

from __future__ import annotations

import re
from pathlib import Path

from infraportal.config import KNOWN_APPS
from infraportal.team_term import TERMS

ROOT = Path(__file__).parent.parent.parent
NAV = (ROOT / "src/infraportal/templates/_admin_nav.html").read_text(encoding="utf-8")

_NAMES = set(re.findall(r'ui_icon\("[a-z]+"\) }}((?:{{ TERM\.\w+ }})?[^<{]*)', NAV))
# Doku und Code nennen die Seiten mit der Vorgabe „Team“ oder mit {TERM.…}.
PAGES = {
    page
    for name in _NAMES
    for page in (
        re.sub(r"{{ (TERM\.\w+) }}", r"{\1}", name),
        re.sub(r"{{ TERM\.(\w+) }}", lambda m: getattr(TERMS["team"], m[1]), name),
        name,
    )
} | {app.title for app in KNOWN_APPS}
GROUPS = set(re.findall(r'<summary class="side-head">([^<{]+)</summary>', NAV)) | {
    app.group for app in KNOWN_APPS
}
_ARROW = r"\s*(?:→|->|>|&rarr;|&gt;)\s*"
_PATH = re.compile(r"Verwaltung" + _ARROW + r"([^\n]{0,80})")
_LEAD = re.compile(r"^(?:[„“\"*` ]|<[^>]+>)+")


def _files() -> list[Path]:
    found = [
        *ROOT.glob("*.md"),
        *ROOT.glob("docs/**/*.md"),
        *ROOT.glob("deploy/**/*.md"),
        *ROOT.glob("deploy/**/*.example"),
        *ROOT.glob("deploy/**/*.ps1"),
        *ROOT.glob("deploy/**/*.py"),
        *ROOT.glob("src/infraportal/**/templates/*.html"),
        *ROOT.glob("src/infraportal/**/*.py"),
    ]
    return sorted(path for path in set(found) if "CHANGELOG" not in path.name)


def _starts_with(text: str, names: set[str]) -> str | None:
    for name in sorted(names, key=len, reverse=True):
        if text.casefold().startswith(name.casefold()):
            return name
    return None


def unknown_targets(text: str) -> list[str]:
    """Die Ziele hinter „Verwaltung →“, die weder Seite noch Gruppe mit Seite sind."""
    flat = re.sub(r"\s+", " ", text)
    wrong = []
    for match in _PATH.finditer(flat):
        rest = _LEAD.sub("", match.group(1))
        if _starts_with(rest, PAGES):
            continue
        group = _starts_with(rest, GROUPS)
        if group:
            below = re.match(_ARROW, rest[len(group) :])
            if below and _starts_with(_LEAD.sub("", rest[len(group) + below.end() :]), PAGES):
                continue
        wrong.append(rest[:50])
    return wrong


def test_navigation_is_read() -> None:
    assert {"Benutzer", "Allgemein", "Anbindungen", "Betrieb", "Team fehlt", "Teams"} <= PAGES
    assert {"Benutzer und Zugriff", "Portal"} <= GROUPS


def test_old_paths_are_recognized() -> None:
    assert unknown_targets("unter Verwaltung → Einstellungen → Git") == ["Einstellungen → Git"]
    assert unknown_targets("(Verwaltung → API)") == ["API)"]
    assert unknown_targets("Verwaltung > Portal nennt sie") == ["Portal nennt sie"]
    assert unknown_targets("Verwaltung →\n  Anbindungen, Abschnitt „Mailserver“") == []
    assert unknown_targets("Verwaltung > Portal > Anmeldung und Sicherheit") == []
    assert unknown_targets("**Verwaltung → „Team fehlt“**") == []


def test_every_path_names_an_existing_page() -> None:
    wrong = {}
    for path in _files():
        text = path.read_text(encoding="utf-8-sig")
        if "archiv" in path.parts:  # abgelegte Konzepte nennen die Seite wie bis 4.x
            text = re.sub(r"Sachgebiet\s+fehlt", "Team fehlt", text)
        found = unknown_targets(text)
        if found:
            wrong[path.relative_to(ROOT).as_posix()] = found
    assert wrong == {}

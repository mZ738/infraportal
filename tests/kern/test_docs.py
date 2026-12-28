"""Relative Links der Doku zeigen auf vorhandene Dateien."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
_LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
_FILES = [
    *ROOT.glob("*.md"),
    *(ROOT / "docs").glob("*.md"),
    *(ROOT / "deploy").glob("*/*.md"),
]


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_exist(path: Path) -> None:
    for target in _LINK.findall(path.read_text(encoding="utf-8")):
        if "://" in target:
            continue
        assert (path.parent / target).exists(), f"{path.name}: {target}"


@pytest.mark.parametrize("name", ["README.md", "README.de.md"])
def test_readme_stays_short(name: str) -> None:
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 80


def test_readmes_list_the_same_applications() -> None:
    """Das englische README nennt so viele Anwendungen wie das deutsche.

    Es fasst die Anbindungen allgemein und führt deshalb keine Pfade;
    verglichen wird die Zahl der Zeilen der Tabelle und die Zahl in der Einleitung.
    """
    german_text = (ROOT / "README.de.md").read_text(encoding="utf-8")
    german = re.findall(r"^\| [^|]+ \| `/[a-z]+/` \|", german_text, re.MULTILINE)
    english = (ROOT / "README.md").read_text(encoding="utf-8")
    table = english.split("## Applications", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in table.splitlines() if line.startswith("| ")][1:]
    assert german
    assert len(rows) == len(german)
    assert f"bundles {len(german)} applications" in english
    assert f"{len(german)}\nAnwendungen" in german_text


def test_changelog_names_current_version() -> None:
    from infraportal import __version__

    assert f"## [{__version__}]" in (ROOT / "src" / "infraportal" / "CHANGELOG.md").read_text(
        encoding="utf-8"
    )


_TEXT_FILES = [
    *_FILES,
    *(ROOT / "docs").glob("*/*.md"),
    *(ROOT / "deploy").glob("*/*.ps1"),
    *(ROOT / "deploy").glob("*/*.yml"),
    *(ROOT / "deploy").glob("*/*.example"),
]


@pytest.mark.parametrize("path", _TEXT_FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_control_characters(path: Path) -> None:
    """Ein Backslash-Escape, das beim Schreiben zum Steuerzeichen wurde, fällt hier auf."""
    text = path.read_text(encoding="utf-8-sig")
    allowed = (9, 10, 13)
    codes = {ord(c) for c in text}
    found = sorted(c for c in codes if (c < 32 and c not in allowed) or c == 127)
    assert not found, f"{path.name}: Steuerzeichen {found}"


def test_compose_default_is_current_version() -> None:
    from infraportal import __version__

    compose = (ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"${{PORTAL_VERSION:-{__version__}}}" in compose

"""Betriebshandbuch: Gliederung vollständig, PDF baut, der Paketbau hat alle Quellen.

Anlass (3.58.0): Das Handbuch entsteht beim Paketbau aus der Doku. Fehlt dort eine Datei, ein
Zeichen in der Schrift oder ein Kapitel zu einer neuen Anwendung, soll das hier auffallen und
nicht erst beim Release.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from infraportal.config import KNOWN_APPS

ROOT = Path(__file__).parent.parent.parent
MANIFEST = json.loads((ROOT / "docs/betriebshandbuch/handbuch.json").read_text(encoding="utf-8"))
CHAPTERS = [item for part in MANIFEST["teile"] for item in part["kapitel"]]
FILES = [item["datei"] for item in CHAPTERS if "datei" in item]


def _module():
    spec = importlib.util.spec_from_file_location("handbuch", ROOT / "deploy/handbuch.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["handbuch"] = module
    spec.loader.exec_module(module)
    return module


def test_every_file_exists_once() -> None:
    assert [name for name in FILES if not (ROOT / name).is_file()] == []
    assert sorted(set(FILES)) == sorted(FILES)


def test_every_application_has_a_chapter() -> None:
    described = [item["app"] for item in CHAPTERS if "app" in item]
    known = {app.id for app in KNOWN_APPS}
    assert sorted(known - set(described)) == []
    assert sorted(set(described) - known) == []


def test_docker_build_gets_every_source() -> None:
    """Das Image baut das Handbuch selbst: Jede Quelle muss im Bau ankommen."""
    dockerfile = (ROOT / "deploy/docker/Dockerfile").read_text(encoding="utf-8")
    copied = re.findall(r"^COPY (?!--from)(.+) \S+$", dockerfile, re.MULTILINE)
    sources = {source for line in copied for source in line.split()}
    missing = [
        name
        for name in [*FILES, "deploy/handbuch.py", "deploy/handbuch_einstellungen.py"]
        if not any(
            name == source or name.startswith(source.rstrip("/") + "/") for source in sources
        )
    ]
    assert missing == []
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "docs/" not in ignored
    assert "!deploy/windows-iis/ANLEITUNG.md" in ignored


def test_windows_package_builds_the_handbook() -> None:
    script = (ROOT / "deploy/windows-iis/build-package.ps1").read_text(encoding="utf-8-sig")
    assert r"deploy\handbuch\requirements.txt" in script
    assert r"infraportal\betriebshandbuch.pdf" in script


def test_pdf_builds_with_outline(tmp_path: Path) -> None:
    pytest.importorskip("fpdf")
    from pypdf import PdfReader

    target = tmp_path / "handbuch.pdf"
    result = _module().build(target)
    reader = PdfReader(str(target))
    assert len(reader.pages) == result["seiten"] > 100
    assert result["kapitel"] == len(CHAPTERS)
    titles = [entry.title for entry in reader.outline if not isinstance(entry, list)]
    assert [title for title in titles if title.startswith("Teil ")] == [
        f"Teil {chr(ord('A') + index)}: {part['titel']}"
        for index, part in enumerate(MANIFEST["teile"])
    ]
    assert "Softwareliste" in "".join(page.extract_text() for page in reader.pages[:12])

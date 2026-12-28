"""Die Softwareliste nennt, was ausgeliefert wird: jedes Paket, jede Version, jede Lizenz."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
DATA = json.loads((ROOT / "deploy" / "software-liste.json").read_text(encoding="utf-8"))


def _module():
    spec = importlib.util.spec_from_file_location(
        "software_liste", ROOT / "deploy" / "software_liste.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LISTE = _module()


def test_every_pinned_package_is_described() -> None:
    """Ein neues Paket in requirements.txt braucht Zweck, Lizenz und Quelle in der Liste."""
    assert set(DATA["python"]) == set(LISTE.pinned(ROOT / "requirements.txt"))


def test_every_entry_names_license_source_and_purpose() -> None:
    for name, entry in DATA["python"].items():
        assert entry["lizenz"].strip(), name
        assert entry["zweck"].strip(), name
        assert re.match(r"https?://", entry["quelle"]), name
    for group in ("laufzeit", "windows", "monitoring", "daten", "bau"):
        for entry in DATA[group]:
            assert entry["lizenz"].strip(), entry["name"]
            assert entry["zweck"].strip(), entry["name"]
            assert entry["version"].strip(), entry["name"]
            assert re.match(r"https?://", entry["quelle"]), entry["name"]


def test_every_non_permissive_license_says_what_it_requires() -> None:
    """Eine Lizenz mit Auflagen (Copyleft, Hersteller) braucht den Satz, was sie verlangt.

    Anlass (3.58.0): die Frage, ob eine mitgelieferte Software im Unternehmen einen Vertrag
    braucht. Ein neues Paket unter einer solchen Lizenz fällt hier auf, bevor es ausgeliefert ist.
    """
    for name, entry in LISTE._all_entries(DATA):
        if entry["lizenz"] in LISTE.PERMISSIVE:
            assert "auflage" not in entry, name
        else:
            assert entry.get("auflage", "").strip(), f"{name}: {entry['lizenz']}"


def test_version_keys_resolve() -> None:
    """Ein Verweis wie ``monitoring:grafana`` muss in den Versionsdateien zu finden sein."""
    known = LISTE.versions()
    for group in ("laufzeit", "windows", "monitoring", "bau"):
        for entry in DATA[group]:
            if ":" in entry["version"] or entry["version"] in ("sqlite", "windows-python"):
                assert entry["version"] in known, entry["name"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", known["windows-python"])
    assert known["docker-python"].startswith("3.")


def test_monitoring_and_iis_pins_are_all_listed() -> None:
    """Kommt ein Programm ins Bündel, muss es auch in der Liste stehen."""
    known = LISTE.versions()
    used = {
        entry["version"]
        for group in ("laufzeit", "windows", "monitoring", "daten", "bau")
        for entry in DATA[group]
    }
    assert {key for key in known if ":" in key} <= used


@pytest.mark.parametrize("name", sorted(DATA["python"]))
def test_license_matches_installed_package(name: str) -> None:
    """Nennt das installierte Paket einen SPDX-Ausdruck, steht genau der in der Liste."""
    try:
        metadata = importlib.metadata.metadata(name)
    except importlib.metadata.PackageNotFoundError:
        pytest.skip(f"{name} ist auf dieser Plattform nicht installiert")
    expression = metadata.get("License-Expression")
    if expression is None:
        pytest.skip(f"{name} nennt keinen SPDX-Ausdruck")
    assert DATA["python"][name]["lizenz"] == expression


def test_document_is_current() -> None:
    """Die Softwareliste im Paket ist der erzeugte Stand: python deploy/software_liste.py."""
    current = (ROOT / "src" / "infraportal" / "lizenzen" / "software-liste.md").read_text(
        encoding="utf-8"
    )
    assert current.replace("\r\n", "\n") == LISTE.render()


def test_document_lists_every_version() -> None:
    text = (ROOT / "src" / "infraportal" / "lizenzen" / "software-liste.md").read_text(
        encoding="utf-8"
    )
    for name, version in LISTE.pinned(ROOT / "requirements.txt").items():
        assert f"| {name} | {version} |" in text, name


def test_pins_in_the_project_match_the_requirements() -> None:
    """Sonst meldet ``pip check`` die Installation als widersprüchlich."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    pattern = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^\s;]+)", re.MULTILINE)
    installed = dict(pattern.findall((ROOT / "requirements.txt").read_text(encoding="utf-8")))
    pinned = dict(pattern.findall("\n".join(project["dependencies"])))
    assert pinned
    assert {name: installed.get(name) for name in pinned} == pinned

"""Der Vertrag „Der Kern importiert keine Anwendung“ deckt alle Kernmodule ab (seit 3.71.0).

import-linter prüft nur die Module, die der Vertrag nennt. Ein neues Modul im Kern, das dort
fehlt, dürfte Anwendungen importieren, ohne dass ``lint-imports`` es merkt.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "infraportal"
# Setzen zusammen (``web``) oder haben einen eigenen Vertrag (``integrations``).
OTHER_PACKAGES = {"web", "integrations"}


def _contracts() -> dict[str, dict[str, object]]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return {entry["id"]: entry for entry in project["tool"]["importlinter"]["contracts"]}


def _names(entry: dict[str, object], key: str) -> set[str]:
    values = entry[key]
    assert isinstance(values, list)
    return {str(value).removeprefix("infraportal.") for value in values}


def test_kern_vertrag_nennt_jedes_kernmodul() -> None:
    contracts = _contracts()
    apps = _names(contracts["anwendungen"], "modules")
    modules = {path.stem for path in PACKAGE.glob("*.py") if path.stem != "__init__"}
    packages = {
        path.name for path in PACKAGE.iterdir() if path.is_dir() and (path / "__init__.py").exists()
    }
    expected = modules | (packages - apps - OTHER_PACKAGES)
    assert _names(contracts["kern"], "source_modules") == expected


def test_kern_vertrag_verbietet_jede_anwendung() -> None:
    contracts = _contracts()
    apps = _names(contracts["anwendungen"], "modules")
    assert _names(contracts["kern"], "forbidden_modules") == apps
    assert _names(contracts["oberflaeche"], "source_modules") == apps


def test_ausnahmen_des_kerns_nennen_genaue_module() -> None:
    ignored = _contracts()["kern"]["ignore_imports"]
    assert isinstance(ignored, list)
    assert not [line for line in ignored if "*" in str(line)]

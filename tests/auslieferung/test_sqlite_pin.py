"""Die Pakete bringen eine SQLite ohne bekannte Fehler mit."""

from __future__ import annotations

import json
import re
from pathlib import Path

from infraportal.db import MINIMUM_SQLITE, sqlite_is_current

PIN = json.loads(
    (Path(__file__).parent.parent.parent / "deploy" / "sqlite.json").read_text(encoding="utf-8")
)


def test_pin_meets_minimum() -> None:
    assert tuple(int(part) for part in PIN["version"].split(".")) >= MINIMUM_SQLITE


def test_pin_id_matches_version() -> None:
    major, minor, patch = PIN["version"].split(".")
    assert PIN["id"] == f"{major}{int(minor):02d}{int(patch):02d}00"


def test_pin_has_both_checksums() -> None:
    assert set(PIN["sha3_256"]) == {"amalgamation", "dll-win-x64"}
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in PIN["sha3_256"].values())


def test_outdated_versions_are_recognized() -> None:
    assert not sqlite_is_current((3, 50, 4))
    assert not sqlite_is_current((3, 46, 1))
    assert sqlite_is_current((3, 53, 2))
    assert sqlite_is_current((3, 54, 1))


# --- Erkennung neuer Versionen durch Renovate -------------------------------------------------

_PAGE = """<!-- Download product data for scripts to read
PRODUCT,VERSION,RELATIVE-URL,SIZE-IN-BYTES,SHA3-HASH
PRODUCT,3.99.2,2027/sqlite-amalgamation-3990200.zip,2990966,{a}
PRODUCT,3.99.2,2027/sqlite-dll-win-x64-3990200.zip,1300000,{b}
PRODUCT,3.99.2,2027/sqlite-tools-linux-x64-3990200.zip,4324601,{a}
-->""".format(a="a" * 64, b="b" * 64)


def _pins():
    import importlib.util

    path = Path(__file__).parent.parent.parent / "deploy" / "sqlite_pins.py"
    spec = importlib.util.spec_from_file_location("sqlite_pins", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pins_are_read_from_the_download_page() -> None:
    assert _pins().pins_from_page(_PAGE, "3.99.2") == {
        "version": "3.99.2",
        "id": "3990200",
        "year": 2027,
        "sha3_256": {"amalgamation": "a" * 64, "dll-win-x64": "b" * 64},
    }


def test_a_version_missing_on_the_page_changes_nothing() -> None:
    import pytest

    with pytest.raises(ValueError, match="steht nicht auf der Download-Seite"):
        _pins().pins_from_page(_PAGE, "3.99.1")


def test_renovate_reads_the_version_from_the_pin_file() -> None:
    root = Path(__file__).parent.parent.parent
    config = json.loads((root / "renovate.json").read_text(encoding="utf-8"))
    manager = next(
        m for m in config["customManagers"] if m.get("depNameTemplate") == "sqlite/sqlite"
    )
    text = (root / "deploy" / "sqlite.json").read_text(encoding="utf-8")
    # Renovate nutzt benannte Gruppen in JavaScript-Schreibweise.
    pattern = manager["matchStrings"][0].replace("(?<", "(?P<")
    assert re.search(pattern, text)["currentValue"] == PIN["version"]
    extract = manager["extractVersionTemplate"].replace("(?<", "(?P<")
    assert re.match(extract, f"version-{PIN['version']}")["version"] == PIN["version"]
    assert re.match(extract, "vesion-3.45.1") is None  # Tippfehler-Tag im Spiegel

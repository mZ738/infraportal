"""Seit 3.42.0: Beispielskript lizenzen-melden.ps1 (Lizenzzahlen und Push-Prüfung aus Protokollen).

Läuft unter Windows PowerShell 5.1 gegen das nachgebaute Portal aus test_uebergabe_skript.py;
ohne PowerShell übersprungen.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ..sap.test_uebergabe_skript import POWERSHELL, SCRIPTS, TOKEN, Portal, run

SCRIPT = SCRIPTS / "lizenzen-melden.ps1"
PATTERNS = [
    "-CodePattern",
    r"exit code (\d+)",
    "-PurchasedPattern",
    r"Licenses total:\s*(\d+)",
    "-UsedPattern",
    r"Licenses in use:\s*(\d+)",
]

pytestmark = pytest.mark.skipif(
    not POWERSHELL.is_file(), reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)"
)


@pytest.fixture
def logs(tmp_path: Path) -> Path:
    folder = tmp_path / "protokolle"
    folder.mkdir()
    (folder / "A-2026-12-04 0800.csv").write_text(
        "Licenses total: 50\nLicenses in use: 20\nexit code 0;\n", encoding="utf-8"
    )
    (folder / "A-2026-12-03 0800.csv").write_text("Licenses total: 1\nexit code 0;\n")
    old = time.time() - 3600
    os.utime(folder / "A-2026-12-03 0800.csv", (old, old))
    (folder / "B-2026-12-04 0800.csv").write_text("Licenses total: 10\nexit code 3;\n")
    stale = folder / "C-2026-11-01 0800.csv"
    stale.write_text("Licenses total: 5\nLicenses in use: 5\nexit code 0;\n")
    long_ago = time.time() - 10 * 3600
    os.utime(stale, (long_ago, long_ago))
    return folder


@pytest.fixture
def portal() -> Iterator[Portal]:
    found = Portal()
    yield found
    found.close()


@pytest.fixture
def token(tmp_path: Path) -> Path:
    path = tmp_path / "token.txt"
    path.write_text(TOKEN + "\n", encoding="utf-8")
    return path


def call(logs: Path, *extra: str):
    return run(
        SCRIPT,
        "-LogPath",
        str(logs),
        "-Keys",
        "A,B,C",
        "-Source",
        "Beispielprogramm",
        "-Collector",
        "verwaltung01.firma.example",
        "-IntervalMinutes",
        "360",
        *PATTERNS,
        *extra,
    )


def test_reports_numbers_and_checks(logs: Path, portal: Portal, token: Path) -> None:
    result = call(logs, "-PortalUrl", portal.url, "-TokenFile", str(token))
    assert result.returncode == 0, result.stderr
    assert TOKEN not in result.stdout + result.stderr
    (lic_method, lic_path, licenses), (_, check_path, checks) = portal.seen
    assert (lic_method, lic_path, check_path) == (
        "POST",
        "/api/v1/licenses/report",
        "/api/v1/monitoring/checks",
    )
    # Die neueste Datei je Schlüssel; C nur mit zu alter Datei: keine Lizenzmeldung.
    assert licenses == {
        "source": "Beispielprogramm",
        "entries": [
            {"key": "A", "name": "A", "purchased": 50, "used": 20},
            {"key": "B", "name": "B", "purchased": 10, "used": None},
        ],
    }
    assert checks["collector"] == "verwaltung01.firma.example"
    found = {
        c["name"]: (c["status"], c["message"], c["interval_minutes"]) for c in checks["checks"]
    }
    assert found["Beispielprogramm: A"] == ("ok", "Exit-Code 0", 360)
    assert found["Beispielprogramm: B"] == ("critical", "Exit-Code 3", 360)
    assert found["Beispielprogramm: C"][0] == "critical"
    assert "kein aktuelles Protokoll" in found["Beispielprogramm: C"][1]


def test_dry_run_sends_nothing(logs: Path, portal: Portal) -> None:
    result = call(logs, "-DryRun")
    assert result.returncode == 0, result.stderr
    assert portal.seen == []
    assert "/api/v1/monitoring/checks" in result.stdout
    body = result.stdout.split("/api/v1/monitoring/checks", 1)[1]
    assert json.loads(body)["checks"][1]["message"] == "Exit-Code 3"


def test_refusal_and_plain_http(logs: Path, token: Path) -> None:
    refusing = Portal(status=422)
    try:
        result = call(logs, "-PortalUrl", refusing.url, "-TokenFile", str(token))
    finally:
        refusing.close()
    assert result.returncode == 2
    assert "HTTP 422 (validation_error)" in result.stderr
    assert TOKEN not in result.stdout + result.stderr
    plain = call(logs, "-PortalUrl", "http://portal.firma.example", "-TokenFile", str(token))
    assert plain.returncode == 1
    assert "https://" in plain.stderr

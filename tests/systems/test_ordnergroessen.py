"""Seit 2.11.0: Größe ausgewählter Ordner je System (Abfrage, Meldung, Anzeige, API)."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.env import ConfigError
from infraportal.systems import inventory as inv
from infraportal.systems.config import load_inventory_settings
from infraportal.systems.models import Folder
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import login
from .conftest import AUTH, READ_AUTH, REPORT, report

FQDN = "web01.firma.example"
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
BS = chr(92)
TEMP = f"C:{BS}Temp"
STORE = f"C:{BS}Ablage Installationsdateien"
MISSING = f"D:{BS}fehlt"

FOLDERS = [
    {"path": TEMP, "exists": True, "size": str(3 * 1024**3), "files": "1200", "complete": True},
    {
        "path": STORE,
        "exists": True,
        "size": "5242880",
        "files": "7",
        "complete": False,
        "reason": "time",
    },
    {"path": MISSING, "exists": False, "size": "0", "files": "0", "complete": True},
]


def with_folders(**changes: object) -> dict:
    return report(name=FQDN, folders=FOLDERS, **changes)


def test_report_with_folders_is_parsed_and_old_reports_stay_valid() -> None:
    parsed = parse_report(with_folders())
    assert [f.path for f in parsed.folders] == [STORE, TEMP, MISSING]
    assert parsed.folders[1] == Folder(TEMP, True, 3 * 1024**3, 1200, True)
    assert (parsed.folders[0].complete, parsed.folders[2].exists) == (False, False)
    assert parsed.folders[0].reason_title == "unvollständig: Zeit abgelaufen"
    assert parse_report(report()).folders == ()


@pytest.mark.parametrize(
    ("size", "label"),
    [
        (0, "0 Byte"),
        (1023, "1023 Byte"),
        (1536, "1,5 KB"),
        (5242880, "5,0 MB"),
        (3 * 1024**3, "3,0 GB"),
        (5000 * 1024**3, "5000,0 GB"),
    ],
)
def test_size_is_shown_in_a_fitting_unit(size: int, label: str) -> None:
    assert Folder(TEMP, True, size, 1, True).size_label == label


@pytest.mark.parametrize(
    ("folders", "field"),
    [
        ("x", "folders"),
        ([{"exists": True}], r"folders\[0\]"),
        ([{"path": TEMP, "size": "-1"}], r"folders\[0\].size"),
        ([{"path": TEMP, "exists": "vielleicht"}], r"folders\[0\].exists"),
        ([{"path": TEMP}] * 51, "höchstens 50"),
    ],
)
def test_invalid_folders_name_the_field(folders: object, field: str) -> None:
    with pytest.raises(ReportError, match=field):
        parse_report(report(folders=folders))


def test_each_report_replaces_the_folders(repository: SystemRepository) -> None:
    first = repository.store_report(parse_report(with_folders()), now=NOW, history_days=30)
    system = repository.get_system(first.system_id)
    assert [f.path for f in system.folders] == [STORE, TEMP, MISSING]
    repository.store_report(
        parse_report(report(name=FQDN, folders=FOLDERS[:1])), now=NOW, history_days=30
    )
    assert [f.path for f in repository.get_system(first.system_id).folders] == [TEMP]
    # Eine Meldung ohne das Feld (älteres Skript, keine Ordner eingestellt) zeigt keine mehr.
    repository.store_report(parse_report(report(name=FQDN)), now=NOW, history_days=30)
    assert repository.get_system(first.system_id).folders == ()


def test_server_page_and_api_show_the_folders(client: TestClient) -> None:
    sent = client.post(REPORT, json=with_folders(), headers=AUTH)
    assert sent.status_code == 200, sent.text
    listed = client.get("/api/v1/systems", headers=READ_AUTH).json()[0]["folders"]
    assert listed[1] == {
        "path": TEMP,
        "exists": True,
        "size_bytes": 3 * 1024**3,
        "file_count": 1200,
        "complete": True,
        "reason": "",
    }
    assert listed[0]["reason"] == "time"
    assert login(client).status_code == 303
    page = client.get(f"/systems/systems/{sent.json()['id']}").text
    assert 'Ordnergrößen <span class="muted">(3)</span>' in page
    assert f">{TEMP}</td>" in page
    assert ">3,0 GB</td>" in page
    assert ">mindestens 5,0 MB</td>" in page
    assert ">unvollständig: Zeit abgelaufen</span>" in page
    assert ">nicht vorhanden</span>" in page


def test_server_page_without_folders_has_no_such_section(client: TestClient) -> None:
    sent = client.post(REPORT, json=report(name=FQDN), headers=AUTH)
    assert login(client).status_code == 303
    assert "Ordnergrößen" not in client.get(f"/systems/systems/{sent.json()['id']}").text


def test_setting_takes_local_folders_one_per_entry() -> None:
    raw = f"{TEMP}, {STORE}{BS} ,{TEMP.lower()}"
    settings = load_inventory_settings({"INVENTORY_FOLDERS": raw})
    assert settings.folders == (TEMP, STORE)
    assert load_inventory_settings({}).folders == ()


@pytest.mark.parametrize(
    "path",
    [
        f"C:{BS}",
        "C:",
        "Temp",
        f"{BS}{BS}server{BS}freigabe",
        f"C:{BS}a'b",
        f"C:{BS}a{chr(0x2019)}b",
        f"C:{BS}a{BS}..{BS}b",
        f"C:{BS}a;b",
        f"C:{BS}$env",
        f"C:{BS}a`b",
        f"C:{BS}" + "x" * 240,
    ],
)
def test_setting_rejects_what_is_not_a_plain_local_folder(path: str) -> None:
    with pytest.raises(ConfigError, match="INVENTORY_FOLDERS"):
        load_inventory_settings({"INVENTORY_FOLDERS": path})


@pytest.mark.parametrize(
    ("reason", "title"),
    [
        ("access", "unvollständig: Teile nicht lesbar"),
        ("", "unvollständig"),
        ("etwas anderes", "unvollständig"),
    ],
)
def test_reason_of_an_incomplete_size(reason: str, title: str) -> None:
    """Ältere Meldungen (2.11.0) nennen keinen Grund; ein unbekannter wird nicht übernommen."""
    folder = {"path": TEMP, "exists": True, "size": "1", "files": "1", "complete": False}
    parsed = parse_report(report(folders=[{**folder, "reason": reason}])).folders[0]
    assert parsed.reason_title == title
    assert parsed.reason in ("", "access")


def test_time_for_the_folders_is_a_setting() -> None:
    assert load_inventory_settings({}).folder_seconds == 20
    assert load_inventory_settings({"INVENTORY_FOLDER_SECONDS": "300"}).folder_seconds == 300
    for value in ("4", "601", "viel"):
        with pytest.raises(ConfigError, match="INVENTORY_FOLDER_SECONDS"):
            load_inventory_settings({"INVENTORY_FOLDER_SECONDS": value})


def test_migration_from_schema_31_keeps_folders(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:31]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 31")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO system_folders (system_id, position, path, present, size_bytes,"
            " file_count, complete) VALUES (4, 0, ?, 1, 2048, 3, 0)",
            (TEMP,),
        )
    Database(path).migrate()
    assert SystemRepository(Database(path)).get_system(4).folders == (
        Folder(TEMP, True, 2048, 3, False, ""),
    )


def test_setting_rejects_too_many_folders() -> None:
    many = ",".join(f"C:{BS}ordner{number}" for number in range(21))
    with pytest.raises(ConfigError, match="höchstens 20"):
        load_inventory_settings({"INVENTORY_FOLDERS": many})


def test_query_passes_the_folders_as_quoted_arguments() -> None:
    script = inv.build_script((TEMP, STORE))
    assert script.endswith(f"}} 20 '{TEMP}' '{STORE}' | ConvertTo-Json -Depth 6 -Compress")
    assert f"}} 90 '{TEMP}' |" in inv.build_script((TEMP,), 90)
    assert inv.build_script().endswith("\n} | ConvertTo-Json -Depth 6 -Compress")


def test_migration_from_schema_30_keeps_systems(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:30]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 30")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (stamp, stamp),
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 32
    assert SystemRepository(Database(path)).get_system(4).folders == ()


# --- Der Block an der echten PowerShell ------------------------------------------------------

_POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)


@pytest.mark.skipif(
    not _POWERSHELL.is_file(), reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)"
)
def test_real_powershell_measures_files_in_subfolders(tmp_path: Path) -> None:
    root = tmp_path / "ordner mit leerzeichen"
    (root / "a" / "b").mkdir(parents=True)
    (root / "eins.bin").write_bytes(b"x" * 1000)
    (root / "a" / "b" / "zwei.bin").write_bytes(b"x" * 2500)
    (root / "a" / "leer.txt").write_bytes(b"")
    missing = tmp_path / "fehlt"
    script = inv.build_script((str(root), str(missing))).replace(
        "| ConvertTo-Json -Depth 6 -Compress",
        "| ForEach-Object { 'WERT ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("
        "(ConvertTo-Json -InputObject @($_.folders) -Compress))) }",
    )
    # Als Datei: Der ganze Block ist für -EncodedCommand zu lang. Mit BOM liest 5.1 UTF-8.
    file = tmp_path / "abfrage-test.ps1"
    file.write_text(script, encoding="utf-8-sig")
    result = subprocess.run(  # noqa: S603 - fester Pfad, eigener Text
        [
            str(_POWERSHELL),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(file),
        ],
        capture_output=True,
        timeout=180,
        check=False,
    )
    lines = result.stdout.decode("ascii", "replace").splitlines()
    values = [line[5:] for line in lines if line.startswith("WERT ")]
    assert values, result.stderr.decode("ascii", "replace")[-400:]
    folders = json.loads(base64.b64decode(values[0]).decode("utf-8"))
    assert folders == [
        {
            "path": str(root),
            "exists": True,
            "size": "3500",
            "files": "3",
            "complete": True,
            "reason": "",
        },
        {
            "path": str(missing),
            "exists": False,
            "size": "0",
            "files": "0",
            "complete": True,
            "reason": "",
        },
    ]
    # Was das Portal daraus macht.
    parsed = parse_report(report(folders=folders))
    assert {f.path: f.size_bytes for f in parsed.folders} == {str(root): 3500, str(missing): 0}

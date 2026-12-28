"""Seit 3.1.0: Verlauf der letzten Läufe je geplanter Aufgabe und Ergebnis im Klartext."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.systems import inventory as inv
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import login
from .conftest import AUTH, REPORT, report

NOW = datetime.now(UTC).replace(microsecond=0)
BS = chr(92)
TASK = BS + "Sicherung"
NOT_FOUND = 2147942402  # 0x80070002, wie das Ereignisprotokoll ihn schreibt (ohne Vorzeichen)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def task(runs: object = None, **changes: object) -> dict:
    entry: dict = {
        "path": TASK,
        "enabled": True,
        "state": "Ready",
        "last_run": stamp(NOW - timedelta(hours=3)),
        "last_result": "2",
        "next_run": "",
        "missed": "0",
        "account": "S-1-5-18",
    }
    if runs is not None:
        entry["runs"] = runs
    entry.update(changes)
    return entry


def run(hours_ago: int, result: object) -> str:
    return f"{stamp(NOW - timedelta(hours=hours_ago))}={result}"


def runs(*items: str) -> str:
    return ";".join(items)


def test_runs_are_parsed_newest_first_and_missing_means_unknown() -> None:
    text = runs(run(50, 0), run(2, NOT_FOUND), run(26, 0))
    parsed = parse_report(report(tasks=[task(text)]))
    found = parsed.tasks[0]
    assert [r.result for r in found.runs] == [NOT_FOUND, 0, 0]
    assert [r.ok for r in found.runs] == [False, True, True]
    assert found.failed_runs == 1
    assert found.last_ok_run == NOW - timedelta(hours=26)
    assert found.runs[0].result_hex == "0x80070002"
    # Im Protokoll ist der Rückgabewert eines Programms als Windows-Fehler verpackt.
    assert found.runs[0].result_title == "Rückgabewert oder Windows-Fehler 2"
    # Ohne "runs": Protokoll der Aufgabenplanung aus oder nicht lesbar.
    assert parse_report(report(tasks=[task()])).tasks[0].runs is None
    # Leerer Text: Protokoll an, aber kein Lauf im Zeitraum.
    assert parse_report(report(tasks=[task("")])).tasks[0].runs == ()
    assert len(parse_report(report(tasks=[task(run(1, 0))])).tasks[0].runs) == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ([], "tasks[0].runs: Text erwartet"),
        (";".join([run(1, 0)] * 21), "tasks[0].runs: höchstens 20"),
        (run(1, "kaputt"), "tasks[0].runs[0].result: Zahl erwartet"),
        ("ohne-trenner", "tasks[0].runs[0]"),
    ],
    # Feste IDs: run() enthält die aktuelle Uhrzeit; als ID wäre sie bei jeder Sammlung anders
    # (pytest-xdist bricht dann ab, „Different tests were collected“).
    ids=["kein-text", "21-laeufe", "ergebnis-kein-zahl", "ohne-trenner"],
)
def test_invalid_runs_name_the_field(text: object, message: str) -> None:
    with pytest.raises(ReportError) as caught:
        parse_report(report(tasks=[task(text)]))
    assert message in str(caught.value)


def test_runs_are_stored_and_replaced_with_the_next_report(repository: SystemRepository) -> None:
    first = parse_report(report(tasks=[task(runs(run(2, NOT_FOUND), run(26, 0)))]))
    system_id = repository.store_report(first, now=NOW).system_id
    stored = repository.tasks(system_id)[system_id][0]
    assert [(r.at, r.result) for r in stored.runs] == [
        (NOW - timedelta(hours=2), NOT_FOUND),
        (NOW - timedelta(hours=26), 0),
    ]
    repository.store_report(parse_report(report(tasks=[task()])), now=NOW)
    assert repository.tasks(system_id)[system_id][0].runs is None


def test_detail_page_shows_history_and_result_text(client: TestClient) -> None:
    payload = report(tasks=[task(runs(run(2, NOT_FOUND), run(26, 0)))])
    assert client.post(REPORT, json=payload, headers=AUTH).status_code == 200
    login(client)
    page = client.get("/systems/").text
    system_id = int(page.split('href="/systems/systems/')[1].split('"')[0])
    detail = client.get(f"/systems/systems/{system_id}").text
    assert "2 Läufe in 14 Tagen, 1 fehlgeschlagen" in detail
    assert "Zuletzt erfolgreich:" in detail
    assert "Datei nicht gefunden" in detail
    # Ergebnis der letzten Ausführung im Klartext unter der Hex-Zahl.
    assert "0x00000002" in detail


def test_migration_from_schema_36_keeps_tasks_without_history(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    moment = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:36]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 36")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (moment, moment),
        )
        conn.execute(
            "INSERT INTO system_tasks (system_id, path, enabled, last_result) VALUES (4, ?, 1, 2)",
            (TASK,),
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 37
    kept = SystemRepository(Database(path)).tasks(4)[4][0]
    assert kept.path == TASK
    assert kept.runs is None


def test_collection_block_reads_the_task_log() -> None:
    for needle in (
        "Microsoft-Windows-TaskScheduler/Operational",
        "Id = 201, 101, 203",
        "$taskLog.IsEnabled",
        "-NotePropertyName runs",
    ):
        assert needle in inv.SCRIPT


def test_collection_script_passes_the_history_on() -> None:
    """Das Sammelskript baut die Aufgaben mit fester Feldliste neu auf; "runs" muss dabei sein.

    Fehlerfall: Der Block lieferte den Verlauf, die Datei enthielt ihn nicht.
    """
    root = Path(__file__).resolve().parents[2]
    script = (root / "deploy" / "skripte" / "system-abfrage.ps1").read_text(encoding="utf-8-sig")
    assert '$taskEntry["runs"] = [string]$_.runs' in script

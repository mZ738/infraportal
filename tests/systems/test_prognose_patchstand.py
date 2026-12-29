"""Seit 2.1.0: Speicherplatz-Prognose und Patch-Stand."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version, utc_now
from infraportal.forecast import REASON_FAR, REASON_FEW, REASON_FLAT, Sample, forecast
from infraportal.runtime_settings import DEFINITIONS
from infraportal.systems.patchstate import (
    STATE_CURRENT,
    STATE_MISSING,
    STATE_REBOOT,
    STATE_UNKNOWN,
    TopRevision,
    assess,
    due_patchday,
    patchday,
    top_revisions,
)
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import login
from .conftest import report

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
GB = 1024**3


def samples(used_gb: list[float], *, size_gb: int = 100, step_days: int = 1) -> list[Sample]:
    """Messungen im Abstand von ``step_days``, die letzte genau jetzt."""
    count = len(used_gb)
    return [
        Sample(
            NOW - timedelta(days=(count - 1 - index) * step_days),
            size_gb * GB,
            int((size_gb - used) * GB),
        )
        for index, used in enumerate(used_gb)
    ]


# --- Prognose ------------------------------------------------------------------------------


def test_forecast_extends_steady_growth() -> None:
    result = forecast(samples([50 + day for day in range(11)]), NOW)
    assert result.days == 40  # 60 GB belegt, 40 frei, 1 GB je Tag
    assert result.growth_per_day == pytest.approx(GB)
    assert (result.uncertain, result.reason, result.points, result.since) == (False, "", 11, None)


def test_forecast_needs_five_points_over_seven_days() -> None:
    assert forecast(samples([50, 51, 52, 53]), NOW).reason == REASON_FEW
    # Fünf Punkte, aber nur über vier Tage.
    assert forecast(samples([50, 51, 52, 53, 54]), NOW).reason == REASON_FEW
    assert forecast(samples([50, 52, 54, 56, 58], step_days=2), NOW).days == 42


def test_forecast_only_with_growth_and_not_beyond_ten_years() -> None:
    assert forecast(samples([50.0] * 10), NOW).reason == REASON_FLAT
    assert forecast(samples([60 - day for day in range(10)]), NOW).reason == REASON_FLAT
    slow = forecast(samples([50 + day * 0.001 for day in range(10)]), NOW)
    assert (slow.reason, slow.days) == (REASON_FAR, None)


def test_forecast_restarts_after_a_jump_or_a_resize() -> None:
    # Aufräumen von 80 auf 40 GB (mehr als 10 % der Größe): Es zählt nur der Verlauf danach.
    after_cleanup = samples([76, 77, 78, 79, 80, 40, 41, 42, 43, 44, 45, 46, 47, 48])
    result = forecast(after_cleanup, NOW)
    assert result.days == 52
    assert result.since == NOW - timedelta(days=8)
    # Vergrößert: die Messungen mit der alten Größe zählen nicht mehr.
    resized = [
        *samples([50, 51, 52, 53, 54, 55]),
        Sample(NOW + timedelta(days=1), 200 * GB, 144 * GB),
    ]
    assert forecast(resized, NOW + timedelta(days=1)).reason == REASON_FEW


def test_forecast_marks_scattered_values_as_uncertain() -> None:
    scattered = forecast(samples([50, 58, 51, 59, 52, 60, 53, 61, 54, 62]), NOW)
    assert scattered.days is not None
    assert scattered.uncertain


def test_forecast_ignores_samples_outside_the_window() -> None:
    old = [Sample(NOW - timedelta(days=90 + day), 100 * GB, 10 * GB) for day in range(10)]
    assert forecast(old, NOW, window_days=30).points == 0


# --- Patchday ------------------------------------------------------------------------------


def test_patchday_is_the_second_tuesday() -> None:
    assert patchday(2026, 11) == date(2026, 11, 10)
    assert patchday(2026, 9) == date(2026, 9, 8)
    assert patchday(2026, 12) == date(2026, 12, 8)
    # Innerhalb der Karenz zählt noch der Patchday des Vormonats.
    assert due_patchday(date(2026, 11, 20), 14) == date(2026, 10, 13)
    assert due_patchday(date(2026, 11, 24), 14) == date(2026, 11, 10)
    assert due_patchday(date(2026, 1, 5), 14) == date(2025, 12, 9)


def server(**changes: object) -> SimpleNamespace:
    values = {
        "has_report": True,
        "os_family": "windows",
        "os_build": "26100",
        "os_revision": "32230",
        "last_update": "2026-11-12",
        "last_boot": NOW - timedelta(days=3),
        "reboot_pending": False,
    }
    values.update(changes)
    return SimpleNamespace(**values)


TOP = TopRevision(32230, NOW - timedelta(days=20), servers=3)


def test_server_with_lower_revision_than_the_fleet_misses_the_patchday() -> None:
    behind = assess(server(os_revision="30218", last_update=""), TOP, NOW)
    assert behind.state == STATE_MISSING
    assert behind.reasons == (
        "Revision 30218, andere Server mit Build 26100 haben 32230 seit 20 Tagen.",
    )
    # Die höhere Revision ist erst seit fünf Tagen bekannt: noch Karenz.
    fresh = TopRevision(32230, NOW - timedelta(days=5), servers=3)
    assert assess(server(os_revision="30218", last_update=""), fresh, NOW).state == STATE_CURRENT


def test_server_with_old_update_date_misses_the_patchday() -> None:
    old = assess(server(last_update="2026-10-20"), TOP, NOW)
    assert old.state == STATE_MISSING
    assert old.reasons == ("Letztes Update am 20.10.2026, der Patchday war am 10.11.2026.",)
    assert assess(server(last_update="2026-11-12"), TOP, NOW).state == STATE_CURRENT


def test_reboot_unknown_and_other_systems() -> None:
    assert assess(server(reboot_pending=True), TOP, NOW).state == STATE_REBOOT
    # Fehlt der Patchday, steht das vor dem Neustart.
    both = assess(server(reboot_pending=True, last_update="2026-10-01"), TOP, NOW)
    assert both.state == STATE_MISSING
    alone = TopRevision(32230, NOW, servers=1)
    assert assess(server(last_update=""), alone, NOW).state == STATE_UNKNOWN
    assert assess(server(has_report=False), None, NOW).state == STATE_UNKNOWN
    linux = assess(server(os_family="linux", os_revision=""), None, NOW)
    assert (linux.state, linux.reasons) == (
        STATE_UNKNOWN,
        ("Kein Windows: Der Patchday wird nicht beurteilt.",),
    )
    assert assess(server(os_family="linux", reboot_pending=True), None, NOW).state == STATE_REBOOT
    long_running = assess(server(last_boot=NOW - timedelta(days=60)), TOP, NOW)
    assert (long_running.uptime_days, long_running.long_uptime) == (60, True)


def test_top_revision_counts_only_windows_servers_with_a_number() -> None:
    seen = {("26100", "32230"): NOW - timedelta(days=9)}
    tops = top_revisions(
        [
            server(),
            server(os_revision="30218"),
            server(os_revision=""),
            server(os_family="linux", os_build="26100", os_revision="99999"),
            server(os_build="20348", os_revision="100"),
        ],
        seen,
        NOW,
    )
    assert tops["26100"] == TopRevision(32230, NOW - timedelta(days=9), servers=2)
    assert tops["20348"] == TopRevision(100, NOW, servers=1)


# --- Datenbank -----------------------------------------------------------------------------


def test_migration_from_schema_24_keeps_systems_and_fills_the_revisions(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-11-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:24]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 24")
        for system_id, name, revision in (
            (1, "a.firma.example", "32230"),
            (2, "b.firma.example", ""),
        ):
            conn.execute(
                "INSERT INTO systems (id, name, os_build, os_revision, first_report_at,"
                " last_report_at, report_count) VALUES (?, ?, '26100', ?, ?, ?, 1)",
                (system_id, name, revision, stamp, stamp),
            )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 25
    repository = SystemRepository(Database(path))
    assert [system.name for system in repository.list_systems()] == [
        "a.firma.example",
        "b.firma.example",
    ]
    assert repository.revision_first_seen() == {
        ("26100", "32230"): datetime(2026, 11, 1, tzinfo=UTC)
    }


def windows(name: str, revision: str, **os_changes: object) -> dict:
    os_data = {
        "family": "windows",
        "name": "Microsoft Windows Server 2025 Standard",
        "version": "10.0.26100",
        "build": "26100",
        "revision": revision,
        "reboot_pending": False,
        "last_boot": (utc_now() - timedelta(days=2)).isoformat(),
        "last_update": "",
    }
    os_data.update(os_changes)
    return report(name=name, fqdn=name, os=os_data)


def test_repository_remembers_when_a_revision_was_first_seen(repository: SystemRepository) -> None:
    first = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
    repository.store_report(parse_report(windows("a.firma.example", "32230")), now=first)
    repository.store_report(
        parse_report(windows("b.firma.example", "32230")), now=first + timedelta(days=3)
    )
    assert repository.revision_first_seen() == {("26100", "32230"): first}


# --- Oberfläche ----------------------------------------------------------------------------


@pytest.fixture
def filled(client: TestClient, repository: SystemRepository) -> TestClient:
    """Drei Windows-Server: aktuell, zurück und mit Neustart; einer mit wachsendem Laufwerk."""
    today = utc_now()
    for day in range(20, -1, -1):
        moment = today - timedelta(days=day)
        disks = [{"name": "D:", "size": str(100 * GB), "free": str(int((30 - (20 - day)) * GB))}]
        data = windows("voll.firma.example", "32230")
        data["disks"] = disks
        repository.store_report(parse_report(data), now=moment)
    old = today - timedelta(days=30)
    repository.store_report(parse_report(windows("zurueck.firma.example", "30218")), now=old)
    repository.store_report(
        parse_report(windows("neustart.firma.example", "32230", reboot_pending=True)), now=old
    )
    login(client)
    return client


def test_list_shows_forecast_and_the_new_filters(filled: TestClient) -> None:
    page = filled.get("/systems/").text
    assert 'title="Laufwerk D:">10 Tagen</span>' in page
    assert "Patchday fehlt (1)" in page
    assert "Neustart ausstehend (1)" in page
    assert "Laufwerk voll in unter 30 Tagen (1)" in page
    behind = filled.get("/systems/", params={"status": "patch_missing"}).text
    assert "zurueck.firma.example" in behind
    assert "voll.firma.example" not in behind
    filling = filled.get("/systems/", params={"status": "disk_filling"}).text
    assert "voll.firma.example" in filling
    assert "neustart.firma.example" not in filling
    reboot = filled.get("/systems/", params={"status": "reboot"}).text
    assert "neustart.firma.example" in reboot
    assert "zurueck.firma.example" not in reboot


def test_patch_overview_orders_by_urgency_and_explains(filled: TestClient) -> None:
    page = filled.get("/systems/patches").text
    # Seit 3.70.0 eine Seite „Patches“ mit den Reitern „Je Server“ und „Je Patch“.
    assert "<h1>Patches</h1>" in page
    assert '<a href="/systems/patches" aria-current="page">Je Server</a>' in page
    assert '<a href="/systems/patch-search">Je Patch</a>' in page
    assert ">Patches</a>" in page
    assert ">Patch suchen</a>" not in page
    assert page.index("zurueck.firma.example") < page.index("neustart.firma.example")
    assert page.index("neustart.firma.example") < page.index("voll.firma.example")
    assert "Revision 30218, andere Server mit Build 26100 haben 32230 seit 20 Tagen." in page
    assert "Patchday fehlt (1)" in page
    only = filled.get("/systems/patches", params={"state": "reboot"}).text
    assert "neustart.firma.example" in only
    assert "zurueck.firma.example" not in only
    export = filled.get("/systems/patches.csv")
    assert export.headers["content-disposition"].startswith(
        'attachment; filename="patch-stand.csv"'
    )
    lines = export.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("Server;Betriebssystem;Build;Höchste Revision des Builds;")
    assert lines[1].startswith("zurueck.firma.example;")
    assert ";Patchday fehlt;" in lines[1]
    assert len(lines) == 4


def test_detail_explains_the_patch_state_and_the_forecast(filled: TestClient) -> None:
    systems = {s.name: s.id for s in filled.app.state.systems.state.repository.list_systems()}
    behind = filled.get(f"/systems/systems/{systems['zurueck.firma.example']}").text
    assert '<span class="pill">Patchday fehlt</span>' in behind
    assert "andere Server mit Build 26100 haben 32230" in behind
    growing = filled.get(f"/systems/systems/{systems['voll.firma.example']}").text
    assert '<span class="pill">etwa 10 Tagen</span>' in growing
    assert "wächst um 1.00 GB je Tag" in growing


def test_server_export_ends_with_forecast_and_patch_state(filled: TestClient) -> None:
    lines = filled.get("/systems/systems.csv").content.decode("utf-8-sig").splitlines()
    assert lines[0].endswith(
        ";Letzte Meldung;Voll in Tagen;Patch-Stand;Produkte;Umgebung;Hinweise;Mandanten"
        ";Verantwortlich;Vertretung;Reifegrad (%);Stufe"
    )
    row = next(line for line in lines if line.startswith("voll.firma.example;"))
    assert ";10;aktuell;;;;;;;" in row


def test_new_settings_are_defined_for_the_systems_tab() -> None:
    keys = {definition.key for definition in DEFINITIONS}
    assert {
        "SYSTEMS_PATCH_GRACE_DAYS",
        "SYSTEMS_UPTIME_WARN_DAYS",
        "SYSTEMS_FORECAST_WINDOW_DAYS",
        "SYSTEMS_FORECAST_WARN_DAYS",
        "SYSTEMS_FORECAST_JUMP_PERCENT",
    } <= keys

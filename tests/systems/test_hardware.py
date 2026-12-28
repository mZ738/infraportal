"""Seit 1.37.0: Hardware, Datenträger mit Verlauf, Patchstand und Dienste je System."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.systems.models import CHANGE_OS
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import login
from .conftest import AUTH, READ_AUTH, REPORT, report

FQDN = "web01.firma.example"
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
GB = 1024**3


def full(**changes: object) -> dict:
    """Meldung wie von abfrage.ps1 ab 1.37.0: Zahlen als Text, wie PowerShell sie sendet."""
    data = report(
        name=FQDN,
        os={
            "family": "windows",
            "name": "Microsoft Windows Server 2025 Standard",
            "version": "10.0.26100",
            "build": "26100",
            "display_version": "24H2",
            "revision": "32230",
            "reboot_pending": False,
        },
        hardware={
            "cpu": "Beispiel-CPU 3,0 GHz",
            "cores": "4",
            "logical": "8",
            "memory": str(16 * GB),
        },
        disks=[
            {
                "name": "D:",
                "label": "Daten",
                "filesystem": "NTFS",
                "size": str(100 * GB),
                "free": str(5 * GB),
            },
            {
                "name": "C:",
                "label": "Windows",
                "filesystem": "NTFS",
                "size": str(80 * GB),
                "free": str(60 * GB),
            },
        ],
        services=[
            {
                "name": "W3SVC",
                "display_name": "WWW-Publishingdienst",
                "status": "Running",
                "start_type": "Automatic",
                "account": "LocalSystem",
            },
            {
                "name": "AppPool",
                "display_name": "Anwendung",
                "status": "Stopped",
                "start_type": "Manual",
                "account": "FIRMA\\svc-app",
            },
        ],
        missing=[],
    )
    data.update(changes)
    return data


def test_report_reads_hardware_disks_patch_level_and_services() -> None:
    parsed = parse_report(full())
    assert (parsed.os_display_version, parsed.os_revision, parsed.reboot_pending) == (
        "24H2",
        "32230",
        False,
    )
    assert parsed.hardware.cpu_cores == 4
    assert parsed.hardware.cpu_logical == 8
    assert parsed.hardware.memory_bytes == 16 * GB
    assert [d.name for d in parsed.disks] == ["C:", "D:"]
    assert parsed.disks[1].used_percent == 95
    assert [s.name for s in parsed.services] == ["AppPool", "W3SVC"]
    # Ältere Meldungen ohne die neuen Felder bleiben gültig.
    old = parse_report(report())
    assert (old.hardware.cpu_logical, old.disks, old.services, old.reboot_pending) == (
        None,
        (),
        (),
        None,
    )


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"hardware": {"memory": "viel"}}, "hardware.memory"),
        ({"hardware": "x"}, "hardware"),
        ({"disks": [{"name": "C:", "size": "10", "free": "11"}]}, r"disks\[0\].free"),
        ({"disks": [{"name": "C:", "size": "10"}]}, r"disks\[0\]"),
        ({"disks": [{"name": "C:", "size": "-1", "free": "0"}]}, r"disks\[0\].size"),
        ({"services": "x"}, "services"),
        ({"os": {"family": "windows", "reboot_pending": "vielleicht"}}, "os.reboot_pending"),
    ],
)
def test_invalid_new_fields_name_the_field(change: dict, field: str) -> None:
    with pytest.raises(ReportError, match=field):
        parse_report(full(**change))


def test_store_keeps_disks_with_history_and_replaces_services(repository: SystemRepository) -> None:
    first = repository.store_report(parse_report(full()), now=NOW, history_days=30)
    later = full(
        disks=[
            {
                "name": "D:",
                "label": "Daten",
                "filesystem": "NTFS",
                "size": str(100 * GB),
                "free": str(2 * GB),
            }
        ],
        services=[{"name": "W3SVC", "status": "Stopped", "start_type": "Manual"}],
    )
    repository.store_report(parse_report(later), now=NOW + timedelta(days=1), history_days=30)
    system = repository.get_system(first.system_id)
    assert system.hardware.memory_bytes == 16 * GB
    assert system.memory_gb == "16,0"
    assert system.build_label == "26100.32230"
    assert [d.name for d in system.disks] == ["D:"]
    assert system.fullest_disk.used_percent == 98
    services = repository.services(first.system_id)
    assert [(s.name, s.status) for s in services] == [("W3SVC", "Stopped")]
    samples = repository.disk_samples(first.system_id)
    assert [used for _, used in samples["D:"]] == [98, 95]
    assert [used for _, used in samples["C:"]] == [25]
    # Ältere Messpunkte fallen mit dem Verlauf weg.
    repository.store_report(parse_report(later), now=NOW + timedelta(days=40), history_days=30)
    assert len(repository.disk_samples(first.system_id)["D:"]) == 1
    assert "C:" not in repository.disk_samples(first.system_id)


def test_a_new_revision_is_an_os_change_but_the_first_one_is_not(
    repository: SystemRepository,
) -> None:
    # Eine Meldung ohne Revision (vor 1.37.0), dann dasselbe Betriebssystem mit Revision.
    without = full()
    without["os"] = {key: value for key, value in without["os"].items() if key != "revision"}
    system_id = repository.store_report(parse_report(without), now=NOW).system_id
    repository.store_report(parse_report(full()), now=NOW + timedelta(days=1))
    # Die erste Revision nach dem Update ist keine Änderung.
    assert [c for c in repository.changes(system_id) if c.kind == CHANGE_OS] == []
    before = 0
    patched = full()
    patched["os"] = {**patched["os"], "revision": "32300"}
    repository.store_report(parse_report(patched), now=NOW + timedelta(days=2))
    changes = [c for c in repository.changes(system_id) if c.kind == CHANGE_OS]
    assert len(changes) == before + 1
    assert changes[0].old_version.endswith("26100 32230")
    assert changes[0].new_version.endswith("26100 32300")


def test_migration_from_schema_21_keeps_systems(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:21]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 21")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (stamp, stamp),
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 22
    system = SystemRepository(Database(path)).get_system(4)
    assert (system.os_revision, system.reboot_pending, system.disks) == ("", None, ())
    assert system.hardware.cpu_logical is None


def test_list_detail_filter_and_api_show_the_new_fields(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=full())
    pending = full(name="db01.firma.example")
    pending["os"] = {**pending["os"], "reboot_pending": True}
    pending["disks"] = [{"name": "C:", "size": str(10 * GB), "free": str(5 * GB)}]
    client.post(REPORT, headers=AUTH, json=pending)
    login(client)
    listed = client.get("/systems/").text
    assert "Laufwerk ab 90 % (1)" in listed
    assert "Build 26100.32230 (24H2)" in listed
    assert "Neustart ausstehend" in listed
    assert "8 CPU, 16,0 GB" in listed
    assert '<span class="pill" title="D:">95 %</span>' in listed
    only = client.get("/systems/", params={"status": "disk_full"}).text
    assert FQDN in only
    assert "db01.firma.example" not in only

    detail = client.get("/systems/systems/1").text
    assert "Beispiel-CPU 3,0 GHz" in detail
    assert "4 Kerne, 8 logische Prozessoren" in detail
    assert "Datenträger" in detail
    assert "WWW-Publishingdienst" in detail
    assert "FIRMA\\svc-app" in detail
    assert "läuft" in detail
    filtered = client.get("/systems/systems/1", params={"dienst": "svc-app"}).text
    assert 'Dienste <span class="muted">(1 von 2)' in filtered

    api = client.get("/api/v1/systems", headers=READ_AUTH).json()
    entry = next(item for item in api if item["name"] == FQDN)
    assert (entry["os_revision"], entry["cpu_logical"], entry["memory_bytes"]) == (
        "32230",
        8,
        16 * GB,
    )
    assert entry["disks"][1] == {
        "name": "D:",
        "size_bytes": 100 * GB,
        "free_bytes": 5 * GB,
        "used_percent": 95,
    }

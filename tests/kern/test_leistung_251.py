"""2.5.1: Die schnelleren Wege liefern dasselbe wie die bisherigen.

Gemessen an einem erzeugten Bestand mit 1000 Servern (je 120 Anwendungen, 8 Meldungen),
500 Firewall-Servern und 300 Zertifikaten: Seite eines Servers 1392 → 134 ms, Serverliste
423 → 194 ms, Seite eines Firewall-Servers 320 → 116 ms, Patch-Stand 314 → 170 ms.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from infraportal.db import Database, from_db_timestamp, to_db_timestamp
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import RuleInput, ServerInput
from infraportal.repository import Repository
from infraportal.software.repository import SoftwareRepository
from infraportal.systems.health import HealthService, HealthSettings
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

NOW = datetime(2026, 11, 16, 6, tzinfo=UTC)


@pytest.mark.parametrize(
    "value",
    ["2026-11-16T06:00:00Z", "2000-01-01T00:00:00Z", "2026-02-28T23:59:59Z"],
)
def test_timestamp_fast_path_matches_strptime(value: str) -> None:
    parsed = from_db_timestamp(value)
    assert parsed == datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert parsed.utcoffset() == timedelta(0)
    assert to_db_timestamp(parsed) == value


@pytest.mark.parametrize("value", ["2026-11-16", "2026-11-16T06:00:00", "kein Datum", ""])
def test_other_timestamps_still_fail(value: str) -> None:
    with pytest.raises(ValueError, match="does not match format"):
        from_db_timestamp(value)


def report(name: str, revision: str, free_gb: int, software: list[str]) -> dict:
    gb = 1024**3
    return {
        "name": name,
        "fqdn": name,
        "os": {
            "family": "windows",
            "name": "Windows Server 2022 Standard",
            "build": "20348",
            "revision": revision,
            "last_update": "2026-11-12",
        },
        "disks": [
            {"name": "C:", "size": str(100 * gb), "free": str(free_gb * gb), "filesystem": "NTFS"}
        ],
        "software": [{"name": item, "version": "1.0"} for item in software],
    }


@pytest.fixture
def database(tmp_path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    systems = SystemRepository(db)
    for day in range(7, -1, -1):
        for number, revision in ((1, "2700"), (2, "2706"), (3, "2706")):
            systems.store_report(
                parse_report(
                    report(
                        f"s{number}.firma.example", revision, 60 - day * number, [f"App {number}"]
                    )
                ),
                now=NOW - timedelta(days=30 + day),
            )
    return db


def test_assess_one_equals_assess_of_all(database: Database) -> None:
    systems = SystemRepository(database)
    service = HealthService(systems, HealthSettings(forecast_window_days=60))
    everything = systems.list_systems()
    all_at_once = service.assess(everything, NOW)
    for system in everything:
        assert service.assess_one(system, NOW) == all_at_once[system.id]
    # Der Vergleich der Revisionen braucht die anderen Server: s1 fehlt der Stand von s2/s3.
    first = systems.find_by_name("s1.firma.example")
    assert service.assess_one(first, NOW).patch.title == "Patchday fehlt"


def test_installed_of_one_server_is_the_filtered_list(database: Database) -> None:
    software = SoftwareRepository(database)
    everything = software.installed()
    one = software.installed(2)
    assert one == [entry for entry in everything if entry.system_id == 2]
    assert [entry.name for entry in one] == ["App 2"]


def test_rules_referencing_keeps_only_matching_rules(tmp_path) -> None:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    admin = Repository(db).create_user("admin", "ein-langes-testpasswort", "admin")
    firewall = FirewallRepository(db)
    target = firewall.create_server(
        ServerInput(name="ziel.firma.example", ip_address="10.0.1.5").validated(), admin
    )
    other = firewall.create_server(
        ServerInput(name="quelle.firma.example", ip_address="10.0.2.5").validated(), admin
    )
    source = firewall.get_server(other)
    for peer in ("10.0.1.5", "10.0.1.0/24", "10.0.0.0/16", "10.9.0.0/16", "10.0.3.7"):
        firewall.add_rule(
            other,
            RuleInput(peer=peer, protocol="tcp", ports="443").validated(source.ip_address),
            admin,
        )
    direct, via_network = firewall.rules_referencing(firewall.get_server(target))
    assert [m.rule.peer for m in direct] == ["10.0.1.5"]
    assert sorted(m.rule.peer for m in via_network) == ["10.0.0.0/16", "10.0.1.0/24"]
    assert all(m.server.id == other for m in direct + via_network)

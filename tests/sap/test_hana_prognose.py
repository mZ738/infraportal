"""SAP seit 3.67.0: Belegung von Data und Log der HANA und „voll in X Tagen“."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.sap import disks
from infraportal.sap.config import SapSettings
from infraportal.sap.metrics import sap_families
from infraportal.sap.models import LEVEL_BAD, LEVEL_WARN
from infraportal.sap.report import parse_report
from infraportal.sap.repository import SapRepository

from .test_sap import AUTH, as_admin, client, database, report, settings  # noqa: F401

GIB = 1024**3
RULES = SapSettings()


def _rows(data_used: int, log_used: int = 10 * GIB) -> dict:
    return {
        "rows": [
            ["1", "DATA", "/hana/data/H01/", str(1000 * GIB), str(data_used)],
            ["2", "LOG", "/hana/log/H01/", str(100 * GIB), str(log_used)],
            ["3", "TRACE", "/usr/sap/H01/HDB00/", str(50 * GIB), str(GIB)],
        ]
    }


def _grow(settings: Settings, start: datetime, days: int, per_day: int) -> SapRepository:  # noqa: F811
    store = Database(settings.database_path)
    store.migrate()
    repository = SapRepository(store)
    for day in range(days):
        at = start + timedelta(days=day)
        used = 500 * GIB + day * per_day
        repository.store(parse_report(report(database(at=at, disks=_rows(used)))), at)
    return repository


def test_parse_keeps_data_and_log_only_and_drops_nonsense() -> None:
    rows = [
        *_rows(GIB)["rows"],
        ["4", "DATA", "/kaputt/", "abc", "1"],
        ["5", "LOG", "/zu-voll/", "10", "20"],
    ]
    assert [(kind, path) for kind, path, _s, _u in disks.parse(rows)] == [
        ("DATA", "/hana/data/H01/"),
        ("LOG", "/hana/log/H01/"),
    ]


def test_forecast_warns_under_30_and_fails_under_7_days(settings: Settings) -> None:  # noqa: F811
    start = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
    # 500 GiB belegt, 20 GiB mehr je Tag: nach 10 Tagen 680 GiB, frei 320 GiB, voll in ~16 Tagen.
    repository = _grow(settings, start, 10, 20 * GIB)
    now = start + timedelta(days=9, hours=1)
    (system,) = repository.systems(now=now)
    (db,) = system.databases
    data, log = db.disks
    assert (data.usage, log.usage) == ("DATA", "LOG")
    assert data.forecast.days == 16
    assert data.level == LEVEL_WARN
    assert log.forecast.reason == "flat"
    check = next(c for c in db.checks(now, RULES) if c.key == "disks")
    assert check.level == LEVEL_WARN
    assert "Data 68 % belegt, voll in etwa 16 Tagen" in check.text
    text = "".join(f.render() for f in sap_families([system], RULES, now))
    assert "portal_sap_disk_forecast_days{" in text
    assert 'path="/hana/data/H01/",sid="H01",uncertain="false",usage="DATA"} 16' in text
    assert "portal_sap_disk_used_ratio{" in text


def test_fast_growth_is_an_error(settings: Settings) -> None:  # noqa: F811
    start = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
    repository = _grow(settings, start, 10, 45 * GIB)
    now = start + timedelta(days=9, hours=1)
    (system,) = repository.systems(now=now)
    (db,) = system.databases
    assert (db.disks[0].forecast.days or 99) < 7
    check = next(c for c in db.checks(now, RULES) if c.key == "disks")
    assert check.level == LEVEL_BAD


def test_one_sample_per_hour_and_old_ones_go(settings: Settings) -> None:  # noqa: F811
    start = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
    repository = _grow(settings, start, 1, 0)
    again = start + timedelta(minutes=20)
    repository.store(parse_report(report(database(at=again, disks=_rows(501 * GIB)))), again)
    later = start + timedelta(days=disks.KEEP_DAYS + 1)
    with repository.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sap_disk_samples").fetchone()[0] == 2
    repository.store(parse_report(report(database(at=later, disks=_rows(GIB)))), later)
    with repository.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sap_disk_samples").fetchone()[0] == 2
        assert conn.execute("SELECT MIN(at) FROM sap_disk_samples").fetchone()[0] >= str(
            later.date()
        )


def test_without_the_query_nothing_changes(settings: Settings) -> None:  # noqa: F811
    store = Database(settings.database_path)
    store.migrate()
    repository = SapRepository(store)
    at = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
    repository.store(parse_report(report(database(at=at))), at)
    (system,) = repository.systems(now=at)
    assert system.databases[0].disks == ()
    assert all(c.key != "disks" for c in system.databases[0].checks(at, RULES))


def test_page_shows_data_and_log(client: TestClient) -> None:  # noqa: F811
    at = datetime.now(UTC)
    payload = report(database(at=at, disks=_rows(600 * GIB)))
    assert client.post("/api/v1/sap/report", json=payload, headers=AUTH).status_code == 200
    as_admin(client)
    page = client.get("/sap/systems/H01").text
    # Ein eigener Reiter.
    assert '<a id="tab-speicher" href="#speicher">Data und Log</a>' in page
    assert '<div class="tab-panel" id="speicher" data-tab-panel>' in page
    assert "/hana/log/H01/" in page
    assert "noch keine Prognose" in page
    assert "TRACE" not in page

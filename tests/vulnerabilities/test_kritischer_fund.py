"""Seit 3.72.0: Alarm „neuer kritischer Fund“ - was ein Abruf als neu meldet.

„Neu“ ist ein offener Fund mit Schweregrad Kritisch, den der Stand vor dem Abruf (der letzte
gelungene Abruf) nicht als kritisch führte. Der allererste Abruf ist der Ausgangsstand.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from infraportal.db import Database, to_db_timestamp
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.vulnerabilities import sync as sync_module
from infraportal.vulnerabilities.alerts import KIND, MAX_LINES, Notice, notices
from infraportal.vulnerabilities.client import SOURCE_FIXED, SOURCE_OPEN
from infraportal.vulnerabilities.repository import NewCritical
from infraportal.vulnerabilities.sync import VulnerabilitySync

from ..conftest import HeldThreads
from .test_schwachstellen_kern import NOW, SETTINGS, database, row, transport  # noqa: F401

CRITICAL = {"id": "4", "name": "Critical", "description": "Critical Severity"}
FETCHED = datetime(2026, 12, 19, 5, 0, tzinfo=UTC).astimezone(ZoneInfo("Europe/Berlin"))


def critical(plugin: int, host: str = "web01.firma.example", **changes: object) -> dict:
    return row(plugin=plugin, host=host, severity=CRITICAL, **changes)


def server(db: Database, name: str, ip: str, team: str) -> None:
    """Ein Server des Portals mit Sachgebiet, dem das Security Center Funde zuordnet."""
    report = parse_report(
        {
            "name": name,
            "fqdn": name,
            "os": {"family": "windows", "name": "Windows Server 2022"},
            "addresses": [{"ip": ip, "prefix": 24}],
            "software": [],
        }
    )
    system_id = SystemRepository(db).store_report(report, now=NOW).system_id
    stamp = to_db_timestamp(NOW)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (system_id, name, team, stamp, stamp),
        )


class Announced:
    """Attrappe der Zustellung: merkt sich die Sammelmeldungen je Abruf."""

    def __init__(self) -> None:
        self.batches: list[list[Notice]] = []

    def __call__(self, batch) -> None:  # type: ignore[no-untyped-def]
        self.batches.append(list(batch))


def fetch(db: Database, announced: Announced | None, open_rows: list[dict]) -> bool:
    pages = {SOURCE_OPEN: open_rows, SOURCE_FIXED: []}
    sync = VulnerabilitySync(db, SETTINGS, transport=transport(pages), announce=announced)
    return sync.run()[0]


@pytest.fixture
def threads(held_threads: HeldThreads) -> HeldThreads:
    held_threads.hold(sync_module)
    return held_threads


def test_the_first_fetch_is_the_baseline(
    database: Database,  # noqa: F811
    threads: HeldThreads,
) -> None:
    announced = Announced()
    assert fetch(database, announced, [critical(1), critical(2)])
    threads.run()
    assert announced.batches == []


def test_a_new_critical_finding_is_announced_once_per_team(
    database: Database,  # noqa: F811
    threads: HeldThreads,
) -> None:
    server(database, "web01.firma.example", "192.0.2.10", "Team A")
    server(database, "db01.firma.example", "192.0.2.20", "Netz")
    announced = Announced()
    assert fetch(database, announced, [critical(1)])
    rows = [
        critical(1),
        critical(2),
        critical(3, ip="192.0.2.10"),
        critical(4, host="db01.firma.example", ip="192.0.2.20"),
        # Ein Rechner, den das Portal nicht kennt: ohne Sachgebiet.
        critical(5, host="fremd.example.org", ip="198.51.100.7", netbiosName=""),
        row(plugin=6),  # neu, aber nur „Hoch“
    ]
    assert fetch(database, announced, rows)
    # Zugestellt wird in einem eigenen Thread: Der Abruf ist schon fertig.
    assert announced.batches == []
    threads.run()
    assert len(announced.batches) == 1
    by_team = {notice.team: notice for notice in announced.batches[0]}
    assert sorted(by_team) == ["", "Netz", "Team A"]
    assert by_team["Team A"].count == 2
    assert [text for text, _ in by_team["Team A"].lines] == [
        "web01.firma.example: Beispiel-Schwachstelle 2",
        "web01.firma.example: Beispiel-Schwachstelle 3",
    ]
    assert by_team["Netz"].count == 1
    assert by_team[""].lines[0][0] == "fremd.example.org: Beispiel-Schwachstelle 5"
    # Derselbe Stand noch einmal: nichts Neues, keine Meldung.
    assert fetch(database, announced, rows)
    threads.run()
    assert len(announced.batches) == 1


def test_the_first_fetch_after_the_update_compares_with_the_stored_state(
    database: Database,  # noqa: F811
    threads: HeldThreads,
) -> None:
    # Vor dem Update gab es den Alarm nicht: Abrufe ohne Zustellung haben den Stand gespeichert.
    assert fetch(database, None, [critical(1), critical(2)])
    assert fetch(database, None, [critical(1), critical(2)])
    announced = Announced()
    assert fetch(database, announced, [critical(1), critical(2)])
    threads.run()
    assert announced.batches == []
    assert fetch(database, announced, [critical(1), critical(2), critical(3)])
    threads.run()
    assert [notice.count for notice in announced.batches[0]] == [1]


def test_a_failed_fetch_announces_nothing_and_keeps_the_state_to_compare(
    database: Database,  # noqa: F811
    threads: HeldThreads,
) -> None:
    announced = Announced()
    assert fetch(database, announced, [critical(1)])
    broken = VulnerabilitySync(
        database, SETTINGS, transport=lambda *args: (500, b""), announce=announced
    )
    assert not broken.run()[0]
    threads.run()
    assert announced.batches == []
    # Verglichen wird mit dem letzten gelungenen Abruf, nicht mit dem gescheiterten.
    assert fetch(database, announced, [critical(1), critical(2)])
    threads.run()
    assert [notice.count for notice in announced.batches[0]] == [1]


def test_raised_severity_and_a_returning_finding_count_as_new(
    database: Database,  # noqa: F811
    threads: HeldThreads,
) -> None:
    announced = Announced()
    assert fetch(database, announced, [row(plugin=1), critical(2)])
    # Fund 1 war „Hoch“ und ist jetzt kritisch, Fund 2 ist weg.
    assert fetch(database, announced, [critical(1)])
    threads.run()
    assert [text for text, _ in announced.batches[0][0].lines] == [
        "web01.firma.example: Beispiel-Schwachstelle 1"
    ]
    # Fund 2 kommt wieder: Er gilt erneut als neu.
    assert fetch(database, announced, [critical(1), critical(2)])
    threads.run()
    assert [text for text, _ in announced.batches[1][0].lines] == [
        "web01.firma.example: Beispiel-Schwachstelle 2"
    ]


def test_a_failing_delivery_does_not_fail_the_fetch(
    database: Database,  # noqa: F811
    threads: HeldThreads,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(batch) -> None:  # type: ignore[no-untyped-def]
        raise RuntimeError("geheim-in-der-meldung")

    assert fetch(database, None, [critical(1)])
    pages = {SOURCE_OPEN: [critical(1), critical(2)], SOURCE_FIXED: []}
    sync = VulnerabilitySync(database, SETTINGS, transport=transport(pages), announce=broken)
    with caplog.at_level(logging.ERROR):
        assert sync.run() == (True, "2 offene, 0 behobene Funde")
        assert not sync.running
        threads.run()
    assert "RuntimeError" in caplog.text
    assert "geheim" not in caplog.text
    assert sync.repository.runs(1)[0].ok


def test_without_delivery_nothing_is_started(
    database: Database,  # noqa: F811
    threads: HeldThreads,
) -> None:
    assert fetch(database, None, [critical(1)])
    assert fetch(database, None, [critical(1), critical(2)])
    assert threads.pending == []


def _found(number: int, team: str = "Team A", **changes: object) -> NewCritical:
    values: dict = {
        "host_id": 7,
        "host": "web01.firma.example",
        "plugin_id": number,
        "plugin_name": f"Schwachstelle {number:02d}",
        "port": 0,
        "protocol": "TCP",
        "automatic": False,
        "team": team,
    }
    values.update(changes)
    return NewCritical(**values)


def test_the_notice_names_count_servers_and_the_filtered_list() -> None:
    found = [_found(2), _found(1, port=8443), _found(3, team="", automatic=True, host="x")]
    own_team, none = sorted(notices(found, fetched=FETCHED), key=lambda n: n.team, reverse=True)
    assert own_team.kind == KIND == "portal.vulnerabilities.critical"
    assert own_team.key == "2026-12-19"
    assert own_team.title == "Schwachstellen: 2 neue kritische Funde (Sachgebiet Team A)"
    assert own_team.intro == (
        "Der Abruf aus dem Security Center vom 19.12.2026 06:00 brachte 2 kritische Funde auf"
        " 1 Server, die der vorige Abruf nicht als kritisch führte."
    )
    assert own_team.lines == (
        ("web01.firma.example: Schwachstelle 01 (Port 8443/TCP)", "/vulnerabilities/hosts/7"),
        ("web01.firma.example: Schwachstelle 02", "/vulnerabilities/hosts/7"),
    )
    assert own_team.more == 0
    assert own_team.links == (
        (
            "Kritische Funde, manuelle Behebung",
            "/vulnerabilities/findings?tab=manual&severity=4",
        ),
    )
    assert none.title == "Schwachstellen: 1 neuer kritischer Fund (ohne Sachgebiet)"
    assert none.intro == (
        "Der Abruf aus dem Security Center vom 19.12.2026 06:00 brachte 1 kritischen Fund auf"
        " 1 Server, den der vorige Abruf nicht als kritisch führte."
    )
    assert none.links == (
        (
            "Kritische Funde, automatische Behebung",
            "/vulnerabilities/findings?tab=auto&severity=4",
        ),
    )


def test_a_long_notice_is_cut_and_says_how_many_are_left() -> None:
    found = [
        _found(number, host=f"srv{number % 4}.firma.example", host_id=number % 4)
        for number in range(1, 26)
    ]
    (notice,) = notices(found, fetched=FETCHED)
    assert notice.count == 25
    assert len(notice.lines) == MAX_LINES == 10
    assert notice.more == 15
    assert "25 kritische Funde auf 4 Servern" in notice.intro

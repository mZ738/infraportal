"""Im Security Center akzeptierte Funde fehlen in jeder Liste und Zählung."""

from __future__ import annotations

from datetime import timedelta

from infraportal.db import Database
from infraportal.vulnerabilities.client import RawFinding, parse_row
from infraportal.vulnerabilities.repository import (
    STATE_FIXED,
    STATE_OPEN,
    Stored,
    VulnerabilityRepository,
)

from .test_schwachstellen_kern import NOW, SETTINGS, database, row  # noqa: F401 - Fixture

CRITICAL = {"id": "4", "name": "Critical", "description": "Critical Severity"}


def raw(plugin: int, *, accepted: bool = False) -> RawFinding:
    return parse_row(row(plugin, severity=CRITICAL, acceptRisk="1" if accepted else "0"))


def test_accepted_findings_are_left_out(database: Database) -> None:  # noqa: F811
    repository = VulnerabilityRepository(database)
    repository.store([raw(1), raw(2, accepted=True)], [], SETTINGS, now=NOW)
    assert [f.plugin_id for f in repository.findings(SETTINGS, state=STATE_OPEN)] == [1]
    assert [f.plugin_id for f in repository.findings(SETTINGS)] == [1]
    assert repository.count() == 1
    assert repository.accepted_count() == 1
    assert repository.count(STATE_FIXED) == 0
    assert repository.hosts()[0].counts == {4: 1}
    assert {p.plugin_id: p.hosts for p in repository.plugins()} == {1: 1, 2: 0}


def test_accepting_is_neither_new_nor_closed(database: Database) -> None:  # noqa: F811
    repository = VulnerabilityRepository(database)
    repository.store([raw(1), raw(2)], [], SETTINGS, now=NOW)
    stored: Stored = repository.store(
        [raw(1), raw(2, accepted=True), raw(3, accepted=True)],
        [],
        SETTINGS,
        now=NOW + timedelta(days=1),
    )
    assert stored.new_critical == ()
    day = (NOW + timedelta(days=1)).date().isoformat()
    with database.connect() as conn:
        changed = conn.execute(
            "SELECT new_count, closed_count FROM vuln_changes WHERE day = ? AND severity = 4",
            (day,),
        ).fetchone()
        total = conn.execute("SELECT SUM(open_count) FROM vuln_daily WHERE day = ?", (day,))
        assert tuple(changed) == (0, 0)
        assert total.fetchone()[0] == 1


def test_a_new_critical_finding_still_alerts(database: Database) -> None:  # noqa: F811
    repository = VulnerabilityRepository(database)
    repository.store([raw(1)], [], SETTINGS, now=NOW)
    stored = repository.store([raw(1), raw(2)], [], SETTINGS, now=NOW + timedelta(days=1))
    assert [item.plugin_id for item in stored.new_critical] == [2]

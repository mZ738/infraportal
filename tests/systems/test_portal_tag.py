"""„Heute“ ist der Tag in der Zeitzone des Portals, nicht der in UTC.

Bis 4.11.0 rechneten Patchday, Support-Ende und der Filter der Laufzeiten mit dem Tag in UTC.
Sichtbar war das nur kurz nach Mitternacht: Um 0:30 Uhr in Europe/Berlin ist es in UTC noch der
Vortag. Jeder Test hier nimmt genau diese halbe Stunde.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.systems.checks import (
    SUPPORT_ENDED,
    SUPPORT_ENDING,
    CheckService,
    CheckSettings,
)
from infraportal.systems.health import HealthService, HealthSettings
from infraportal.systems.patchstate import STATE_CURRENT, STATE_MISSING
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.web import runtimes

from .conftest import report, repository, settings  # noqa: F401
from .test_laufzeiten import client, fleet, listed  # noqa: F401
from .test_patch_karenz import PATCHDAY, windows

BERLIN = ZoneInfo("Europe/Berlin")


def test_patchday_grace_ends_at_midnight_of_the_portal(
    repository: SystemRepository,  # noqa: F811
) -> None:
    """Patchday 10.11., Karenz 14 Tage: fällig ab dem 24.11., und zwar ab 0 Uhr im Portal."""
    data = windows("datum.firma.example", "32230", last_update="2026-11-01")
    repository.store_report(parse_report(data), now=PATCHDAY)
    just_after_midnight = datetime(2026, 11, 23, 23, 30, tzinfo=UTC)
    assert just_after_midnight.astimezone(BERLIN).date().isoformat() == "2026-11-24"

    def state(**zone: ZoneInfo) -> str:
        systems = repository.list_systems()
        service = HealthService(repository, HealthSettings(patch_grace_days=14), **zone)
        return service.assess(systems, just_after_midnight)[systems[0].id].patch.state

    assert state(zone=BERLIN) == STATE_MISSING
    assert state() == STATE_CURRENT  # ohne Angabe wie bisher: UTC


def test_os_support_ends_at_midnight_of_the_portal(
    repository: SystemRepository,  # noqa: F811
) -> None:
    """Windows Server 2016 endet am 12.01.2027: am 13.01. um 0:30 Uhr im Portal ist es vorbei."""
    os_data = {
        "family": "windows",
        "name": "Microsoft Windows Server 2016 Standard",
        "version": "10.0.14393",
        "build": "14393",
    }
    name = "alt.firma.example"
    stored = repository.store_report(parse_report(report(name=name, fqdn=name, os=os_data)))
    system = repository.get_system(stored.system_id)
    just_after_midnight = datetime(2027, 1, 12, 23, 30, tzinfo=UTC)

    def state(**zone: ZoneInfo) -> str:
        service = CheckService(repository, CheckSettings(support_warn_days=0), **zone)
        return service.assess_one(system, just_after_midnight).support_state

    assert state(zone=BERLIN) == SUPPORT_ENDED
    assert state() == SUPPORT_ENDING


def test_runtime_filter_uses_the_day_of_the_portal(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PHP 8.4 endet am 31.12.2028: am 01.01.2029 um 0:30 Uhr im Portal zählt es als beendet."""
    fleet(client)
    monkeypatch.setattr(runtimes, "utc_now", lambda: datetime(2028, 12, 31, 22, 30, tzinfo=UTC))
    assert "PHP 8.4" not in [row[1] for row in listed(client, "?support=ended")]
    monkeypatch.setattr(runtimes, "utc_now", lambda: datetime(2028, 12, 31, 23, 30, tzinfo=UTC))
    assert "PHP 8.4" in [row[1] for row in listed(client, "?support=ended")]

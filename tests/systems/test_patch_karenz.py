"""Karenz nach dem Patchday und Schwelle der Laufzeit sind einstellbar.

Die Einstellungen ``SYSTEMS_PATCH_GRACE_DAYS`` und ``SYSTEMS_UPTIME_WARN_DAYS`` gibt es seit
2.1.0. Hier steht, was gilt: Die Vorgabe bleibt 14 und 45 Tage, ein
geänderter Wert verschiebt die Bewertung genau am Grenztag, die Karenz muss kleiner sein als die
Schwelle der Laufzeit (seit 3.72.0), und die Oberfläche nennt den eingestellten Wert.
"""

from __future__ import annotations

import html
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.runtime_settings import DEFINITIONS, SettingsStore, resolve_settings
from infraportal.systems.health import HealthService, HealthSettings
from infraportal.systems.patchstate import STATE_CURRENT, STATE_MISSING
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login
from .conftest import READ_TOKEN, TOKEN, report

PATCHDAY = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
"""Zweiter Dienstag im November 2026."""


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


def state_of(
    repository: SystemRepository, name: str, now: datetime, **thresholds: int
) -> tuple[str, bool]:
    """Stand und „lange Laufzeit“ eines Servers mit den genannten Schwellen."""
    systems = repository.list_systems()
    health = HealthService(repository, HealthSettings(**thresholds)).assess(systems, now)
    patch = health[next(s.id for s in systems if s.name == name)].patch
    return patch.state, patch.long_uptime


# --- Vorgabe -------------------------------------------------------------------------------


def test_defaults_stay_14_and_45_days(tmp_path: Path) -> None:
    settings = load_settings_api(base_env(tmp_path))
    assert (settings.systems_patch_grace_days, settings.systems_uptime_warn_days) == (14, 45)
    assert (HealthSettings().patch_grace_days, HealthSettings().uptime_warn_days) == (14, 45)
    defaults = {d.key: d.default for d in DEFINITIONS}
    assert defaults["SYSTEMS_PATCH_GRACE_DAYS"] == "14"
    assert defaults["SYSTEMS_UPTIME_WARN_DAYS"] == "45"


# --- Grenztage -----------------------------------------------------------------------------


@pytest.mark.parametrize("grace", [5, 14, 21])
def test_update_date_counts_from_the_day_the_grace_ends(
    repository: SystemRepository, grace: int
) -> None:
    """Letztes Update vor dem Patchday: am Tag ``grace - 1`` noch aktuell, am Tag ``grace``
    fehlt der Patchday."""
    data = windows("datum.firma.example", "32230", last_update="2026-11-01")
    repository.store_report(parse_report(data), now=PATCHDAY)
    before = PATCHDAY + timedelta(days=grace - 1)
    on = PATCHDAY + timedelta(days=grace)
    assert state_of(repository, "datum.firma.example", before, patch_grace_days=grace) == (
        STATE_CURRENT,
        False,
    )
    assert state_of(repository, "datum.firma.example", on, patch_grace_days=grace)[0] == (
        STATE_MISSING
    )


def test_changed_grace_moves_the_day_of_the_fleet_comparison(
    repository: SystemRepository,
) -> None:
    """Die höhere Revision ist seit sieben Tagen bekannt: mit der Vorgabe noch Karenz, mit
    sieben Tagen fehlt der Patchday, mit acht noch nicht."""
    seen = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    repository.store_report(parse_report(windows("vorn.firma.example", "32230")), now=seen)
    repository.store_report(parse_report(windows("hinten.firma.example", "30218")), now=seen)
    now = seen + timedelta(days=7)
    assert state_of(repository, "hinten.firma.example", now)[0] == STATE_CURRENT
    assert state_of(repository, "hinten.firma.example", now, patch_grace_days=8)[0] == (
        STATE_CURRENT
    )
    assert state_of(repository, "hinten.firma.example", now, patch_grace_days=7)[0] == (
        STATE_MISSING
    )


@pytest.mark.parametrize("warn", [10, 45, 60])
def test_uptime_is_highlighted_from_the_configured_day(
    repository: SystemRepository, warn: int
) -> None:
    """Laufzeit ``warn - 1`` Tage: unauffällig; ``warn`` Tage: hervorgehoben."""
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    for name, days in (("kurz.firma.example", warn - 1), ("lang.firma.example", warn)):
        data = windows(name, "32230", last_boot=(now - timedelta(days=days)).isoformat())
        repository.store_report(parse_report(data), now=now)
    assert not state_of(repository, "kurz.firma.example", now, uptime_warn_days=warn)[1]
    assert state_of(repository, "lang.firma.example", now, uptime_warn_days=warn)[1]


# --- Prüfung der Grenzen -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "text"),
    [
        ({"SYSTEMS_PATCH_GRACE_DAYS": "-1"}, "SYSTEMS_PATCH_GRACE_DAYS muss zwischen 0 und 90"),
        ({"SYSTEMS_PATCH_GRACE_DAYS": "91"}, "SYSTEMS_PATCH_GRACE_DAYS muss zwischen 0 und 90"),
        ({"SYSTEMS_PATCH_GRACE_DAYS": "1.5"}, "SYSTEMS_PATCH_GRACE_DAYS muss eine ganze Zahl"),
        ({"SYSTEMS_UPTIME_WARN_DAYS": "0"}, "SYSTEMS_UPTIME_WARN_DAYS muss zwischen 1 und 3650"),
        (
            {"SYSTEMS_UPTIME_WARN_DAYS": "3651"},
            "SYSTEMS_UPTIME_WARN_DAYS muss zwischen 1 und 3650",
        ),
        # Seit 3.72.0: Die Karenz muss kleiner sein als die Schwelle der Laufzeit.
        (
            {"SYSTEMS_PATCH_GRACE_DAYS": "45"},
            "SYSTEMS_PATCH_GRACE_DAYS muss kleiner sein als SYSTEMS_UPTIME_WARN_DAYS",
        ),
        (
            {"SYSTEMS_UPTIME_WARN_DAYS": "14"},
            "SYSTEMS_PATCH_GRACE_DAYS muss kleiner sein als SYSTEMS_UPTIME_WARN_DAYS",
        ),
        (
            {"SYSTEMS_PATCH_GRACE_DAYS": "60", "SYSTEMS_UPTIME_WARN_DAYS": "30"},
            "SYSTEMS_PATCH_GRACE_DAYS muss kleiner sein als SYSTEMS_UPTIME_WARN_DAYS",
        ),
    ],
)
def test_values_outside_the_limits_are_refused(
    tmp_path: Path, values: dict[str, str], text: str
) -> None:
    with pytest.raises(ConfigError, match=text):
        load_settings_api({**base_env(tmp_path), **values})


@pytest.mark.parametrize(("grace", "warn"), [(0, 1), (44, 45), (14, 15), (90, 91), (90, 3650)])
def test_values_at_the_limits_are_accepted(tmp_path: Path, grace: int, warn: int) -> None:
    settings = load_settings_api(
        {
            **base_env(tmp_path),
            "SYSTEMS_PATCH_GRACE_DAYS": str(grace),
            "SYSTEMS_UPTIME_WARN_DAYS": str(warn),
        }
    )
    assert (settings.systems_patch_grace_days, settings.systems_uptime_warn_days) == (grace, warn)


# --- Verwaltung ----------------------------------------------------------------------------


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    values = base_env(tmp_path)
    del values["NOTIFY_ENABLED"]  # sonst übernimmt der Start den Wert in die Datenbank
    return values


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        yield client


def save(client: TestClient, **fields: str):
    page = client.get("/admin/settings", params={"app": "systems"})
    return client.post(
        "/admin/settings",
        data={"csrf_token": csrf_from(page.text), "app": "systems", **fields},
        follow_redirects=False,
    )


def stored(env: dict[str, str]) -> dict[str, str]:
    return SettingsStore(Database(Path(env["DATABASE_PATH"]))).values()


def test_both_settings_stand_on_the_page_of_the_application(admin: TestClient) -> None:
    page = admin.get("/admin/settings", params={"app": "systems"}).text
    assert "Karenz nach dem Patchday (Tage)" in page
    assert "Laufzeit ohne Neustart hervorheben ab (Tage)" in page
    assert 'id="SYSTEMS_PATCH_GRACE_DAYS"' in page
    assert 'id="SYSTEMS_UPTIME_WARN_DAYS"' in page
    assert "kleiner als „Laufzeit ohne Neustart hervorheben ab“" in page
    assert "größer als „Karenz nach dem Patchday“" in page


def test_changed_values_are_saved_and_apply(env: dict[str, str], admin: TestClient) -> None:
    response = save(admin, SYSTEMS_PATCH_GRACE_DAYS="7", SYSTEMS_UPTIME_WARN_DAYS="30")
    assert response.status_code == 303
    assert stored(env) == {"SYSTEMS_PATCH_GRACE_DAYS": "7", "SYSTEMS_UPTIME_WARN_DAYS": "30"}
    settings, problem = resolve_settings(env)
    assert problem is None
    assert (settings.systems_patch_grace_days, settings.systems_uptime_warn_days) == (7, 30)
    assert "jeweils nach 7 Tagen Karenz" in admin.get("/systems/patches").text


@pytest.mark.parametrize(
    "fields",
    [
        {"SYSTEMS_PATCH_GRACE_DAYS": "45", "SYSTEMS_UPTIME_WARN_DAYS": "45"},
        {"SYSTEMS_PATCH_GRACE_DAYS": "14", "SYSTEMS_UPTIME_WARN_DAYS": "10"},
    ],
)
def test_grace_not_below_the_uptime_is_an_error_at_the_field(
    env: dict[str, str], admin: TestClient, fields: dict[str, str]
) -> None:
    response = save(admin, **fields)
    assert response.status_code == 400
    # Seit 3.72.0 nennt die Seite die Titel der Felder, nicht die Schlüssel aus portal.env.
    assert (
        "„Karenz nach dem Patchday (Tage)“ muss kleiner sein als"
        " „Laufzeit ohne Neustart hervorheben ab (Tage)“" in html.unescape(response.text)
    )
    assert "SYSTEMS_PATCH_GRACE_DAYS muss" not in response.text
    assert '<a href="#SYSTEMS_PATCH_GRACE_DAYS">' in response.text
    assert 'id="SYSTEMS_PATCH_GRACE_DAYS"' in response.text
    assert 'aria-invalid="true"' in response.text
    # Die Eingabe bleibt stehen, gespeichert ist nichts.
    assert f'value="{fields["SYSTEMS_UPTIME_WARN_DAYS"]}"' in response.text
    assert stored(env) == {}


def test_stored_pair_that_no_longer_holds_does_not_stop_the_start(env: dict[str, str]) -> None:
    """Ein Bestand von vor 3.72.0 mit Karenz über der Laufzeit: Das Portal startet, übergeht
    einen der beiden Werte und nennt den Grund."""
    database = Database(Path(env["DATABASE_PATH"]))
    database.migrate()
    SettingsStore(database).replace(
        {"SYSTEMS_PATCH_GRACE_DAYS": "30", "SYSTEMS_UPTIME_WARN_DAYS": "20"}, "test"
    )
    settings, problem = resolve_settings(env)
    assert problem is not None
    assert "SYSTEMS_PATCH_GRACE_DAYS muss kleiner sein als SYSTEMS_UPTIME_WARN_DAYS" in problem
    assert settings.systems_patch_grace_days < settings.systems_uptime_warn_days


# --- Anzeige -------------------------------------------------------------------------------


def systems_client(tmp_path: Path, **values: str) -> Iterator[TestClient]:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ_TOKEN, **values}
    settings: Settings = load_settings_api(env)
    database = Database(settings.database_path)
    database.migrate()
    repository = SystemRepository(database)
    today = utc_now()
    seen = today - timedelta(days=7)
    # Die höhere Revision ist seit sieben Tagen bekannt, ein Server läuft seit 20 Tagen.
    repository.store_report(parse_report(windows("vorn.firma.example", "32230")), now=seen)
    repository.store_report(parse_report(windows("hinten.firma.example", "30218")), now=seen)
    long_running = windows(
        "dauer.firma.example", "32230", last_boot=(today - timedelta(days=20)).isoformat()
    )
    repository.store_report(parse_report(long_running), now=seen)
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        yield client


@pytest.fixture
def default_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    yield from systems_client(tmp_path_factory.mktemp("vorgabe"))


@pytest.fixture
def changed_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    yield from systems_client(
        tmp_path_factory.mktemp("geaendert"),
        SYSTEMS_PATCH_GRACE_DAYS="7",
        SYSTEMS_UPTIME_WARN_DAYS="20",
    )


@pytest.fixture
def one_day_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    yield from systems_client(
        tmp_path_factory.mktemp("ein-tag"),
        SYSTEMS_PATCH_GRACE_DAYS="1",
        SYSTEMS_UPTIME_WARN_DAYS="2",
    )


def test_overview_with_the_defaults_reads_as_before(default_client: TestClient) -> None:
    page = default_client.get("/systems/patches").text
    assert "(zweiter Dienstag des Monats), jeweils nach 14 Tagen Karenz. Diese Seite" in page
    assert "Patchday fehlt (" not in page
    assert "Tagen ohne Neustart" not in page
    assert ">20 Tage</td>" in page


def test_overview_names_the_configured_values(changed_client: TestClient) -> None:
    page = changed_client.get("/systems/patches").text
    assert "(zweiter Dienstag des Monats), jeweils nach 7 Tagen Karenz. Diese Seite" in page
    assert "14 Tagen" not in page
    assert "Patchday fehlt (1)" in page
    assert "Revision 30218, andere Server mit Build 26100 haben 32230 seit 7 Tagen." in page
    assert '<span class="pill" title="Seit mehr als 20 Tagen ohne Neustart">20 Tage</span>' in page
    assert "45 Tagen" not in page


def test_overview_speaks_of_one_day_in_the_singular(one_day_client: TestClient) -> None:
    page = one_day_client.get("/systems/patches").text
    assert "jeweils nach 1 Tag Karenz." in page
    assert 'title="Seit mehr als 2 Tagen ohne Neustart"' in page
    assert "1 Tagen" not in page
    assert '<span class="pill" title="Seit mehr als 2 Tagen ohne Neustart">20 Tage</span>' in page


def test_one_day_of_uptime_is_singular_in_overview_and_detail(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Karenz 0 und Schwelle 1: Schon ein Tag Laufzeit ist hervorgehoben."""
    clients = systems_client(
        tmp_path_factory.mktemp("null"),
        SYSTEMS_PATCH_GRACE_DAYS="0",
        SYSTEMS_UPTIME_WARN_DAYS="1",
    )
    client = next(clients)
    try:
        repository = client.app.state.systems.state.repository
        boot = (utc_now() - timedelta(days=1, hours=1)).isoformat()
        data = windows("frisch.firma.example", "32230", last_boot=boot)
        repository.store_report(parse_report(data), now=utc_now())
        page = client.get("/systems/patches").text
        assert "jeweils nach 0 Tagen Karenz." in page
        assert '<span class="pill" title="Seit mehr als 1 Tag ohne Neustart">1 Tag</span>' in page
        systems = {s.name: s.id for s in repository.list_systems()}
        detail = client.get(f"/systems/systems/{systems['frisch.firma.example']}").text
        assert '<span class="pill">läuft seit 1 Tag</span>' in detail
    finally:
        clients.close()


def test_detail_marks_the_long_uptime_from_the_configured_day(
    default_client: TestClient, changed_client: TestClient
) -> None:
    def detail(client: TestClient) -> str:
        repository = client.app.state.systems.state.repository
        systems = {s.name: s.id for s in repository.list_systems()}
        return client.get(f"/systems/systems/{systems['dauer.firma.example']}").text

    assert "läuft seit 20 Tagen" not in detail(default_client)
    assert '<span class="pill">läuft seit 20 Tagen</span>' in detail(changed_client)

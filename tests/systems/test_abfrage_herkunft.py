"""Abfrage nach Herkunft (seit 2.13.0).

Von Hand angelegt (Firewall-Management, Zertifikat, Vorschlagsliste im Portal) heißt „keine“;
nur was über die API in die Vorschlagsliste kommt, wird automatisch abgefragt.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.systems.models import (
    INVENTORY_AUTO,
    INVENTORY_EXTERN,
    INVENTORY_NONE,
    ORIGIN_CERTIFICATE,
    ORIGIN_FIREWALL,
    ORIGIN_REPORT,
    ORIGIN_SUGGESTION,
    ORIGIN_SUGGESTION_API,
    ORIGIN_TITLES,
)
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.repositories.systems import ensure_system
from infraportal.web import create_app

from ..conftest import base_env, load_settings_api, system_suggestion_store
from .conftest import report

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
IMPORT = "/api/v1/suggestions/system"
STAMP = "2026-11-17T08:00:00Z"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN})


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def _state(settings: Settings, name: str) -> tuple[str, str]:
    system = SystemRepository(Database(settings.database_path)).find_by_name(name)
    assert system is not None, name
    return system.inventory, system.origin


@pytest.mark.parametrize(
    ("origin", "inventory"),
    [
        (ORIGIN_FIREWALL, INVENTORY_NONE),
        (ORIGIN_CERTIFICATE, INVENTORY_NONE),
        (ORIGIN_SUGGESTION, INVENTORY_NONE),
        (ORIGIN_SUGGESTION_API, INVENTORY_AUTO),
    ],
)
def test_only_the_api_list_creates_systems_that_are_queried(
    client: TestClient, settings: Settings, origin: str, inventory: str
) -> None:
    database = Database(settings.database_path)
    with database.transaction() as conn:
        ensure_system(conn, "web01.example.org", origin, STAMP)
    assert _state(settings, "web01.example.org") == (inventory, origin)
    assert origin in ORIGIN_TITLES


def test_the_list_in_the_portal_is_manual_and_the_api_import_is_automatic(
    client: TestClient, settings: Settings
) -> None:
    store = system_suggestion_store(Database(settings.database_path), settings.enabled_apps)
    assert store.add("system", ["hand01.example.org"]) == 1
    answer = client.post(IMPORT, headers=AUTH, content=b"api01.example.org\n")
    assert answer.json() == {"received": 1, "added": 1, "already_present": 0}
    assert _state(settings, "hand01.example.org") == (INVENTORY_NONE, ORIGIN_SUGGESTION)
    assert _state(settings, "api01.example.org") == (INVENTORY_AUTO, ORIGIN_SUGGESTION_API)


@pytest.mark.parametrize("origin", [ORIGIN_FIREWALL, ORIGIN_CERTIFICATE, ORIGIN_SUGGESTION])
def test_the_api_switches_a_manual_system_on_once_and_respects_a_later_no(
    client: TestClient, settings: Settings, origin: str
) -> None:
    database = Database(settings.database_path)
    systems = SystemRepository(database)
    with database.transaction() as conn:
        system_id = ensure_system(conn, "web01.example.org", origin, STAMP)
    first = client.post(IMPORT, headers=AUTH, content=b"WEB01.Example.Org\n")
    # Das System gab es schon: kein neuer Eintrag, aber ab jetzt automatisch.
    assert first.json() == {"received": 1, "added": 0, "already_present": 1}
    assert _state(settings, "web01.example.org") == (INVENTORY_AUTO, ORIGIN_SUGGESTION_API)
    # Ein Admin stellt danach auf „keine“: Der nächste Import lässt das stehen.
    assert systems.set_inventory(system_id, INVENTORY_NONE)
    client.post(IMPORT, headers=AUTH, content=b"web01.example.org\n")
    assert _state(settings, "web01.example.org") == (INVENTORY_NONE, ORIGIN_SUGGESTION_API)


def test_the_api_list_leaves_reporting_systems_alone(
    client: TestClient, settings: Settings
) -> None:
    systems = SystemRepository(Database(settings.database_path))
    extern = systems.store_report(parse_report(report(name="db01.firma.example"))).system_id
    silent = systems.store_report(parse_report(report(name="db02.firma.example"))).system_id
    assert systems.set_inventory(silent, INVENTORY_NONE)
    answer = client.post(IMPORT, headers=AUTH, content=b"db01.firma.example\ndb02.firma.example\n")
    assert answer.json() == {"received": 2, "added": 0, "already_present": 2}
    assert systems.get_system(extern).inventory == INVENTORY_EXTERN
    assert _state(settings, "db02.firma.example") == (INVENTORY_NONE, ORIGIN_REPORT)

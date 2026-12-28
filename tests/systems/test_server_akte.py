"""Seit 3.67.0: Server-Akte mit Reitern; nur Bereiche der Anwendungen, die man sehen darf."""

from __future__ import annotations

import re
from collections import Counter

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository

from ..conftest import login
from .conftest import AUTH, REPORT, report

OTHER = "Anderes-Passwort-123!"


def _tabs(page: str) -> list[str]:
    return re.findall(r'<a id="tab-([a-z]+)"', page)


def _system_id(client: TestClient) -> int:
    disks = [{"name": "C:", "size": 100 * 1024**3, "free": 40 * 1024**3}]
    assert client.post(REPORT, json=report(disks=disks), headers=AUTH).status_code == 200
    return client.app.state.systems.state.repository.list_systems()[0].id  # type: ignore[attr-defined]


def test_admin_sees_all_filled_areas_as_tabs(client: TestClient) -> None:
    system = _system_id(client)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    tabs = _tabs(page)
    assert tabs[0] == "uebersicht"
    assert {"uebersicht", "betrieb", "anwendungen", "ueberwachung", "verlauf"} <= set(tabs)
    for key in tabs:
        assert f'id="{key}" data-tab-panel' in page
    assert "data-tab-selected" in page
    assert "/-/static/tabs.js" in page
    # Seit 3.67.0 keine doppelte ID mehr (zweimal „updates“ bis 3.66).
    ids = Counter(re.findall(r'\bid="([^"]+)"', page))
    assert [key for key, count in ids.items() if count > 1] == []


def test_tabs_follow_the_apps_a_user_may_see(client: TestClient, settings: Settings) -> None:
    system = _system_id(client)
    Repository(Database(settings.database_path)).create_user(
        "nur-systeme", OTHER, ROLE_USER, apps=["systems"]
    )
    assert login(client, "nur-systeme", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{system}").text
    tabs = _tabs(page)
    assert "ueberwachung" not in tabs
    assert "uebersicht" in tabs
    assert "Erreichbarkeit" not in page


def test_old_anchors_still_live_inside_a_tab(client: TestClient) -> None:
    system = _system_id(client)
    login(client)
    page = client.get(f"/systems/systems/{system}").text
    betrieb = page[page.index('id="betrieb" data-tab-panel') :]
    betrieb = (
        betrieb[: betrieb.index("data-tab-panel", 30)]
        if "data-tab-panel" in betrieb[30:]
        else betrieb
    )
    assert 'id="disks"' in betrieb
    assert 'id="software"' in page[page.index('id="anwendungen" data-tab-panel') :]


def test_tabs_script_is_served(client: TestClient) -> None:
    script = client.get("/-/static/tabs.js")
    assert script.status_code == 200
    assert "ArrowRight" in script.text

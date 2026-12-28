"""Seit 4.4.0: Epics einem Sachgebiet zuordnen; beim Anlegen stehen die eigenen zuerst."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository
from infraportal.suggestions import SuggestionStore
from infraportal.tickets.epics import EpicRepository, choose
from infraportal.tickets.tree import Node, Tree

from ..conftest import csrf_from, hold_pat, login
from .test_tickets import (  # noqa: F401 - Fixtures
    OTHER,
    FakeAzure,
    as_admin,
    azure,
    client,
    settings,
    task,
)

BETA = {"l0": "200", "l1": "210", "l2": "211"}


@pytest.fixture
def epics(client: TestClient, settings: Settings) -> EpicRepository:  # noqa: F811
    """Epic 100 gehört Team A, Epic 200 Netz; 300 gibt es in Azure DevOps nicht."""
    database = Database(settings.database_path)
    SuggestionStore(database, settings.enabled_apps).add("team", ["Team A", "Netz"])
    repository = EpicRepository(database)
    repository.assign({100: "Team A", 200: "Netz"})
    return repository


def member(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    *teams: str,
    restricted: bool = False,
) -> str:
    repository = Repository(Database(settings.database_path))
    repository.create_user("person", OTHER, ROLE_USER, apps=["tickets"])
    repository.set_teams("person", teams, restricted=restricted)
    assert login(client, "person", OTHER).status_code == 303
    hold_pat(client)
    return csrf_from(client.get("/account").text)


def offered(page: str) -> list[str]:
    first = re.search(r'<select id="field-l0".*?</select>', page, re.DOTALL)
    return re.findall(r'<option value="(\d+)"', first.group(0)) if first else []


def test_own_first_and_the_switch(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    epics: EpicRepository,
) -> None:
    member(client, settings, "Netz")
    page = client.get("/tickets/").text
    assert offered(page) == ["200"]
    assert "#200 Projekt Beta · Netz" in page
    assert '<a href="/tickets/?all=1">Alle Epics zeigen (1 weiteres)</a>' in page
    everything = client.get("/tickets/?all=1").text
    assert offered(everything) == ["200", "100"]
    assert '<input type="hidden" name="all" value="1">' in everything
    assert '<a href="/tickets/">Nur eigene Sachgebiete</a>' in everything
    # Der Link eines Kollegen auf ein fremdes Epic geht auch ohne den Schalter.
    assert offered(client.get("/tickets/?l0=100").text) == ["200", "100"]
    epics.assign({100: ""})
    page = client.get("/tickets/").text
    assert offered(page) == ["200", "100"]
    assert "Alle Epics zeigen" not in page


def test_a_restricted_user_never_gets_the_others(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: FakeAzure,  # noqa: F811
    epics: EpicRepository,
) -> None:
    token = member(client, settings, "Team A", restricted=True)
    for query in ("", "?all=1", "?l0=200"):
        page = client.get(f"/tickets/{query}").text
        assert offered(page) == ["100"]
        assert "Alle Epics" not in page
        assert "Projekt Beta" not in page
    assert client.post("/tickets/create", data=task(token, **BETA)).status_code == 400
    assert azure.drafts == []
    assert client.post("/tickets/create", data=task(token)).status_code == 200
    assert len(azure.drafts) == 1
    epics.assign({100: "Netz"})
    assert "Für deine Sachgebiete ist kein Epic eingetragen." in client.get("/tickets/").text


def test_an_unrestricted_user_may_create_below_another_team(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    azure: FakeAzure,  # noqa: F811
    epics: EpicRepository,
) -> None:
    token = member(client, settings, "Team A")
    assert client.post("/tickets/create", data=task(token, **BETA)).status_code == 200
    assert azure.drafts[0].parent_id == 211


def test_without_a_team_everything_is_offered(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    epics: EpicRepository,
) -> None:
    member(client, settings)
    page = client.get("/tickets/").text
    assert offered(page) == ["100", "200"]
    assert "Alle Epics zeigen" not in page


def test_admins_assign_on_the_check_page(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    epics: EpicRepository,
) -> None:
    token = as_admin(client)
    page = client.get("/tickets/check").text
    assert '<select id="team-100" name="team-100">' in page
    assert page.count('<option value="Netz" selected>') == 1
    data = {"csrf_token": token, "team-100": "", "team-200": "Team A", "team-300": "Netz"}
    done = client.post("/tickets/check/epics", data=data, follow_redirects=False)
    assert done.headers["location"] == "/tickets/check?msg=epics_saved"
    assert epics.teams() == {200: "Team A", 300: "Netz"}
    assert "#100: ohne, #200: Team A, #300: Netz" in client.get("/admin/audit").text
    wrong = client.post("/tickets/check/epics", data={**data, "team-100": "Erfunden"})
    assert wrong.status_code == 400
    # Umbenennen in der Vorschlagsliste nimmt die Epics mit.
    lists = SuggestionStore(Database(settings.database_path), settings.enabled_apps)
    lists.rename("team", "Team A", "Betrieb", apply_to_records=True)
    assert epics.teams()[200] == "Betrieb"
    client.post("/logout", data={"csrf_token": token})
    other = member(client, settings, "Netz")
    answer = client.post("/tickets/check/epics", data={**data, "csrf_token": other})
    assert answer.status_code == 403


def test_order_own_then_free_then_others() -> None:
    nodes = {n: Node(n, "Epic", "x", "", "P", "", "", (), "", ()) for n in (1, 2, 3, 4)}
    tree = Tree(nodes, (1, 2, 3, 4))
    teams = {1: "Netz", 3: "team a", 4: "Team A"}
    found = choose(tree, teams, ("Team A",), restricted=False, want_all=True)
    assert (found.tree.roots, found.others, found.show_all) == ((3, 4, 2, 1), 1, True)
    found = choose(tree, teams, (), restricted=True, want_all=True)
    assert (found.tree.roots, found.others, found.show_all) == ((2,), 0, False)

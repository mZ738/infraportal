"""Gleichzeitiges Bearbeiten der Einstellungen eines Repositorys."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ..formulare import conflicting_saves, page_form
from .test_seiten import World, as_user, create
from .test_seiten import world as world

URL = "/git/r/skripte/settings"


def test_settings_refuse_and_take_over(world: tuple[TestClient, World]) -> None:
    client, w = world
    assert create(client, as_user(client, "anna")).status_code == 303
    page = conflicting_saves(client, URL, ("description", "neu"), ("description", "anders"))
    assert '<a href="#field-repo-description">Beschreibung</a>' in page
    assert '<span class="stored-value">neu</span>' in page
    again = page_form(page, "description")
    assert again["description"] == "anders"
    assert client.post(URL, data=again, follow_redirects=False).status_code == 303
    repo = w.repos.by_name("skripte")
    assert repo is not None
    assert repo.description == "anders"


def test_archiving_in_between_is_not_undone(world: tuple[TestClient, World]) -> None:
    client, w = world
    create(client, as_user(client, "anna"))
    opened = page_form(client.get(URL).text, "description")
    first = {**opened, "archived": "1"}
    assert client.post(URL, data=first, follow_redirects=False).status_code == 303
    refused = client.post(URL, data={**opened, "description": "x"}, follow_redirects=False)
    assert refused.status_code == 409
    again = page_form(refused.text, "description")
    assert (again["description"], again["archived"]) == ("x", "1")
    assert client.post(URL, data=again, follow_redirects=False).status_code == 303
    repo = w.repos.by_name("skripte")
    assert repo is not None
    assert (repo.description, repo.archived) == ("x", True)

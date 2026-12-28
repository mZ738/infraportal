"""Seit 4.6.0: Checklisten frei benennbar und beliebig viele (Seite „Listen“)."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import Repository
from infraportal.sappackages.models import ItemData
from infraportal.sappackages.repository import PackageRepository
from infraportal.suggestions import SuggestionStore

from ..conftest import TEST_PASSWORD, csrf_from, login, make_client

APP = "/sappackages"


@pytest.fixture
def store(logged_in: TestClient, settings: Settings) -> PackageRepository:
    return PackageRepository(Database(settings.database_path))


def send(client: TestClient, rows: list[tuple[str, str, str]], new: str = "", **extra: object):
    """Die Seite „Listen“ abschicken: je Zeile Schlüssel, Name und Reihenfolge."""
    token = csrf_from(client.get(f"{APP}/lists").text)
    data: dict[str, object] = {
        "csrf_token": token,
        "key": [key for key, _, _ in rows],
        "name": [name for _, name, _ in rows],
        "position": [position for _, _, position in rows],
        "new": new,
        **extra,
    }
    return client.post(f"{APP}/lists", data=data, follow_redirects=False)


def choices(html: str) -> list[str]:
    """Die Checklisten der Auswahl oben auf der Übersicht."""
    found = re.search(r'<select id="list" name="list">(.*?)</select>', html, re.S)
    assert found
    return re.findall(r'<option value="[^"]+"[^>]*>([^<]+)</option>', found.group(1))


def test_buttons_sit_in_the_app_bar(client: TestClient, store: PackageRepository) -> None:
    page = client.get(f"{APP}/").text
    head, _, body = page.partition('<form class="toolbar"')
    assert f'href="{APP}/lists"' in head
    assert f'href="{APP}/systems"' in head
    assert f'href="{APP}/systems">Systeme' not in body


def test_rename_reorder_and_add(client: TestClient, store: PackageRepository) -> None:
    rows = [("hr", "HR Packages", "2"), ("fi", "FI Packages", "1")]
    assert send(client, rows, new="  BW   Packages ").status_code == 303
    assert store.lists() == {"fi": "FI Packages", "hr": "HR Packages", "l1": "BW Packages"}
    assert choices(client.get(f"{APP}/").text) == ["FI Packages", "HR Packages", "BW Packages"]
    audit = client.get("/admin/audit").text
    assert "SAP-Package-Listen ändern" in audit
    assert "neu: BW Packages" in audit
    # Die neue Liste nimmt Punkte an und erscheint im Formular.
    assert "BW Packages" in client.get(f"{APP}/new?list=l1").text
    store.create(ItemData("l1", "Import", system="B01"))
    assert "Import" in client.get(f"{APP}/?list=l1&system=B01").text


def test_swapping_two_names(client: TestClient, store: PackageRepository) -> None:
    rows = [("hr", "SAP FI Support Packages", "1"), ("fi", "SAP HR Support Packages", "2")]
    assert send(client, rows).status_code == 303
    assert store.lists() == {"hr": "SAP FI Support Packages", "fi": "SAP HR Support Packages"}


@pytest.mark.parametrize(
    ("rows", "new", "message"),
    [
        ([("hr", "Eins", "1"), ("fi", "eins", "2")], "", "„eins“ steht doppelt da."),
        ([("hr", "Eins", "1"), ("fi", "Zwei", "2")], "zwei", "„zwei“ steht doppelt da."),
        ([("hr", " ", "1"), ("fi", "Zwei", "2")], "", "Jede Checkliste braucht einen Namen."),
        ([("hr", "Eins", "0"), ("fi", "Zwei", "2")], "", "Reihenfolge: eine Zahl von 1 bis 999"),
        ([("hr", "Eins", "1")], "", "Die Listen haben sich inzwischen geändert."),
    ],
)
def test_refuses_bad_input(
    client: TestClient,
    store: PackageRepository,
    rows: list[tuple[str, str, str]],
    new: str,
    message: str,
) -> None:
    answer = send(client, rows, new=new)
    assert answer.status_code == 400
    assert message in answer.text
    assert store.lists() == {"hr": "SAP HR Support Packages", "fi": "SAP FI Support Packages"}


def test_delete_only_empty_lists(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    store.create(ItemData("hr", "Import", system="P01"))
    store.assign({"Q01": "fi"})
    rows = [("hr", "SAP HR Support Packages", "1"), ("fi", "SAP FI Support Packages", "2")]
    page = client.get(f"{APP}/lists").text
    assert 'name="remove" value="fi"' in page
    assert 'name="remove" value="hr"' not in page
    refused = send(client, rows, remove=["hr"])
    assert refused.status_code == 400
    assert "hat noch 1 Punkte" in refused.text
    assert send(client, rows, remove=["fi"]).status_code == 303
    assert store.lists() == {"hr": "SAP HR Support Packages"}
    # Die Zuordnung zur gelöschten Liste ist weg: Q01 steht wieder in allen.
    assert store.assignments() == {}
    assert "gelöscht: SAP FI Support Packages" in client.get("/admin/audit").text
    lists = SuggestionStore(Database(settings.database_path), ["sappackages"])
    lists.add("sap_system", ["Q01"])
    assert "Q01" in client.get(f"{APP}/?list=hr").text


def test_without_any_list(client: TestClient, store: PackageRepository) -> None:
    rows = [("hr", "SAP HR Support Packages", "1"), ("fi", "SAP FI Support Packages", "2")]
    assert send(client, rows, remove=["hr", "fi"]).status_code == 303
    assert store.lists() == {}
    page = client.get(f"{APP}/?list=hr&system=P01")
    assert page.status_code == 200
    assert "Es gibt noch keine Checkliste" in page.text
    assert client.get(f"{APP}/reset?list=hr&system=P01", follow_redirects=False).status_code == 303
    assert send(client, [], new="Neu").status_code == 303
    assert store.lists() == {"l1": "Neu"}


def test_readers_see_but_cannot_change(
    settings: Settings, repository: Repository, store: PackageRepository
) -> None:
    with make_client(settings) as client:
        repository.create_user("person", TEST_PASSWORD, "user", apps=[])
        repository.set_app_role("person", "sappackages", "viewer")
        login(client, "person")
        page = client.get(f"{APP}/lists").text
        assert "SAP HR Support Packages" in page
        assert 'name="name"' not in page
        token = csrf_from(client.get("/account").text)
        data = {"csrf_token": token, "key": ["hr"], "name": ["X"], "position": ["1"]}
        assert client.post(f"{APP}/lists", data=data).status_code == 403
    assert store.lists()["hr"] == "SAP HR Support Packages"

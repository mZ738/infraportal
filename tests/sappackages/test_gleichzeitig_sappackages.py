"""Gleichzeitiges Bearbeiten in der Anwendung SAP Package Bereitstellung."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.sappackages.models import ItemData
from infraportal.sappackages.repository import PackageRepository

from ..conftest import csrf_from
from ..formulare import conflicting_saves, page_form

APP = "/sappackages"


@pytest.fixture
def store(logged_in: TestClient, settings: Settings) -> PackageRepository:
    return PackageRepository(Database(settings.database_path))


def test_item_form_refuses_and_takes_over(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    number = store.create(ItemData("hr", "Import", system="P01"))
    person = store.people()[0]
    url = f"{APP}/{number}"
    page = conflicting_saves(client, url, ("assignee", str(person.id)), ("description", "von mir"))
    assert f'<span class="stored-value">{person.label}</span>' in page
    item = store.get(number)
    assert item is not None
    assert (item.assignee_id, item.description) == (person.id, "")
    with Database(settings.database_path).connect() as conn:
        entries = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'SAP-Package-Punkt ändern'"
        ).fetchone()[0]
    assert entries == 1, "ein abgewiesenes Formular steht nicht im Protokoll"
    again = page_form(page, "description")
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    item = store.get(number)
    assert item is not None
    assert (item.assignee_id, item.description) == (person.id, "von mir")


def test_status_button_in_between_is_not_undone(
    client: TestClient, store: PackageRepository
) -> None:
    number = store.create(ItemData("hr", "Import", system="P01"))
    opened = page_form(client.get(f"{APP}/{number}").text, "description")
    store.set_status(number, "in_arbeit")
    refused = client.post(f"{APP}/{number}", data={**opened, "description": "neu"})
    assert refused.status_code == 409
    assert page_form(refused.text, "description")["status"] == "in_arbeit"


def rows_of(html: str) -> dict[str, list[str] | str]:
    """Die Seite „Listen“ mit allen Zeilen, wie der Browser sie schickt."""
    form = html[html.index(f'action="{APP}/lists"') :]
    seen = re.search(r'name="form_seen" value="([^"]+)"', form)
    assert seen, "edit_mark fehlt im Formular"
    return {
        "csrf_token": csrf_from(html),
        "form_seen": seen.group(1),
        "key": re.findall(r'name="key" value="([^"]*)"', form),
        "name": re.findall(r'name="name" value="([^"]*)"', form),
        "position": re.findall(r'name="position"[^>]* value="([^"]*)"', form),
        "new": "",
    }


def test_lists_refuse_and_take_over(client: TestClient, store: PackageRepository) -> None:
    url = f"{APP}/lists"
    opened = rows_of(client.get(url).text)
    assert opened["key"] == ["hr", "fi"]
    theirs = {**opened, "name": ["HR neu", opened["name"][1]]}
    mine = {**opened, "name": [opened["name"][0], "FI neu"], "new": "BW"}
    assert client.post(url, data=theirs, follow_redirects=False).status_code == 303
    refused = client.post(url, data=mine, follow_redirects=False)
    assert refused.status_code == 409
    assert "Nicht gespeichert: inzwischen geändert" in refused.text
    assert 'href="#name-hr"' in refused.text
    assert 'id="name-hr"' in refused.text
    assert store.lists() == {"hr": "HR neu", "fi": "SAP FI Support Packages"}
    again = {**rows_of(refused.text), "new": "BW"}
    assert again["name"] == ["HR neu", "FI neu"]
    assert 'name="new" value="BW"' in refused.text
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    assert store.lists() == {"hr": "HR neu", "fi": "FI neu", "l1": "BW"}


def test_lists_keep_the_mark_after_an_input_error(
    client: TestClient, store: PackageRepository
) -> None:
    opened = rows_of(client.get(f"{APP}/lists").text)
    bad = client.post(f"{APP}/lists", data={**opened, "name": ["", "FI"]})
    assert bad.status_code == 400
    assert rows_of(bad.text)["form_seen"] == opened["form_seen"]

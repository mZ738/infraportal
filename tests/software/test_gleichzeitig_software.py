"""Gleichzeitiges Bearbeiten eines Software-Produkts und seiner kleinen Formulare."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database

from ..conftest import login
from ..formulare import conflicting_saves, page_form
from .test_software import (  # noqa: F401 - Fixtures
    client,
    database,
    fake_installers,
    settings,
    share,
)
from .test_software_soll import putty


def save(web: TestClient, url: str, data: dict[str, str]) -> str:
    answer = web.post(url, data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text[:2000]
    return answer.headers["location"]


def test_product(
    client: TestClient,  # noqa: F811
    database: Database,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    url = f"/software/products/{putty(database, settings, share)}/edit"
    login(client)
    page = conflicting_saves(client, url, ("team", "Betrieb"), ("name", "PuTTY neu"))
    again = page_form(page, "folder")
    assert (again["team"], again["name"]) == ("Betrieb", "PuTTY neu")
    save(client, url, again)
    now = page_form(client.get(url).text, "folder")
    assert (now["team"], now["name"]) == ("Betrieb", "PuTTY neu")


@pytest.mark.parametrize(
    ("form", "field", "theirs", "mine"),
    [
        ("rule", "key", {"key": "ihrer"}, {"publisher": "Firma A", "name": "meiner"}),
        ("args", "args", {"args": "/quiet"}, {"args": "/passive"}),
        ("required", "teams", {"teams": "Web,DB"}, {"every": "1"}),
    ],
)
def test_small_forms_show_the_stored_state(
    client: TestClient,  # noqa: F811
    database: Database,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
    form: str,
    field: str,
    theirs: dict[str, str],
    mine: dict[str, str],
) -> None:
    product = f"/software/products/{putty(database, settings, share)}"
    login(client)
    opened = page_form(client.get(product).text, field)
    save(client, f"{product}/{form}", {**opened, **theirs})
    after = page_form(client.get(product).text, field)
    target = save(client, f"{product}/{form}", {**opened, **mine})
    assert "msg=edit_conflict#" in target
    page = client.get(target).text
    assert "Nicht gespeichert: inzwischen geändert." in page
    assert {**page_form(page, field), "csrf_token": ""} == {**after, "csrf_token": ""}
    assert after["form_seen"] != opened["form_seen"]
    assert "edit_conflict" not in save(client, f"{product}/{form}", {**after, **mine})

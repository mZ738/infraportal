"""„Punkte kopieren“: Auswahl, Vorschau, Kopie, Rechte."""

from __future__ import annotations

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.sappackages.models import NO_SYSTEM, ItemData
from infraportal.sappackages.repository import PackageRepository
from infraportal.suggestions import SuggestionStore

from ..conftest import TEST_PASSWORD, csrf_from, login
from .test_sachgebiet import FOREIGN, FREE, OWN, world

APP = "/sappackages"
COPY = f"{APP}/copy"


@pytest.fixture
def store(logged_in: TestClient, settings: Settings) -> PackageRepository:
    database = Database(settings.database_path)
    SuggestionStore(database, ["sappackages"]).add("sap_system", ["P01", "Q01", "T01"])
    return PackageRepository(database)


def form(client: TestClient, system: str = "P01", **changes: object) -> dict[str, object]:
    """Das Formular mit allen verborgenen Feldern und den angekreuzten Punkten."""
    html = client.get(f"{COPY}?list=hr&system={system}").text
    data: dict[str, object] = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', html))
    data["item"] = re.findall(r'name="item" value="(\d+)" checked', html)
    return {**data, "csrf_token": csrf_from(html), "target": ["Q01"], **changes}


def fill(store: PackageRepository) -> list[int]:
    person = store.people()[0].id
    return [
        store.create(
            ItemData(
                "hr",
                "Import",
                description="Reihenfolge beachten",
                tenants="100",
                assignee_id=person,
                due_on=date(2099, 1, 2),
                status="erledigt",
                ticket_id=4711,
                system="P01",
            )
        ),
        store.create(ItemData("hr", "Abnahme", status="in_arbeit", system="P01")),
    ]


def test_preview_writes_nothing_and_copy_takes_the_task_only(
    client: TestClient, store: PackageRepository
) -> None:
    fill(store)
    data = form(client, target=["Q01", "T01"])
    assert len(data["item"]) == 2
    preview = client.post(COPY, data=data)
    assert preview.status_code == 200
    assert "4 Punkte werden" in preview.text
    assert store.items("hr", "Q01") == []
    done = client.post(COPY, data={**data, "step": "copy"}, follow_redirects=False)
    assert done.status_code == 303
    assert done.headers["location"] == f"{APP}/?list=hr&system=P01&msg=copied"
    source = store.items("hr", "P01")
    for system in ("Q01", "T01"):
        first, second = store.items("hr", system)
        assert (first.title, first.description) == ("Import", "Reihenfolge beachten")
        assert first.assignee_id == source[0].assignee_id
        assert (first.status, first.due_on, first.ticket_id, first.tenants) == (
            "offen",
            None,
            None,
            "",
        )
        assert (second.title, second.status) == ("Abnahme", "offen")
    # Die Quelle bleibt, wie sie war.
    assert [item.status for item in source] == ["erledigt", "in_arbeit"]
    audit = client.get("/admin/audit").text
    assert "SAP-Package-Punkte kopieren" in audit
    assert "von P01; Q01: 2 kopiert; T01: 2 kopiert" in audit


def test_same_names_are_skipped_and_named(client: TestClient, store: PackageRepository) -> None:
    fill(store)
    store.create(ItemData("hr", "IMPORT", description="bleibt", system="Q01"))
    data = form(client)
    preview = client.post(COPY, data=data).text
    assert "1 Punkt wird" in preview
    assert "Übersprungen, schon vorhanden:</strong> Import</p>" in preview
    for expected in ("msg=copied", "msg=copied_none"):  # zweimal abgeschickt legt nichts doppelt an
        done = client.post(COPY, data={**data, "step": "copy"}, follow_redirects=False)
        assert done.headers["location"].endswith(expected)
    found = store.items("hr", "Q01")
    assert [(item.title, item.description) for item in found] == [
        ("IMPORT", "bleibt"),
        ("Abnahme", ""),
    ]
    nothing = client.post(COPY, data=data).text
    assert "Es gibt nichts zu kopieren" in nothing
    assert 'value="copy"' not in nothing


def test_tenants_only_on_request_and_one_point_per_tenant(
    client: TestClient, store: PackageRepository
) -> None:
    for tenant in ("100", "200"):
        store.create(ItemData("hr", "Import", tenants=tenant, system="P01"))
    client.post(COPY, data=form(client, tenants="1", step="copy"))
    assert [item.tenants for item in store.items("hr", "Q01")] == ["100", "200"]


def test_points_without_a_system_and_people_who_left(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    users = Repository(Database(settings.database_path))
    gone = users.create_user("weg", TEST_PASSWORD, ROLE_USER).id
    store.create(ItemData("hr", "Beispiel", assignee_id=gone))
    with Database(settings.database_path).transaction() as conn:
        conn.execute("UPDATE users SET disabled_at = '2026-01-01T00:00:00Z' WHERE id = ?", (gone,))
    client.post(COPY, data=form(client, NO_SYSTEM, step="copy"))
    (item,) = store.items("hr", "Q01")
    assert (item.title, item.assignee_id) == ("Beispiel", None)


def test_choosing_again_keeps_the_choice_and_missing_choices_are_named(
    client: TestClient, store: PackageRepository
) -> None:
    first, second = fill(store)
    again = client.post(COPY, data=form(client, item=[str(first)], step="choose"))
    assert again.status_code == 200
    assert f'name="item" value="{first}" checked' in again.text
    assert f'name="item" value="{second}">' in again.text
    assert 'name="target" value="Q01" checked' in again.text
    for changes, message in (
        ({"target": []}, "Bitte mindestens ein Zielsystem wählen."),
        ({"item": []}, "Bitte mindestens einen Punkt wählen."),
    ):
        refused = client.post(COPY, data=form(client, **changes, step="copy"))
        assert refused.status_code == 400
        assert message in refused.text


@pytest.mark.parametrize(
    "changes",
    [
        {"item": ["999999"]},
        {"item": ["²"]},
        {"target": ["P01"]},
        {"target": ["X99"]},
        {"list": "weg"},
        {"system": "X99"},
    ],
)
def test_refuses_foreign_values(
    client: TestClient, store: PackageRepository, changes: dict[str, object]
) -> None:
    fill(store)
    assert client.post(COPY, data=form(client, **changes, step="copy")).status_code == 400
    assert store.items("hr", "Q01") == []


def test_a_system_of_another_list_is_no_target(
    client: TestClient, store: PackageRepository
) -> None:
    fill(store)
    store.assign({"Q01": "fi"})
    page = client.get(f"{COPY}?list=hr&system=P01").text
    assert 'name="target" value="T01"' in page
    assert 'name="target" value="Q01"' not in page
    assert client.post(COPY, data=form(client, step="copy")).status_code == 400


def test_csrf_and_read_only(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    fill(store)
    data = form(client, step="copy")
    assert client.post(COPY, data={**data, "csrf_token": "falsch"}).status_code == 403
    users = Repository(Database(settings.database_path))
    users.create_user("leser", TEST_PASSWORD, ROLE_VIEWER, apps=["sappackages"])
    client.post("/logout", data={"csrf_token": data["csrf_token"]})
    assert login(client, "leser").status_code == 303
    page = client.get(f"{APP}/?list=hr&system=P01").text
    assert "Import" in page
    assert "Punkte kopieren" not in page
    assert client.get(f"{COPY}?list=hr&system=P01").status_code == 403
    own = {**data, "csrf_token": csrf_from(client.get("/account").text)}
    assert client.post(COPY, data=own).status_code == 403
    assert store.items("hr", "Q01") == []


def test_a_restricted_user_copies_only_what_he_sees(client: TestClient, settings: Settings) -> None:
    store, ids = world(settings)
    SuggestionStore(Database(settings.database_path), ["sappackages"]).add("sap_system", ["Q01"])
    assert login(client, "eng").status_code == 303
    assert FOREIGN not in client.get(f"{COPY}?list=hr&system=P01").text
    data = form(client, step="copy")
    assert client.post(COPY, data={**data, "item": [str(ids[FOREIGN])]}).status_code == 400
    client.post(COPY, data=data)
    found = store.items("hr", "Q01")
    assert [item.title for item in found] == [OWN, FREE]
    assert {item.task_id for item in found} == {None}

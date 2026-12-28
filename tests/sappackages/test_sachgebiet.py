"""Punkte der Checklisten und die Einschränkung auf Sachgebiete.

``sap_package_items.task_id`` ist ein Fremdschlüssel auf ``tasks``. ``teamscope`` filtert alles,
was per Fremdschlüssel an einer Tabelle mit Sachgebiet hängt: Ein Punkt mit der Aufgabe eines
fremden Sachgebiets fehlt einem Eingeschränkten, in der Anwendung wie in der Suche
(docs/suche.md, docs/sap-packages.md). Bis 4.11.0 brach „Alle auf Offen setzen“ für ihn mit
„Nicht gefunden“ ab, sobald die Liste einen solchen Punkt enthielt; jetzt setzt es zurück, was
er sieht.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository
from infraportal.sappackages.models import ItemData
from infraportal.sappackages.repository import PackageRepository

from ..conftest import TEST_PASSWORD, csrf_from, login

APP = "/sappackages"
SID = "P01"
OWN, FOREIGN, FREE = "Punkt mit eigener Aufgabe", "Punkt mit fremder Aufgabe", "Punkt ohne Aufgabe"


def world(settings: Settings) -> tuple[PackageRepository, dict[str, int]]:
    """Drei Punkte: Aufgabe im eigenen Sachgebiet, im fremden und keine."""
    database = Database(settings.database_path)
    tasks: dict[str, int] = {}
    with database.transaction() as conn:
        for team in ("Team A", "Netz"):
            tasks[team] = conn.execute(
                "INSERT INTO tasks (title, team, created_at, updated_at) VALUES (?, ?,"
                " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                (f"Aufgabe {team}", team),
            ).lastrowid
    store = PackageRepository(database)
    ids = {
        OWN: store.create(ItemData("hr", OWN, task_id=tasks["Team A"], system=SID)),
        FOREIGN: store.create(ItemData("hr", FOREIGN, task_id=tasks["Netz"], system=SID)),
        FREE: store.create(ItemData("hr", FREE, system=SID)),
    }
    users = Repository(database)
    users.create_user("eng", TEST_PASSWORD, ROLE_USER)
    users.set_teams("eng", ("Team A",), restricted=True)
    return store, ids


def test_a_restricted_connection_sees_no_item_of_a_foreign_task(
    client: TestClient, settings: Settings
) -> None:
    store, ids = world(settings)
    with teamscope.restricted(("Team A",)):
        assert {item.title for item in store.items("hr", SID)} == {OWN, FREE}
        assert store.get(ids[FOREIGN]) is None
    assert {item.title for item in store.items("hr", SID)} == {OWN, FOREIGN, FREE}


def test_reset_touches_what_the_restricted_user_sees(
    client: TestClient, settings: Settings
) -> None:
    store, ids = world(settings)
    for item_id in ids.values():
        store.set_status(item_id, "erledigt")
    with teamscope.restricted(("Team A",)):
        assert store.reset("hr", SID, ["100"]) == 2
    after = {item.title: item for item in store.items("hr", SID)}
    assert (after[OWN].status, after[OWN].task_id, after[OWN].tenants) == ("offen", None, "100")
    assert (after[FREE].status, after[FREE].tenants) == ("offen", "100")
    # Der verborgene Punkt bleibt, wie er war.
    assert (after[FOREIGN].status, after[FOREIGN].tenants) == ("erledigt", "")
    assert after[FOREIGN].task_id is not None
    # Ohne Einschränkung trifft es alle drei.
    assert store.reset("hr", SID) == 3


def test_the_page_resets_the_list_for_a_restricted_user(
    client: TestClient, settings: Settings
) -> None:
    store, _ = world(settings)
    assert login(client, "eng").status_code == 303
    page = client.get(f"{APP}/?list=hr&system={SID}")
    assert page.status_code == 200
    assert OWN in page.text
    assert FREE in page.text
    assert FOREIGN not in page.text
    form = client.get(f"{APP}/reset?list=hr&system={SID}")
    assert form.status_code == 200
    done = client.post(
        f"{APP}/reset",
        data={"csrf_token": csrf_from(form.text), "list": "hr", "system": SID, "confirm": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    tasks = {item.title: item.task_id for item in store.items("hr", SID)}
    assert tasks[OWN] is None
    assert tasks[FOREIGN] is not None

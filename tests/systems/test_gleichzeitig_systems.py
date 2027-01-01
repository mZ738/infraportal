"""Gleichzeitiges Bearbeiten in Server / Systeme."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.repository import Repository

from ..conftest import login
from ..formulare import conflicting_saves, page_form
from .conftest import AUTH, OTHER, REPORT, report
from .test_aenderungsjournal import entry
from .test_autostart import FORM
from .test_autostart import World as Services
from .test_autostart_voraussetzungen import depend
from .test_autostart_voraussetzungen import world as services
from .test_verbindungen import APP, DB, PAGE, World, world

__all__ = ["services", "world"]

SERVER = "/systems/systems/1"


def save(client: TestClient, url: str, data: dict[str, str]) -> str:
    answer = client.post(url, data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text[:2000]
    return answer.headers["location"]


def actions(client: TestClient, action: str) -> int:
    database = Database(client.app.state.systems.state.repository.database.path)  # type: ignore[attr-defined]
    with database.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = ?", (action,)
        ).fetchone()[0]


def test_connection(world: World) -> None:
    assert world.add(APP, DB).status_code == 303
    url = f"{PAGE}/1/edit"
    page = conflicting_saves(world.client, url, ("protocol", "tcp"), ("purpose", "von mir"))
    assert 'Protokoll</a>: <span class="stored-value">TCP</span>' in page
    assert actions(world.client, "Eingetragene Verbindung bearbeiten") == 1
    save(world.client, url, page_form(page, "purpose"))
    now = page_form(world.client.get(url).text, "purpose")
    assert (now["protocol"], now["purpose"]) == ("tcp", "von mir")


def test_journal_entry(client: TestClient) -> None:
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    login(client)
    assert entry(client).status_code == 303
    url = f"{SERVER}/journal/1/edit"
    page = conflicting_saves(client, url, ("ticket_reference", "4711"), ("details", "von mir"))
    assert actions(client, "Eingetragene Änderung bearbeiten") == 1
    save(client, url, page_form(page, "details"))
    now = page_form(client.get(url).text, "details")
    assert (now["ticket_reference"], now["details"]) == ("4711", "von mir")


def test_automatic_start(services: Services) -> None:
    url = f"{FORM}?name=appdienst"
    page = conflicting_saves(services.client, url, ("attempts", "3"), ("attempts", "2"), post=FORM)
    assert 'Versuche</a>, gespeichert ist: <span class="stored-value">3</span>' in page
    assert services.rows()["appdienst"][0] == 3
    save(services.client, FORM, page_form(page, "attempts"))
    assert services.rows()["appdienst"][0] == 2


def test_dependencies_of_a_service(services: Services) -> None:
    assert depend(services, "laeuft").status_code == 303
    url = f"{SERVER}/services/dependencies"
    page = conflicting_saves(
        services.client,
        f"{url}?name=appdienst",
        ("requires", "laeuft\ndb01/sqldienst"),
        ("requires", "aus"),
        post=url,
    )
    assert "db01.firma.example/sqldienst" in page
    again = page_form(page, "requires")
    assert again["requires"] == "aus"
    save(services.client, url, again)
    now = page_form(services.client.get(f"{url}?name=appdienst").text, "requires")
    assert now["requires"] == "aus"


def test_limits_and_owners_on_the_server_page(client: TestClient) -> None:
    client.post(REPORT, json=report(), headers=AUTH)
    login(client)
    users = Repository(Database(client.app.state.systems.state.repository.database.path))  # type: ignore[attr-defined]
    people = {
        name: str(users.create_user(name, OTHER, "user", apps=["systems"]).id)
        for name in ("anna", "ben")
    }
    for path, field, theirs, mine in (
        ("load-limits", "cpu_warn", {"cpu_warn": "80"}, {"off": "1"}),
        ("owners", "owner", {"owner": people["anna"]}, {"owner": people["ben"]}),
    ):
        url = f"{SERVER}/{path}"
        opened = page_form(client.get(SERVER).text, field)
        save(client, url, {**opened, **theirs})
        target = save(client, url, {**opened, **mine})
        assert "msg=edit_conflict#" in target
        page = client.get(target).text
        assert "Nicht gespeichert: inzwischen geändert." in page
        current = page_form(page, field)
        assert theirs.items() <= current.items()
        # Mit dem aktuellen Stand geöffnet, geht das Speichern.
        assert "_saved" in save(client, url, {**current, **mine})
    assert actions(client, "Schwellen der Auslastung ändern") == 2
    assert actions(client, "Verantwortliche ändern") == 2


def test_rename(client: TestClient) -> None:
    client.post(REPORT, json=report(), headers=AUTH)
    login(client)
    url = f"{SERVER}/rename"
    page = conflicting_saves(
        client, url, ("name", "web02.firma.example"), ("name", "web03.firma.example")
    )
    assert 'gespeichert ist: <span class="stored-value">web02.firma.example</span>' in page
    assert "web02.firma.example" in client.get(SERVER).text
    save(client, url, page_form(page, "name"))
    assert "web03.firma.example" in client.get(SERVER).text


def test_rename_in_the_list_of_short_names(client: TestClient) -> None:
    client.post(REPORT, json=report(), headers=AUTH)
    repository = client.app.state.systems.state.repository  # type: ignore[attr-defined]
    with repository.database.transaction() as conn:
        conn.execute("UPDATE systems SET name = 'web01' WHERE id = 1")
    login(client)
    opened = page_form(client.get("/systems/names").text, "back")
    save(client, f"{SERVER}/rename", {**opened, "name": "web02.firma.example"})
    refused = client.post(f"{SERVER}/rename", data={**opened, "name": "web03.firma.example"})
    assert refused.status_code == 409
    assert "Der Server heißt jetzt web02.firma.example." in refused.text
    assert repository.get_system(1).name == "web02.firma.example"

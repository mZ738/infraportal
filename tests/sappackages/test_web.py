"""Seit 4.1.0: Anwendung „SAP Package Bereitstellung“ mit zwei Checklisten."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import db
from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database
from infraportal.repository import Repository
from infraportal.sappackages.models import ItemData, split_tenants
from infraportal.sappackages.repository import PackageRepository
from infraportal.suggestions import SuggestionStore

from ..conftest import TEST_PASSWORD, csrf_from, login, make_client

APP = "/sappackages"
SID = "P01"
HR = f"{APP}/?list=hr&system={SID}"


@pytest.fixture
def store(logged_in: TestClient, settings: Settings) -> PackageRepository:
    return PackageRepository(Database(settings.database_path))


def fields(client: TestClient, url: str, **changes: str) -> dict[str, str]:
    """Alle Felder des Formulars, wie sie der Browser schickt."""
    html = client.get(url).text
    names = ("checklist", "title", "description", "tenants", "assignee", "due_on")
    data = dict.fromkeys((*names, "status", "ticket", "task"), "")
    data |= {"csrf_token": csrf_from(html), "checklist": "hr", "system": SID}
    data["status"] = "offen"
    for name in ("title", "tenants", "due_on", "ticket", "task"):
        match = re.search(rf'name="{name}" value="([^"]*)"', html)
        assert match, name
        data[name] = match.group(1)
    return data | changes


def titles(html: str) -> list[str]:
    return re.findall(r"<strong>(.*?)</strong>", html)


def test_create_and_show_every_field(client: TestClient, store: PackageRepository) -> None:
    admin = store.people()[0]
    done = client.post(
        f"{APP}/new",
        data=fields(
            client,
            f"{APP}/new?list=fi",
            checklist="fi",
            title="SPs herunterladen",
            description="Aus dem Launchpad",
            tenants="Mandant A, mandant a, Mandant B",
            assignee=str(admin.id),
            due_on="12.01.2099",
            status="in_arbeit",
            ticket="#4711",
        ),
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert done.headers["location"] == f"{APP}/?list=fi&system={SID}&msg=saved"
    html = client.get(f"{APP}/?list=fi&system={SID}").text
    for text in (
        "SPs herunterladen",
        "Aus dem Launchpad",
        "Mandant A, Mandant B",
        "12.01.2099",
        "Ticket 4711",
        admin.label,
        '<option value="in_arbeit" selected>In Arbeit</option>',
    ):
        assert text in html
    assert "SPs herunterladen" not in client.get(HR).text


def test_description_unfolds_on_demand(client: TestClient, store: PackageRepository) -> None:
    """Seit 4.13.0: Die Beschreibung steht zugeklappt unter dem Titel; ohne sie nur der Titel."""
    store.create(ItemData("hr", "Mit Text", description="Erst prüfen", system=SID))
    store.create(ItemData("hr", "Ohne Text", system=SID))
    html = client.get(HR).text
    fold = (
        '<details class="item-fold"><summary><strong>Mit Text</strong></summary>'
        '<p class="item-text muted small">Erst prüfen</p></details>'
    )
    assert fold in html
    assert "<details open" not in html.split("<main", 1)[1]
    assert "<div><strong>Ohne Text</strong></div>" in html
    assert html.count('class="item-fold"') == 1


def test_sorted_by_due_date_without_date_last(client: TestClient, store: PackageRepository) -> None:
    for title, due in (("ohne", None), ("spät", date(2099, 2, 1)), ("früh", date(2020, 1, 1))):
        store.create(ItemData("hr", title, due_on=due, system=SID))
    html = client.get(HR).text
    assert titles(html) == ["früh", "spät", "ohne"]
    assert html.count("überfällig") == 1
    assert titles(client.get(f"{HR}&dir=desc").text) == ["spät", "früh", "ohne"]


def test_errors_keep_the_input(client: TestClient, store: PackageRepository) -> None:
    answer = client.post(
        f"{APP}/new",
        data=fields(
            client,
            f"{APP}/new",
            title="Import",
            due_on="31.02.2027",
            ticket="abc",
            task="999",
            assignee="12345",
        ),
    )
    assert answer.status_code == 400
    for field in ("due_on", "ticket", "task", "assignee"):
        assert f'id="field-{field}-error"' in answer.text
    assert 'value="Import"' in answer.text
    assert store.items("hr", SID) == []


def test_status_edit_and_delete(client: TestClient, store: PackageRepository) -> None:
    number = store.create(ItemData("hr", "Abnahme", system=SID))
    token = csrf_from(client.get(HR).text)
    url = f"{APP}/{number}"
    done = client.post(
        f"{url}/status",
        data={"csrf_token": token, "status": "erledigt", "dir": "desc"},
        follow_redirects=False,
    )
    assert done.headers["location"] == f"{HR}&dir=desc&msg=saved#punkt-{number}"
    assert store.items("hr", SID)[0].status == "erledigt"
    assert (
        client.post(f"{url}/status", data={"csrf_token": token, "status": "x"}).status_code == 400
    )
    client.post(url, data=fields(client, url, title="Abnahme Fachbereich"))
    assert store.items("hr", SID)[0].title == "Abnahme Fachbereich"
    client.post(f"{url}/delete", data={"csrf_token": token})
    assert store.get(number) is not None
    client.post(f"{url}/delete", data={"csrf_token": token, "confirm": "1"})
    assert store.get(number) is None
    log = client.get("/admin/audit").text
    for action in ("Status ändern", "Punkt ändern", "Punkt löschen"):
        assert f"SAP-Package-{action}" in log


def make_task(settings: Settings, title: str) -> int:
    with Database(settings.database_path).transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO tasks (title, team, status, created_by, created_at, updated_at)"
            " VALUES (?, 'Team A', 'offen', 'admin', '2026-12-21T08:00:00Z',"
            " '2026-12-21T08:00:00Z')",
            (title,),
        )
    assert cursor.lastrowid
    return cursor.lastrowid


def test_link_to_a_task(client: TestClient, store: PackageRepository, settings: Settings) -> None:
    task = make_task(settings, "Transporte prüfen")
    client.post(
        f"{APP}/new", data=fields(client, f"{APP}/new", title="Import", task=f"#tasks/{task}")
    )
    html = client.get(HR).text
    assert f'<a href="/tasks/{task}">Aufgabe {task}: Transporte prüfen</a>' in html
    with Database(settings.database_path).transaction() as conn:
        conn.execute("DELETE FROM tasks WHERE id = ?", (task,))
    assert store.items("hr", SID)[0].task_id is None


def reset(client: TestClient, checklist: str, *tenants: str, confirm: str = "1"):
    html = client.get(f"{APP}/reset?list={checklist}&system={SID}").text
    return client.post(
        f"{APP}/reset",
        data={
            "csrf_token": csrf_from(html),
            "list": checklist,
            "system": SID,
            "confirm": confirm,
            "tenant": list(tenants),
        },
        follow_redirects=False,
    )


def test_reset_clears_one_list_only(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    person = store.people()[0].id
    full = ItemData(
        "hr",
        "Import",
        "Text",
        "Mandant A",
        person,
        date(2027, 1, 5),
        "erledigt",
        4711,
        make_task(settings, "Aufgabe"),
        SID,
    )
    store.create(full)
    store.create(
        ItemData("fi", "Import", tenants="Mandant F", status="erledigt", ticket_id=1, system=SID)
    )
    assert reset(client, "hr").status_code == 303
    item = store.items("hr", SID)[0]
    assert (item.status, item.due_on, item.ticket_id, item.task_id) == ("offen", None, None, None)
    assert (item.tenants, item.assignee_id, item.description) == ("Mandant A", person, "Text")
    other = store.items("fi", SID)[0]
    assert (other.status, other.ticket_id, other.tenants) == ("erledigt", 1, "Mandant F")


def test_reset_sets_the_chosen_tenants(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    SuggestionStore(Database(settings.database_path), ["sappackages"]).add(
        "tenants", ["Mandant B", "Mandant C"]
    )
    store.create(ItemData("hr", "Eins", tenants="Mandant A", system=SID))
    store.create(ItemData("hr", "Zwei", system=SID))
    page = client.get(f"{APP}/reset?list=hr&system={SID}").text
    for tenant in "ABC":
        assert f'name="tenant" value="Mandant {tenant}"' in page
    assert reset(client, "hr", "Mandant C", "Mandant B").status_code == 303
    assert [item.tenants for item in store.items("hr", SID)] == ["Mandant B, Mandant C"] * 2
    assert "Mandanten: Mandant B, Mandant C" in client.get("/admin/audit").text


def test_reset_refuses_unknown_values(client: TestClient, store: PackageRepository) -> None:
    store.create(ItemData("hr", "Eins", tenants="Mandant A", status="erledigt", system=SID))
    assert reset(client, "hr", "Mandant X").status_code == 400
    assert reset(client, "hr", confirm="").status_code == 400
    answer = client.post(f"{APP}/reset", data={"list": "hr", "system": SID, "confirm": "1"})
    assert answer.status_code == 403
    assert store.items("hr", SID)[0].status == "erledigt"


@pytest.mark.parametrize(("role", "allowed"), [("viewer", False), ("user", True)])
def test_roles(settings: Settings, repository: Repository, role: str, allowed: bool) -> None:
    store = PackageRepository(Database(settings.database_path))
    with make_client(settings) as client:
        repository.create_user("person", TEST_PASSWORD, "user", apps=[])
        repository.set_app_role("person", "sappackages", role)
        number = store.create(ItemData("hr", "Import", system=SID))
        login(client, "person")
        page = client.get(HR).text
        token = client.get("/account").text
        data = {"csrf_token": csrf_from(token), "status": "erledigt", "confirm": "1"}
        assert "Import" in page
        for text in ("Punkt anlegen", "Alle auf Offen setzen", "Bearbeiten"):
            assert (text in page) is allowed
        for path in ("new", "reset", str(number)):
            query = f"?list=hr&system={SID}"
            assert client.get(f"{APP}/{path}{query}").status_code == (200 if allowed else 403)
        assert client.post(f"{APP}/{number}/status", data=data).status_code == (
            200 if allowed else 403
        )
        if not allowed:
            for path in ("new", "reset", str(number), f"{number}/delete"):
                assert client.post(f"{APP}/{path}", data=data).status_code == 403
        assert store.get(number) is not None


def test_a_locked_person_stays_until_changed(
    client: TestClient, store: PackageRepository, repository: Repository, settings: Settings
) -> None:
    user = repository.create_user("kollege", TEST_PASSWORD, "user", apps=["sappackages"])
    number = store.create(ItemData("hr", "Import", assignee_id=user.id, system=SID))
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "UPDATE users SET disabled_at = '2026-12-21T08:00:00Z' WHERE id = ?", (user.id,)
        )
    assert user.id not in [person.id for person in store.people()]
    url = f"{APP}/{number}"
    assert "kollege (nicht mehr wählbar)" in client.get(url).text
    client.post(url, data=fields(client, url, assignee=str(user.id), title="Neu"))
    item = store.items("hr", SID)[0]
    assert (item.title, item.assignee_id) == ("Neu", user.id)


def test_the_list_comes_after_the_system(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    """Seit 4.4.0: Checkliste, dann System, dann die Punkte dieses Systems."""
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "INSERT INTO sap_systems (sid, created_at) VALUES ('H01', '2026-12-21T08:00:00Z')"
        )
    lists = SuggestionStore(Database(settings.database_path), ["sappackages", "sap"])
    lists.add("sap_system", ["Q01"])
    store.create(ItemData("fi", "Import", system="P01"))
    store.create(ItemData("fi", "Abnahme", system="Q01"))
    start = client.get(f"{APP}/?list=fi").text
    # Gepflegt zuerst, dann die SIDs der Anwendung SAP und die verwendeten Namen.
    options = re.findall(r'<option value="([A-Z]\d+)">', start)
    assert options == ["Q01", "H01", "P01"]
    assert "Wähle oben ein System" in start
    assert "ohne System" not in start
    assert titles(start) == []
    assert "Punkt anlegen" not in start
    page = client.get(f"{APP}/?list=fi&system=p01").text
    assert titles(page) == ["Import"]
    assert f'href="{APP}/new?list=fi&amp;system=P01"' in page
    assert "Wähle oben ein System" in client.get(f"{APP}/?list=fi&system=X99").text
    form = client.get(f"{APP}/new?list=fi&system=P01").text
    assert 'name="system" value="P01"' in form
    assert '<option value="fi" selected>' in form


def test_a_point_needs_a_system_in_the_known_spelling(
    client: TestClient, store: PackageRepository
) -> None:
    store.create(ItemData("hr", "Eins", system=SID))
    url = f"{APP}/new?list=hr"
    for wrong in ("", "-", "x" * 101):
        answer = client.post(f"{APP}/new", data=fields(client, url, title="Zwei", system=wrong))
        assert answer.status_code == 400
        assert 'id="field-system-error"' in answer.text
    client.post(f"{APP}/new", data=fields(client, url, title="Zwei", system="p01"))
    assert [item.system for item in store.items("hr", SID)] == [SID, SID]


def test_points_from_before_stand_under_without_system(
    client: TestClient, store: PackageRepository
) -> None:
    number = store.create(ItemData("hr", "Alt"))
    assert '<option value="-">ohne System</option>' in client.get(f"{APP}/").text
    url = f"{APP}/{number}"
    old = client.get(f"{APP}/?list=hr&system=-").text
    assert titles(old) == ["Alt"]
    done = client.post(
        f"{url}/status",
        data={"csrf_token": csrf_from(old), "status": "erledigt"},
        follow_redirects=False,
    )
    assert done.headers["location"].startswith(f"{APP}/?list=hr&system=-&")
    client.post(url, data=fields(client, url, system=SID))
    assert [item.title for item in store.items("hr", SID)] == ["Alt"]
    assert "ohne System" not in client.get(f"{APP}/").text


def test_reset_leaves_other_systems_alone(client: TestClient, store: PackageRepository) -> None:
    store.create(ItemData("hr", "Eins", status="erledigt", system=SID))
    store.create(ItemData("hr", "Eins", status="erledigt", system="Q01"))
    assert reset(client, "hr").status_code == 303
    assert store.items("hr", SID)[0].status == "offen"
    assert store.items("hr", "Q01")[0].status == "erledigt"
    assert "SAP HR Support Packages, P01" in client.get("/admin/audit").text
    answer = client.get(f"{APP}/reset?list=hr", follow_redirects=False)
    assert answer.headers["location"] == f"{APP}/?list=hr"


def test_renaming_a_system_keeps_the_sid_of_the_report(
    store: PackageRepository, settings: Settings
) -> None:
    database = Database(settings.database_path)
    with database.transaction() as conn:
        conn.execute("INSERT INTO sap_systems (sid, created_at) VALUES ('P01', '2026-12-21')")
    store.create(ItemData("hr", "Eins", system=SID))
    lists = SuggestionStore(database, ["sappackages", "sap"])
    assert lists.rename("sap_system", SID, "P02", apply_to_records=True) == 1
    assert len(store.items("hr", "P02")) == 1
    with database.connect() as conn:
        assert conn.execute("SELECT sid FROM sap_systems").fetchone()["sid"] == SID


def test_split_tenants() -> None:
    assert split_tenants(" A ,b, a,, B  C ") == ["A", "b", "B C"]


def test_migration_114_keeps_the_data(tmp_path: Path) -> None:
    """Von Stand 113 mit einem Benutzer und einer Aufgabe: beide bleiben, dazu kommen die
    Beispielpunkte (test_beispielliste.py)."""
    path = tmp_path / "portal.sqlite3"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", _MIGRATIONS[:113])
        Database(path).migrate()
    stamp = "2026-12-21T08:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 113
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, assignee_id, created_at, updated_at)"
            " VALUES ('Aufgabe', 'Betrieb', 1, ?, ?)",
            (stamp, stamp),
        )
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(_MIGRATIONS)
        assert conn.execute("SELECT title, assignee_id FROM tasks").fetchall() == [("Aufgabe", 1)]
        assert conn.execute("SELECT COUNT(*) FROM sap_package_items").fetchone()[0] == 6
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # Seit 119 ein Verweis auf sap_package_lists statt CHECK; wie im Portal mit Fremdschlüsseln.
        conn.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO sap_package_items (checklist, title, created_at, updated_at)"
                " VALUES ('xx', 't', '', '')"
            )


def test_migration_119_keeps_lists_points_and_systems(tmp_path: Path) -> None:
    """Von Stand 118 mit Punkten und Zuordnungen: beide Listen heißen wie bisher, nichts geht
    verloren, und eine neue Liste nimmt Punkte an."""
    path = tmp_path / "portal.sqlite3"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", _MIGRATIONS[:118])
        Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn, conn:
        # Bis 4.14.x legte erst 119 diese Tabelle an.
        conn.execute("DROP TABLE sap_package_lists")
        conn.execute(
            "INSERT INTO sap_package_items (checklist, title, created_at, updated_at, system)"
            " VALUES ('hr', 'Eins', 'a', 'b', 'P01'), ('fi', 'Zwei', 'c', 'd', 'Q01')"
        )
        conn.execute("INSERT INTO sap_package_systems (name, checklist) VALUES ('P01', 'hr')")
    Database(path).migrate()
    store = PackageRepository(Database(path))
    assert store.lists() == {"hr": "SAP HR Support Packages", "fi": "SAP FI Support Packages"}
    assert [i.title for i in store.items("hr", "P01")] == ["Eins"]
    assert [i.title for i in store.items("fi", "Q01")] == ["Zwei"]
    assert store.assignments() == {"p01": "hr"}
    store.save_lists({"fi": "FI", "hr": "HR"}, ["BW"], ())
    assert store.lists() == {"fi": "FI", "hr": "HR", "l1": "BW"}
    store.create(ItemData("l1", "Drei", system="B01"))
    assert store.list_counts() == {"hr": 1, "fi": 1, "l1": 1}
    with pytest.raises(ValueError, match="hr"):
        store.save_lists({"fi": "FI", "l1": "BW"}, [], ["hr"])
    assert "hr" in store.lists()


def options(html: str) -> list[str]:
    """Die Systeme der Auswahl oben auf der Übersicht."""
    found = re.search(r'<select id="system" name="system"[^>]*>(.*?)</select>', html, re.S)
    assert found
    return re.findall(r'<option value="([A-Z]\d+)"', found.group(1))


def assign(client: TestClient, **lists: str):
    page = client.get(f"{APP}/systems").text
    names = re.findall(r'<input type="hidden" name="name" value="([^"]+)">', page)
    data = {"csrf_token": csrf_from(page), "name": names, "list": [lists.get(n, "") for n in names]}
    return client.post(f"{APP}/systems", data=data, follow_redirects=False)


def test_a_system_belongs_to_one_checklist(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    """Seit 4.5.0: Ein zugeordnetes System steht nur in seiner Checkliste, ohne Zuordnung in
    beiden."""
    lists = SuggestionStore(Database(settings.database_path), ["sappackages"])
    lists.add("sap_system", ["P01", "Q01", "H01"])
    assert options(client.get(f"{APP}/?list=fi").text) == ["P01", "Q01", "H01"]
    done = assign(client, P01="hr", H01="fi")
    assert done.status_code == 303
    assert store.assignments() == {"p01": "hr", "h01": "fi"}
    assert options(client.get(f"{APP}/?list=hr").text) == ["P01", "Q01"]
    assert options(client.get(f"{APP}/?list=fi").text) == ["Q01", "H01"]
    # Beim Wechsel der Liste fällt ein System der anderen Liste weg (seit 4.5.1).
    switched = client.get(f"{APP}/?list=fi&system=P01").text
    assert "Wähle oben ein System" in switched
    assert 'value="P01"' not in switched
    assert "data-filter-sync" in switched
    kept = client.get(f"{APP}/?list=fi&system=Q01").text
    assert '<option value="Q01" selected>Q01</option>' in kept
    page = client.get(f"{APP}/systems").text
    assert '<option value="hr" selected>SAP HR Support Packages</option>' in page
    assert (
        "P01: SAP HR Support Packages; H01: SAP FI Support Packages"
        in client.get("/admin/audit").text
    )
    form = client.get(f"{APP}/new?list=fi").text
    assert 'value="P01"' not in form
    assert assign(client, H01="fi").status_code == 303
    assert store.assignments() == {"h01": "fi"}


def test_points_keep_their_system_visible(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    store.create(ItemData("fi", "Alt", system=SID))
    store.assign({SID: "hr"})
    assert options(client.get(f"{APP}/?list=fi").text) == [SID]
    page = client.get(f"{APP}/systems").text
    assert f'<a href="{APP}/?list=fi&amp;system={SID}">1</a>' in page
    number = store.items("fi", SID)[0].id
    url = f"{APP}/{number}"
    saved = client.post(url, data=fields(client, url, checklist="fi", title="Neu"))
    assert saved.status_code == 200
    assert [item.title for item in store.items("fi", SID)] == ["Neu"]
    new = client.post(
        f"{APP}/new", data=fields(client, f"{APP}/new?list=fi", checklist="fi", title="Zwei")
    )
    assert new.status_code == 400
    assert "„P01“ gehört zur Checkliste SAP HR Support Packages" in new.text
    assert [item.title for item in store.items("fi", SID)] == ["Neu"]


def test_systems_page_refuses_foreign_values(
    client: TestClient, store: PackageRepository, settings: Settings
) -> None:
    lists = SuggestionStore(Database(settings.database_path), ["sappackages"])
    lists.add("sap_system", [SID])
    token = csrf_from(client.get(f"{APP}/systems").text)
    for data in (
        {"name": ["X99"], "list": ["hr"]},
        {"name": [SID], "list": ["xx"]},
        {"name": [SID], "list": []},
    ):
        answer = client.post(f"{APP}/systems", data={"csrf_token": token, **data})
        assert answer.status_code == 400
    assert store.assignments() == {}


def test_systems_page_for_readers(
    settings: Settings, repository: Repository, store: PackageRepository
) -> None:
    store.create(ItemData("hr", "Import", system=SID))
    store.assign({SID: "hr"})
    with make_client(settings) as client:
        repository.create_user("person", TEST_PASSWORD, "user", apps=[])
        repository.set_app_role("person", "sappackages", "viewer")
        login(client, "person")
        page = client.get(f"{APP}/systems").text
        assert "SAP HR Support Packages" in page
        assert 'name="list"' not in page
        token = csrf_from(client.get("/account").text)
        data = {"csrf_token": token, "name": [SID], "list": [""]}
        assert client.post(f"{APP}/systems", data=data).status_code == 403
    assert store.assignments() == {"p01": "hr"}


def test_renaming_a_system_keeps_its_checklist(
    store: PackageRepository, settings: Settings
) -> None:
    store.create(ItemData("hr", "Eins", system=SID))
    store.assign({SID: "hr"})
    lists = SuggestionStore(Database(settings.database_path), ["sappackages"])
    lists.rename("sap_system", SID, "P02", apply_to_records=True)
    assert store.assignments() == {"p02": "hr"}

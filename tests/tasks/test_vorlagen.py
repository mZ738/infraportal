"""Seit 3.63.0: Vorlagen für Aufgaben und für Checklisten, je Sachgebiet.

Eine Aufgabenvorlage belegt „Aufgabe anlegen“ vor und kann auf eine Checklisten-Vorlage
verweisen, deren Punkte beim Anlegen mitkommen. Eine Checklisten-Vorlage lässt sich auch an
einer bestehenden Aufgabe einfügen. Beides entsteht auf der Seite „Vorlagen“ oder aus einer
Aufgabe („Als Vorlage speichern“).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import MAX_ITEMS
from infraportal.tasks.presets import PresetRepository, TaskPresetInput

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, day, task_form


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def presets_of(w: World) -> PresetRepository:
    return PresetRepository(w.database)


def audit(w: World) -> list[tuple[str, str]]:
    with w.database.connect() as conn:
        rows = conn.execute("SELECT action, target FROM audit_log ORDER BY id").fetchall()
    return [(row[0], row[1]) for row in rows]


def add_checklist(w: World, name: str, *items: str, team: str = "Betrieb") -> int:
    return presets_of(w).save_checklist(
        None, team=team, name=name, items=items, actor="admin", now=utc_now()
    )


def add_preset(w: World, name: str, team: str = "Betrieb", **fields: object) -> int:
    data = TaskPresetInput(team=team, name=name, **fields)  # type: ignore[arg-type]
    return presets_of(w).save_task(None, data, actor="admin", now=utc_now())


def test_checklist_preset_is_created_changed_and_deleted_on_its_page(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = client.post(
        "/tasks/templates/checklists/new",
        data={
            "csrf_token": token,
            "name": "  Server   abbauen ",
            "team": "Betrieb",
            "items": "Sicherung prüfen\n\n  DNS   entfernen \nMonitoring abmelden",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    (preset,) = presets_of(w).checklists("Betrieb")
    assert preset.name == "Server abbauen"
    assert preset.items == ("Sicherung prüfen", "DNS entfernen", "Monitoring abmelden")
    page = client.get("/tasks/templates?team=Betrieb").text
    assert "Server abbauen" in page
    assert "Monitoring abmelden" in page

    answer = client.post(
        f"/tasks/templates/checklists/{preset.id}/edit",
        data={
            "csrf_token": token,
            "name": "Server abbauen",
            "team": "Betrieb",
            "items": "Nur eins",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert presets_of(w).checklist(preset.id).items == ("Nur eins",)

    assert client.get(f"/tasks/templates/checklists/{preset.id}/delete").status_code == 200
    answer = client.post(
        f"/tasks/templates/checklists/{preset.id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert presets_of(w).checklists() == []
    actions = [action for action, _ in audit(w)]
    for expected in (
        "Checklisten-Vorlage anlegen",
        "Checklisten-Vorlage ändern",
        "Checklisten-Vorlage löschen",
    ):
        assert expected in actions


def test_names_are_unique_per_team_and_kind(world) -> None:
    client, w = world
    add_checklist(w, "Abbau", "Eins")
    token = as_user(client, "anna")
    form = {"csrf_token": token, "name": "abbau", "team": "Betrieb", "items": "Zwei"}
    answer = client.post("/tasks/templates/checklists/new", data=form)
    assert answer.status_code == 400
    assert "Bitte korrigieren" in answer.text
    # Anderes Sachgebiet: derselbe Name geht.
    answer = client.post(
        "/tasks/templates/checklists/new", data={**form, "team": "Netz"}, follow_redirects=False
    )
    assert answer.status_code == 303
    # Eine Aufgabenvorlage darf heißen wie eine Checklisten-Vorlage.
    assert add_preset(w, "Abbau") > 0


def test_checklist_preset_needs_items_within_the_limits(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    base = {"csrf_token": token, "name": "Leer", "team": "Betrieb"}
    assert (
        client.post("/tasks/templates/checklists/new", data={**base, "items": " \n "}).status_code
        == 400
    )
    too_many = "\n".join(f"Punkt {n}" for n in range(MAX_ITEMS + 1))
    assert (
        client.post("/tasks/templates/checklists/new", data={**base, "items": too_many}).status_code
        == 400
    )
    assert (
        client.post(
            "/tasks/templates/checklists/new", data={**base, "items": "x" * 201}
        ).status_code
        == 400
    )
    assert presets_of(w).checklists() == []


def test_task_preset_form_stores_fields_and_the_linked_checklist(world) -> None:
    client, w = world
    checklist_id = add_checklist(w, "Abbau", "Eins", "Zwei")
    foreign = add_checklist(w, "Netzliste", "Drei", team="Netz")
    token = as_user(client, "anna")
    form = {
        "csrf_token": token,
        "name": "Server stilllegen",
        "team": "Betrieb",
        "title": "Server stilllegen: ",
        "description": "Bitte Checkliste abarbeiten.",
        "priority": "hoch",
        "tenants": "100, 200, 100",
        "recurrence": "",
        "due_days": "14",
        "checklist": str(checklist_id),
    }
    answer = client.post("/tasks/templates/tasks/new", data=form, follow_redirects=False)
    assert answer.status_code == 303, answer.text
    (preset,) = presets_of(w).tasks("Betrieb")
    assert (preset.title, preset.priority, preset.tenants) == (
        "Server stilllegen:",
        "hoch",
        "100, 200",
    )
    assert (preset.due_days, preset.checklist_id, preset.checklist_items) == (14, checklist_id, 2)
    # Eine Checkliste eines anderen Sachgebiets lässt sich nicht verknüpfen.
    answer = client.post(
        "/tasks/templates/tasks/new",
        data={**form, "name": "Zweite", "checklist": str(foreign)},
    )
    assert answer.status_code == 400
    # Ungültige Frist.
    answer = client.post(
        "/tasks/templates/tasks/new", data={**form, "name": "Dritte", "due_days": "-1"}
    )
    assert answer.status_code == 400
    assert len(presets_of(w).tasks()) == 1


def test_deleting_a_checklist_preset_keeps_the_task_preset(world) -> None:
    _client, w = world
    checklist_id = add_checklist(w, "Abbau", "Eins")
    preset_id = add_preset(w, "Stilllegen", title="Stilllegen", checklist_id=checklist_id)
    assert presets_of(w).checklist(checklist_id).used_by == 1
    presets_of(w).delete_checklist(checklist_id)
    preset = presets_of(w).task(preset_id)
    assert preset is not None
    assert preset.checklist_id is None


def test_new_task_from_a_preset_is_prefilled_and_gets_the_checklist(world) -> None:
    client, w = world
    checklist_id = add_checklist(w, "Abbau", "Eins", "Zwei")
    preset_id = add_preset(
        w,
        "Stilllegen",
        title="Server stilllegen",
        description="Nach Liste.",
        priority="hoch",
        tenants="100",
        due_days=7,
        checklist_id=checklist_id,
    )
    token = as_user(client, "anna")
    page = client.get(f"/tasks/new?template={preset_id}").text
    assert 'value="Server stilllegen"' in page
    assert "Nach Liste." in page
    assert f'name="template" value="{preset_id}"' in page
    assert "Checkliste „Abbau“" in page
    due = (utc_now() + timedelta(days=7)).date()
    assert (
        day(due) in page
        or day(due + timedelta(days=1)) in page
        or day(due - timedelta(days=1)) in page
    )

    answer = client.post(
        "/tasks/new",
        data=task_form(token, title="Server stilllegen", priority="hoch", template=str(preset_id)),
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    assert "msg=added_preset" in answer.headers["location"]
    task_id = int(answer.headers["location"].split("/tasks/")[1].split("?")[0])
    items = w.tasks.checklist(task_id)
    assert [(item.text, item.done) for item in items] == [("Eins", False), ("Zwei", False)]
    assert ("Aufgabe anlegen", f"#{task_id} (Betrieb), Vorlage „Stilllegen“") in audit(w)


def test_checklist_stays_behind_when_the_team_was_changed(world) -> None:
    client, w = world
    checklist_id = add_checklist(w, "Abbau", "Eins")
    preset_id = add_preset(w, "Stilllegen", title="X", checklist_id=checklist_id)
    token = as_user(client, "anna")
    answer = client.post(
        "/tasks/new",
        data=task_form(token, team="Netz", template=str(preset_id)),
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    assert "msg=added" in answer.headers["location"]
    task_id = int(answer.headers["location"].split("/tasks/")[1].split("?")[0])
    assert w.tasks.checklist(task_id) == []


def test_new_task_without_or_with_an_unknown_preset_works_as_before(world) -> None:
    client, w = world
    token = as_user(client, "anna")
    assert client.get("/tasks/new?template=999").status_code == 200
    assert client.get("/tasks/new?template=abc").status_code == 200
    answer = client.post(
        "/tasks/new", data=task_form(token, template="999"), follow_redirects=False
    )
    assert answer.status_code == 303
    answer = client.post("/tasks/new", data=task_form(token), follow_redirects=False)
    assert answer.status_code == 303
    with w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM task_checklist").fetchone()[0] == 0


def test_checklist_preset_is_inserted_into_an_existing_task(world) -> None:
    client, w = world
    preset_id = add_checklist(w, "Abbau", "Eins", "Zwei")
    foreign = add_checklist(w, "Netzliste", "Drei", team="Netz")
    task_id = add_task(w, "Server 7")
    w.tasks.add_item(task_id, "Vorhanden", now=utc_now())
    token = as_user(client, "anna")
    assert "Aus Vorlage einfügen" in client.get(f"/tasks/{task_id}").text
    answer = client.post(
        f"/tasks/{task_id}/checklist/from-template",
        data={"csrf_token": token, "preset": str(preset_id)},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "msg=preset_inserted" in answer.headers["location"]
    assert [item.text for item in w.tasks.checklist(task_id)] == ["Vorhanden", "Eins", "Zwei"]
    assert ("Aufgabe: Checkliste aus Vorlage", f"#{task_id}: „Abbau“, 2 Punkte") in audit(w)
    # Vorlage eines anderen Sachgebiets und unbekannte Nummer: nichts kommt dazu.
    for wrong in (str(foreign), "999", ""):
        answer = client.post(
            f"/tasks/{task_id}/checklist/from-template",
            data={"csrf_token": token, "preset": wrong},
            follow_redirects=False,
        )
        assert "msg=preset_missing" in answer.headers["location"], wrong
    assert len(w.tasks.checklist(task_id)) == 3


def test_insert_is_all_or_nothing_at_the_limit(world) -> None:
    client, w = world
    preset_id = add_checklist(w, "Abbau", "Eins", "Zwei")
    task_id = add_task(w, "Voll")
    for number in range(MAX_ITEMS - 1):
        w.tasks.add_item(task_id, f"Punkt {number}", now=utc_now())
    token = as_user(client, "anna")
    answer = client.post(
        f"/tasks/{task_id}/checklist/from-template",
        data={"csrf_token": token, "preset": str(preset_id)},
        follow_redirects=False,
    )
    assert "msg=preset_limit" in answer.headers["location"]
    assert len(w.tasks.checklist(task_id)) == MAX_ITEMS - 1


def test_task_is_stored_as_preset_without_people_and_dates(world) -> None:
    client, w = world
    task_id = add_task(
        w,
        "Quartalsabschluss",
        description="Wie immer.",
        priority="hoch",
        tenants="100",
        assignee_id=w.ids["anna"],
        due_on=(utc_now() + timedelta(days=10)).date(),
    )
    w.tasks.add_item(task_id, "Zahlen prüfen", now=utc_now())
    w.tasks.add_item(task_id, "Bericht senden", now=utc_now())
    token = as_user(client, "anna")
    page = client.get(f"/tasks/{task_id}/template")
    assert page.status_code == 200
    assert "Nicht übernommen" in page.text
    answer = client.post(
        f"/tasks/{task_id}/template",
        data={"csrf_token": token, "name": "Quartal"},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    (preset,) = presets_of(w).tasks("Betrieb")
    assert (preset.name, preset.title, preset.description) == (
        "Quartal",
        "Quartalsabschluss",
        "Wie immer.",
    )
    assert (preset.priority, preset.tenants) == ("hoch", "100")
    assert preset.due_days in (9, 10, 11)
    (checklist,) = presets_of(w).checklists("Betrieb")
    assert checklist.name == "Quartal"
    assert checklist.items == ("Zahlen prüfen", "Bericht senden")
    assert preset.checklist_id == checklist.id
    # Derselbe Name noch einmal: abgelehnt, nichts doppelt.
    answer = client.post(
        f"/tasks/{task_id}/template", data={"csrf_token": token, "name": "quartal"}
    )
    assert answer.status_code == 400
    assert len(presets_of(w).tasks()) == 1
    assert len(presets_of(w).checklists()) == 1


def test_checklist_of_a_task_is_stored_as_preset(world) -> None:
    client, w = world
    task_id = add_task(w, "Server 7")
    token = as_user(client, "anna")
    # Ohne Punkte gibt es nichts zu speichern.
    assert "keine Punkte" in client.get(f"/tasks/{task_id}/checklist/template").text
    answer = client.post(
        f"/tasks/{task_id}/checklist/template", data={"csrf_token": token, "name": "Leer"}
    )
    assert answer.status_code == 400
    w.tasks.add_item(task_id, "Eins", now=utc_now())
    answer = client.post(
        f"/tasks/{task_id}/checklist/template",
        data={"csrf_token": token, "name": "Aus Aufgabe"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    (checklist,) = presets_of(w).checklists("Betrieb")
    assert (checklist.name, checklist.items) == ("Aus Aufgabe", ("Eins",))
    assert presets_of(w).tasks() == []


def test_presets_follow_the_team_restriction(world) -> None:
    client, w = world
    betrieb = add_checklist(w, "Betriebsliste", "Eins")
    preset_betrieb = add_preset(w, "Betriebsvorlage", title="B")
    add_preset(w, "Netzvorlage", team="Netz", title="N")
    # carla: Benutzer, auf Netz eingeschränkt.
    token = as_user(client, "carla")
    page = client.get("/tasks/templates").text
    assert "Netzvorlage" in page
    assert "Betriebsvorlage" not in page
    assert "Betriebsliste" not in page
    assert client.get(f"/tasks/templates/tasks/{preset_betrieb}/edit").status_code == 404
    assert client.get(f"/tasks/templates/checklists/{betrieb}/edit").status_code == 404
    answer = client.post(
        f"/tasks/templates/checklists/{betrieb}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 404
    answer = client.post(
        "/tasks/templates/checklists/new",
        data={"csrf_token": token, "name": "Fremd", "team": "Betrieb", "items": "x"},
        follow_redirects=False,
    )
    assert answer.status_code in (400, 403)
    assert "Betriebsvorlage" not in client.get("/tasks/new").text
    assert len(presets_of(w).checklists()) == 1


def test_viewer_sees_presets_but_may_not_change_them(world) -> None:
    client, w = world
    preset_id = add_checklist(w, "Betriebsliste", "Eins")
    task_id = add_task(w, "Meine", assignee_id=w.ids["bert"])
    token = as_user(client, "bert")
    page = client.get("/tasks/templates")
    assert page.status_code == 200
    assert "Betriebsliste" in page.text
    assert "/tasks/templates/checklists/new" not in page.text
    assert client.get("/tasks/templates/checklists/new").status_code == 403
    for path, data in (
        ("/tasks/templates/checklists/new", {"name": "X", "team": "Betrieb", "items": "x"}),
        (f"/tasks/templates/checklists/{preset_id}/delete", {}),
        (f"/tasks/{task_id}/checklist/from-template", {"preset": str(preset_id)}),
        (f"/tasks/{task_id}/template", {"name": "X"}),
        (f"/tasks/{task_id}/checklist/template", {"name": "X"}),
    ):
        answer = client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
        assert answer.status_code == 403, path
    assert len(presets_of(w).checklists()) == 1
    assert w.tasks.checklist(task_id) == []

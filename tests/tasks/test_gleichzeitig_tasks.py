"""Gleichzeitiges Bearbeiten: Aufgabe, Punkt der Checkliste und die Vorlagen."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now

from ..conftest import base_env, make_client
from ..formulare import conflicting_saves, page_form
from .helpers import ANNA, World, add_helper, add_task, as_user, build_world, let_admin_in
from .test_vorlagen import add_checklist, add_preset, audit, presets_of


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        built = build_world(settings)
        let_admin_in(built)
        yield client, built


def _count(w: World, action: str) -> int:
    return [entry[0] for entry in audit(w)].count(action)


def test_task_is_not_overwritten_and_the_next_save_keeps_both(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug", assignee_id=int(ANNA))
    as_user(client, "anna")
    url = f"/tasks/{task_id}/edit"
    page = conflicting_saves(client, url, ("due_on", "1.3.2027"), ("title", "Umzug Halle"))
    assert "Fällig am" in page
    assert "01.03.2027" in page
    assert w.tasks.get(task_id).title == "Umzug"
    assert _count(w, "Aufgabe bearbeiten") == 1
    again = page_form(page, "title")
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    task = w.tasks.get(task_id)
    assert (task.title, task.due_on) == ("Umzug Halle", date(2027, 3, 1))


def test_an_old_task_form_does_not_reset_what_the_buttons_changed(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug", assignee_id=int(ANNA))
    token = as_user(client, "anna")
    url = f"/tasks/{task_id}/edit"
    old = {**page_form(client.get(url).text, "title"), "title": "Umzug Halle"}
    admin = str(w.ids["admin"])
    for path, data in (
        ("status", {"status": "wartet", "waiting_for": "Lieferung"}),
        ("assign", {"assignee": admin}),
        ("contributors", {"user": str(w.ids["bert"])}),
    ):
        answer = client.post(
            f"/tasks/{task_id}/{path}", data={"csrf_token": token, **data}, follow_redirects=False
        )
        assert answer.status_code == 303, path

    refused = client.post(url, data=old)
    assert refused.status_code == 409
    # Namen statt Nummern; anna wirkt mit, seit admin verantwortlich ist.
    for shown in ("Wartet", "Lieferung", ">admin<", ">anna, bert<"):
        assert shown in refused.text, shown
    assert f'name="contributors" value="{ANNA}" checked' in refused.text
    assert f'name="contributors" value="{w.ids["bert"]}" checked' in refused.text
    task = w.tasks.get(task_id)
    assert (task.title, task.status, task.assignee_id) == ("Umzug", "wartet", int(admin))

    again = {
        **page_form(refused.text, "title"),
        "contributors": [ANNA, str(w.ids["bert"])],
    }
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    task = w.tasks.get(task_id)
    assert (task.title, task.status, task.waiting_for) == ("Umzug Halle", "wartet", "Lieferung")
    assert task.assignee_id == int(admin)
    assert set(task.contributor_ids) == {int(ANNA), w.ids["bert"]}


def test_own_contributors_stay_ticked_when_both_changed_them(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug", assignee_id=int(ANNA))
    as_user(client, "anna")
    url = f"/tasks/{task_id}/edit"
    old = page_form(client.get(url).text, "title")
    add_helper(w, task_id, "bert")
    admin, bert = str(w.ids["admin"]), str(w.ids["bert"])
    refused = client.post(url, data={**old, "contributors": [admin]})
    assert refused.status_code == 409
    assert f'name="contributors" value="{admin}" checked' in refused.text
    assert f'name="contributors" value="{bert}" checked' not in refused.text
    assert 'gespeichert ist: <span class="stored-value">bert</span>' in refused.text


def test_an_input_error_keeps_the_state_of_the_first_visit(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug", assignee_id=int(ANNA))
    as_user(client, "anna")
    url = f"/tasks/{task_id}/edit"
    first = page_form(client.get(url).text, "title")
    other = {**first, "tenants": "Mandant A"}
    assert client.post(url, data=other, follow_redirects=False).status_code == 303
    wrong = client.post(url, data={**first, "title": ""})
    assert wrong.status_code == 400
    again = page_form(wrong.text, "title")
    assert again["form_seen"] == first["form_seen"]
    assert client.post(url, data={**again, "title": "Neu"}).status_code == 409
    assert w.tasks.get(task_id).tenants == "Mandant A"


def test_checklist_item_shows_the_stored_text_instead_of_overwriting(world) -> None:
    client, w = world
    task_id = add_task(w, "Umzug", assignee_id=int(ANNA))
    w.tasks.add_item(task_id, "Kabel", now=utc_now())
    (item,) = w.tasks.checklist(task_id)
    as_user(client, "anna")
    page = f"/tasks/{task_id}?edit={item.id}"
    url = f"/tasks/{task_id}/checklist/{item.id}/edit"
    form = page_form(client.get(page).text, "form_seen")
    assert client.post(url, data={**form, "text": "Kabel rot"}).status_code == 200
    answer = client.post(url, data={**form, "text": "Kabel blau"}, follow_redirects=False)
    assert answer.headers["location"] == f"{page}&msg=item_changed"
    assert w.tasks.checklist(task_id)[0].text == "Kabel rot"
    assert _count(w, "Aufgabe: Punkt ändern") == 1
    shown = client.get(answer.headers["location"]).text
    assert "Nicht gespeichert: Der Punkt wurde inzwischen geändert." in shown
    again = page_form(shown, "form_seen")
    assert again["text"] == "Kabel rot"
    client.post(url, data={**again, "text": "Kabel blau"})
    assert w.tasks.checklist(task_id)[0].text == "Kabel blau"


def test_task_preset(world) -> None:
    client, w = world
    checklist = add_checklist(w, "Abbau", "Eins")
    preset = add_preset(w, "Server", title="Alt")
    as_user(client, "anna")
    url = f"/tasks/templates/tasks/{preset}/edit"
    page = conflicting_saves(client, url, ("checklist", str(checklist)), ("title", "Neu"))
    assert '<span class="stored-value">Abbau</span>' in page
    assert presets_of(w).task(preset).title == "Alt"
    assert _count(w, "Aufgabenvorlage ändern") == 1
    again = page_form(page, "title")
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    stored = presets_of(w).task(preset)
    assert (stored.title, stored.checklist_id) == ("Neu", checklist)


def test_checklist_preset(world) -> None:
    client, w = world
    preset = add_checklist(w, "Abbau", "Eins")
    as_user(client, "anna")
    url = f"/tasks/templates/checklists/{preset}/edit"
    page = conflicting_saves(client, url, ("items", "Eins\r\nZwei"), ("name", "Rückbau"))
    assert presets_of(w).checklist(preset).name == "Abbau"
    assert _count(w, "Checklisten-Vorlage ändern") == 1
    again = page_form(page, "items")
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    stored = presets_of(w).checklist(preset)
    assert (stored.name, stored.items) == ("Rückbau", ("Eins", "Zwei"))

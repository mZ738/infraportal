"""Seit 3.47.0: Rollen und Sachgebiete in der Anwendung Aufgaben.

„Nur-Lesen“ darf an Aufgaben, die ihm zugewiesen sind, Status ändern, abhaken, kommentieren und
eigene Kommentare löschen (Ausnahme im AccessGuard); alles andere bleibt „Benutzer“.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.web.common import assignee_post

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, task_form


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def test_assignee_paths_are_exactly_these() -> None:
    for path in (
        "/tasks/1/status",
        "/tasks/1/progress",
        "/tasks/12/checklist/3/toggle",
        "/tasks/12/comments",
        "/tasks/12/comments/4/delete",
    ):
        assert assignee_post(path), path
    for path in (
        "/tasks/new",
        "/tasks/1/edit",
        "/tasks/1/delete",
        "/tasks/1/assign",
        "/tasks/1/contributors",
        "/tasks/1/contributors/2/remove",
        "/tasks/1/progress/x",
        "/tasks/1/checklist",
        "/tasks/1/checklist/3/delete",
        "/tasks/1/checklist/3/edit",
        "/tasks/1/checklist/3/move",
        "/tasks/1/status/x",
        "/tasks/x/status",
        "/licenses/1/status",
        "/tasks/1/comments/",
    ):
        assert not assignee_post(path), path


def test_viewer_on_own_task_may_change_status_tick_and_comment(world) -> None:
    client, w = world
    task_id = add_task(w, "Meine", assignee_id=w.ids["bert"])
    w.tasks.add_item(task_id, "Punkt", now=utc_now())
    item = w.tasks.checklist(task_id)[0]
    token = as_user(client, "bert")
    answer = client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "status": "erledigt", "back": "/tasks/"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    answer = client.post(
        f"/tasks/{task_id}/checklist/{item.id}/toggle",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    answer = client.post(
        f"/tasks/{task_id}/comments",
        data={"csrf_token": token, "text": "Fertig"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    comment = w.tasks.comments(task_id)[0]
    answer = client.post(
        f"/tasks/{task_id}/comments/{comment.id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.is_done
    assert w.tasks.checklist(task_id)[0].done
    assert w.tasks.comments(task_id) == []
    page = client.get(f"/tasks/{task_id}").text
    assert "Status speichern" in page
    assert "Kommentieren" in page
    assert "Bearbeiten</a>" not in page
    assert "Zuweisen</button>" not in page


def test_viewer_on_foreign_task_is_refused(world) -> None:
    client, w = world
    task_id = add_task(w, "Fremd", assignee_id=w.ids["anna"])
    w.tasks.add_item(task_id, "Punkt", now=utc_now())
    item = w.tasks.checklist(task_id)[0]
    w.tasks.add_comment(task_id, author_id=w.ids["bert"], author_name="bert", text="alt",
                        now=utc_now())  # fmt: skip
    comment = w.tasks.comments(task_id)[0]
    token = as_user(client, "bert")
    for path, data in (
        (f"/tasks/{task_id}/status", {"status": "erledigt"}),
        (f"/tasks/{task_id}/checklist/{item.id}/toggle", {}),
        (f"/tasks/{task_id}/comments", {"text": "Hallo"}),
        (f"/tasks/{task_id}/comments/{comment.id}/delete", {}),
    ):
        assert client.post(path, data={"csrf_token": token, **data}).status_code == 403, path
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.status == "offen"
    assert len(w.tasks.comments(task_id)) == 1
    page = client.get(f"/tasks/{task_id}").text
    assert "Status speichern" not in page
    assert "Kommentieren" not in page


def test_viewer_may_not_create_edit_assign_or_delete(world) -> None:
    client, w = world
    task_id = add_task(w, "Meine", assignee_id=w.ids["bert"])
    w.tasks.add_item(task_id, "Punkt", now=utc_now())
    item = w.tasks.checklist(task_id)[0]
    token = as_user(client, "bert")
    for path in ("/tasks/new", f"/tasks/{task_id}/edit", f"/tasks/{task_id}/delete"):
        assert client.get(path).status_code == 403, path
    for path, data in (
        ("/tasks/new", task_form(token)),
        (f"/tasks/{task_id}/edit", task_form(token)),
        (f"/tasks/{task_id}/delete", {"csrf_token": token}),
        (f"/tasks/{task_id}/assign", {"csrf_token": token, "assignee": str(w.ids["bert"])}),
        (f"/tasks/{task_id}/contributors", {"csrf_token": token, "user": str(w.ids["anna"])}),
        (f"/tasks/{task_id}/contributors/{w.ids['anna']}/remove", {"csrf_token": token}),
        (f"/tasks/{task_id}/checklist", {"csrf_token": token, "text": "Neu"}),
        (f"/tasks/{task_id}/checklist/{item.id}/move", {"csrf_token": token, "direction": "up"}),
        (f"/tasks/{task_id}/checklist/{item.id}/delete", {"csrf_token": token}),
        (f"/tasks/{task_id}/checklist/{item.id}/edit", {"csrf_token": token, "text": "Neu"}),
    ):
        assert client.post(path, data=data).status_code == 403, path
    assert w.tasks.get(task_id) is not None
    assert len(w.tasks.checklist(task_id)) == 1
    assert "Aufgabe anlegen" not in client.get("/tasks/").text


def test_user_may_do_everything_on_any_task(world) -> None:
    client, w = world
    task_id = add_task(w, "Fremd", assignee_id=w.ids["bert"])
    w.tasks.add_item(task_id, "Punkt", now=utc_now())
    item = w.tasks.checklist(task_id)[0]
    token = as_user(client, "anna")
    for path, data in (
        (f"/tasks/{task_id}/status", {"status": "wartet", "waiting_for": "Freigabe"}),
        (f"/tasks/{task_id}/checklist/{item.id}/toggle", {}),
        (f"/tasks/{task_id}/comments", {"text": "Hallo"}),
        (f"/tasks/{task_id}/checklist", {"text": "Zwei"}),
        (f"/tasks/{task_id}/assign", {"assignee": str(w.ids["anna"])}),
    ):
        answer = client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
        assert answer.status_code == 303, path
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.status, task.waiting_for, task.assignee_id) == (
        "wartet",
        "Freigabe",
        w.ids["anna"],
    )


def test_restricted_user_sees_and_assigns_only_in_own_team(world) -> None:
    client, w = world
    own = add_task(w, "Im Netz", team="Netz", assignee_id=w.ids["carla"])
    foreign = add_task(w, "Im Betrieb", team="Betrieb")
    token = as_user(client, "carla")
    assert client.get(f"/tasks/{foreign}").status_code == 404
    assert client.get(f"/tasks/{own}").status_code == 200
    board = client.get("/tasks/board").text
    assert "Im Netz" in board
    assert "Im Betrieb" not in board
    assert '<option value="Betrieb"' not in board
    assert client.get("/tasks/board?team=Betrieb").text.count("Im Betrieb") == 0
    form = client.get("/tasks/new?team=Netz").text
    assert f'name="assignee" value="{w.ids["bert"]}"' not in form
    assert f'name="assignee" value="{w.ids["carla"]}"' in form
    assert f'name="assignee" value="{w.ids["anna"]}"' in form
    answer = client.post("/tasks/new", data=task_form(token, team="Betrieb"))
    assert answer.status_code == 400
    assert "Nur eigene Sachgebiete" in answer.text
    status = client.post(
        f"/tasks/{foreign}/status", data={"csrf_token": token, "status": "erledigt"}
    )
    assert status.status_code == 404
    edit = client.post(f"/tasks/{own}/edit", data=task_form(token, team="Betrieb"))
    assert edit.status_code == 400
    task = w.tasks.get(foreign)
    assert task is not None
    assert task.status == "offen"

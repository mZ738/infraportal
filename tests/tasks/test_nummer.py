"""Seit 4.2.0: Die Nummer der Aufgabe steht in der Oberfläche, nicht nur in der Adresse."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import to_db_timestamp, utc_now

from ..conftest import base_env, make_client
from .helpers import World, add_helper, add_task, as_user, build_world


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def number(task_id: int) -> str:
    """Sichtbar „#12“, für Bildschirmleser „Nummer 12“."""
    return (
        f'<span class="task-no"><span class="visually-hidden">Nummer {task_id}</span>'
        f'<span aria-hidden="true">#{task_id}</span></span>'
    )


def test_number_follows_the_title_in_every_view(world) -> None:
    client, w = world
    today = utc_now().date()
    dated = add_task(w, "Mit Datum", assignee_id=w.ids["anna"], due_on=today)
    undated = add_task(w, "Ohne Datum", assignee_id=w.ids["anna"])
    shared = add_task(w, "Mitwirken", assignee_id=w.ids["bert"])
    add_helper(w, shared, "anna")
    as_user(client, "anna")
    for path, ids in (
        ("/tasks/", (dated, undated, shared)),
        ("/tasks/?view=kanban", (dated, undated, shared)),
        ("/tasks/board?team=Betrieb", (dated, undated, shared)),
        ("/tasks/board?team=Betrieb&view=kanban", (dated, undated, shared)),
        ("/tasks/timeline?team=Betrieb", (dated, undated, shared)),
        (f"/tasks/calendar?team=Betrieb&day={today.isoformat()}", (dated, undated, shared)),
        (f"/tasks/{dated}", (dated,)),
        (f"/tasks/{dated}/delete", (dated,)),
    ):
        page = client.get(path)
        assert page.status_code == 200, path
        for task_id in ids:
            assert number(task_id) in page.text, (path, task_id)
    heading = client.get(f"/tasks/{dated}").text
    assert f"<h1>Mit Datum {number(dated)}</h1>" in heading


def test_archive_shows_the_number(world) -> None:
    client, w = world
    old = add_task(w, "Lange erledigt", assignee_id=w.ids["anna"], status="erledigt")
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET done_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now() - timedelta(days=15)), old),
        )
    as_user(client, "anna")
    assert f"Lange erledigt</a> {number(old)}" in client.get("/tasks/archive").text


def test_number_is_display_only_and_references_keep_their_syntax(world) -> None:
    client, w = world
    target = add_task(w, "Ziel", assignee_id=w.ids["anna"])
    source = add_task(
        w,
        f"Folgt aus #tasks/{target}",
        assignee_id=w.ids["anna"],
        description=f"Nur Text: #{target}",
    )
    as_user(client, "anna")
    page = client.get(f"/tasks/{source}").text
    heading = page[page.index("<h1>") : page.index("</h1>")]
    # Der Verweis wird zum Link mit dem Namen, die eigene Nummer bleibt Text dahinter.
    assert f'href="/tasks/{target}"' in heading
    assert "Ziel</a>" in heading
    assert heading.endswith(number(source))
    assert f"Nur Text: #{target}</div>" in page

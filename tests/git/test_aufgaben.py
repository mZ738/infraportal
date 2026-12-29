"""Seit 3.56.0: Git und Aufgaben - Reiter „Aufgaben“, Verweise ``#git/…`` und ``#12`` als Link."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.git.repository import GitRepository
from infraportal.git.web.refs import split
from infraportal.tasklinks import Ref

from ..conftest import base_env, make_client, only_apps
from ..tasks.helpers import add_task, as_user, build_world
from ..tasks.test_verweise import world  # noqa: F401 - Fixture

NAME = "betrieb-skripte"


def _repo(client: TestClient, token: str, comment: str) -> None:
    data = {"csrf_token": token, "team": "Betrieb", "name": NAME, "description": ""}
    assert client.post("/git/new", data=data, follow_redirects=False).status_code == 303
    files = [("files", ("a.ps1", b"1\n", "application/octet-stream"))]
    data = {"csrf_token": token, "comment": comment, "folder": "", "expected": ""}
    answer = client.post(f"/git/r/{NAME}/upload", data=data, files=files, follow_redirects=False)
    assert answer.status_code == 303


def test_kurze_verweise_im_text() -> None:
    parts = split("Fix #12, siehe #systems/3; nicht a#4, #5x oder https://x/#6")
    refs = [piece[1] for piece in parts if not isinstance(piece, str)]
    assert refs == [Ref("tasks", 12), Ref("systems", 3)]


def test_reiter_aufgaben_und_links(world) -> None:  # noqa: F811
    client, w, _ = world
    token = as_user(client, "anna")
    _repo(client, token, "Platte tauschen erledigt")
    repos = GitRepository(w.database)
    found = repos.by_name(NAME)
    assert found is not None
    task = add_task(w, "Skript prüfen", description=f"in #git/{found.id}")
    netz = add_task(w, "Im Netz", team="Netz")

    page = client.get(f"/git/r/{NAME}/tasks")
    assert page.status_code == 200
    assert f'<a href="/tasks/{task}">Skript prüfen</a>' in page.text
    assert f'href="/tasks/new?ref=git/{found.id}"' in page.text
    assert f'href="/git/r/{NAME}/tasks"' in client.get(f"/git/r/{NAME}/").text
    assert NAME in client.get(f"/tasks/{task}").text

    # #12 in Kommentaren zu Ständen und in Merge Requests: Link, wenn sichtbar.
    upload = [("files", ("b.ps1", b"2\n", "application/octet-stream"))]
    head = repos.by_name(NAME)
    assert head is not None
    data = {"csrf_token": token, "comment": f"Fix #{task} und #{netz} und #999", "folder": ""}
    data["expected"] = head.head
    client.post(f"/git/r/{NAME}/upload", data=data, files=upload, follow_redirects=False)
    head = repos.by_name(NAME)
    assert head is not None
    page = client.get(f"/git/r/{NAME}/commit/{head.head}").text
    assert f'<a class="task-ref" href="/tasks/{task}"' in page
    assert f'<a class="task-ref" href="/tasks/{netz}"' in page
    assert "#999" in page
    assert 'href="/tasks/999"' not in page
    repos.create_mr(
        found.id, "feature", "Neu", f"Behebt #{task}, siehe `#{task}`", "anna", utc_now()
    )
    page = client.get(f"/git/r/{NAME}/merge_requests/1").text
    assert f'<a href="/tasks/{task}" class="task-ref"' in page
    assert f"<code>#{task}</code>" in page

    # fritz liest Aufgaben, darf Git aber nicht öffnen.
    as_user(client, "fritz")
    assert client.get(f"/git/r/{NAME}/tasks").status_code in (403, 404)


def test_ohne_aufgaben_kein_reiter(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), **only_apps("git")})
    with make_client(settings) as client:
        w = build_world(settings)
        w.users.set_app_role("anna", "git", "user")
        token = as_user(client, "anna")
        _repo(client, token, "Fix #1")
        assert f'href="/git/r/{NAME}/tasks"' not in client.get(f"/git/r/{NAME}/").text
        assert client.get(f"/git/r/{NAME}/tasks").status_code == 404

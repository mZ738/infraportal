"""Seit 3.56.0: Git: schlanke Merge Requests (anlegen, kommentieren, mergen, schließen)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.git.repository import MR_CLOSED, MR_MERGED, MR_OPEN

from ..conftest import name_person
from .test_seiten import World, as_user, create, upload, world  # noqa: F401 - Fixture


def _ref(w: World, name: str, sha: str) -> None:
    from dulwich.objects import ObjectID
    from dulwich.refs import Ref

    with w.store.open(w.repo_id("skripte")) as repo:
        repo.refs[Ref(b"refs/heads/" + name.encode())] = ObjectID(sha.encode("ascii"))


def _setup(client: TestClient, w: World, token: str, *, same_file: bool) -> tuple[str, str]:
    """main und feature/neu gehen vom selben Stand aus; liefert (main, feature)."""
    assert create(client, token).status_code == 303
    upload(client, w, token, {"a.ps1": b"1\n", "b.ps1": b"1\n"}, "Team A")
    base = w.head("skripte")
    upload(client, w, token, {"b.ps1": b"vom Branch\n"}, "Auf dem Branch")
    feature = w.head("skripte")
    _ref(w, "feature/neu", feature)
    _ref(w, "main", base)
    changed = "b.ps1" if same_file else "a.ps1"
    upload(client, w, token, {changed: b"auf main\n"}, "Auf main")
    return w.head("skripte"), feature


def _new(client: TestClient, token: str, source: str = "feature/neu", title: str = "Neu"):
    data = {"csrf_token": token, "source": source, "title": title, "description": "**fett**"}
    return client.post("/git/r/skripte/merge_requests/new", data=data, follow_redirects=False)


def test_anlegen_kommentieren_mergen(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    main, feature = _setup(client, w, token, same_file=False)
    form = client.get("/git/r/skripte/merge_requests/new?source=feature%2Fneu")
    assert form.status_code == 200
    assert 'value="Auf dem Branch"' in form.text
    answer = _new(client, token)
    assert answer.headers["location"] == "/git/r/skripte/merge_requests/1?msg=mr-created"
    assert (
        _new(client, token).headers["location"] == "/git/r/skripte/merge_requests/1?msg=mr-exists"
    )
    branches = client.get("/git/r/skripte/branches").text
    assert 'href="/git/r/skripte/merge_requests/1">Merge Request !1</a>' in branches
    listing = client.get("/git/r/skripte/merge_requests").text
    assert "/git/r/skripte/merge_requests/1" in listing
    assert 'class="git-tab-count"><span class="visually-hidden">offen: </span>1' in listing
    page = client.get("/git/r/skripte/merge_requests/1").text
    assert "Bereit zum Mergen" in page
    assert "<strong>fett</strong>" in page
    assert f'name="expected" value="{main}"' in page
    assert "Auf dem Branch" in client.get("/git/r/skripte/merge_requests/1?tab=commits").text
    assert "vom Branch" in client.get("/git/r/skripte/merge_requests/1?tab=changes").text

    data = {"csrf_token": token, "body": "Sieht gut aus"}
    said = client.post("/git/r/skripte/merge_requests/1/comment", data=data, follow_redirects=False)
    assert said.status_code == 303
    assert "Sieht gut aus" in client.get("/git/r/skripte/merge_requests/1").text

    stale = {"csrf_token": token, "expected": feature}
    late = client.post("/git/r/skripte/merge_requests/1/merge", data=stale, follow_redirects=False)
    assert late.headers["location"].endswith("msg=conflict")
    data = {"csrf_token": token, "expected": main}
    done = client.post("/git/r/skripte/merge_requests/1/merge", data=data, follow_redirects=False)
    assert done.headers["location"].endswith("msg=mr-merged")
    repo_id = w.repo_id("skripte")
    mr = w.repos.mr(repo_id, 1)
    assert mr is not None
    assert (mr.state, mr.closed_by, mr.source_head) == (MR_MERGED, "anna", feature)
    shown = name_person(w.repos._db.path, "anna", "Albers, Anna")
    page = client.get("/git/r/skripte/merge_requests/1").text
    assert f"angelegt von {shown}" in page
    assert f"<strong>Gemergt</strong> von {shown}" in page
    assert f'<p class="git-box-head small"><strong>{shown}</strong>' in page
    assert mr.merge_commit == w.head("skripte")
    assert w.store.read(repo_id, ("a.ps1",)).data == b"auf main\n"
    assert w.store.read(repo_id, ("b.ps1",)).data == b"vom Branch\n"
    assert w.repos.pushes(repo_id)[0].new == mr.merge_commit
    page = client.get("/git/r/skripte/merge_requests/1").text
    assert "Gemergt" in page
    assert "vom Branch" in client.get("/git/r/skripte/merge_requests/1?tab=changes").text
    assert "Auf dem Branch" in client.get("/git/r/skripte/merge_requests/1?tab=commits").text
    assert w.repos.mr_counts(repo_id) == {MR_OPEN: 0, MR_MERGED: 1, MR_CLOSED: 0}
    with w.database.connect() as conn:
        actions = {row["action"] for row in conn.execute("SELECT action FROM audit_log")}
    assert {"Git: Merge Request anlegen", "Git: Merge Request mergen"} <= actions


def test_konflikt_schliessen_und_wieder_oeffnen(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    main, _ = _setup(client, w, token, same_file=True)
    _new(client, token)
    page = client.get("/git/r/skripte/merge_requests/1").text
    assert "Nicht im Portal mergebar" in page
    assert "git merge origin/main" in page
    assert 'action="/git/r/skripte/merge_requests/1/merge"' not in page
    data = {"csrf_token": token, "expected": main}
    tried = client.post("/git/r/skripte/merge_requests/1/merge", data=data, follow_redirects=False)
    assert tried.headers["location"].endswith("msg=mr-conflict")
    assert w.head("skripte") == main
    data = {"csrf_token": token}
    closed = client.post("/git/r/skripte/merge_requests/1/close", data=data, follow_redirects=False)
    assert closed.headers["location"].endswith("msg=mr-closed")
    assert "Geschlossen" in client.get("/git/r/skripte/merge_requests?state=closed").text
    again = client.post("/git/r/skripte/merge_requests/1/close", data=data, follow_redirects=False)
    assert again.headers["location"].endswith("msg=mr-not-open")
    back = client.post("/git/r/skripte/merge_requests/1/reopen", data=data, follow_redirects=False)
    assert back.headers["location"].endswith("msg=mr-reopened")
    mr = w.repos.mr(w.repo_id("skripte"), 1)
    assert mr is not None
    assert (mr.state, mr.closed_by) == (MR_OPEN, "")


def test_eingaben_und_rechte(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    _setup(client, w, token, same_file=False)
    assert _new(client, token, source="main").status_code == 400
    assert _new(client, token, source="fehlt").status_code == 400
    assert _new(client, token, title="  ").status_code == 400
    assert _new(client, token).status_code == 303
    empty = {"csrf_token": token, "body": "   "}
    said = client.post(
        "/git/r/skripte/merge_requests/1/comment", data=empty, follow_redirects=False
    )
    assert said.headers["location"].endswith("msg=mr-empty")
    assert client.get("/git/r/skripte/merge_requests/9").status_code == 404

    viewer = as_user(client, "bert")
    page = client.get("/git/r/skripte/merge_requests/1")
    assert page.status_code == 200
    assert "Kommentieren" not in page.text
    assert 'merge_requests/1/merge"' not in page.text
    assert client.get("/git/r/skripte/merge_requests/new").status_code == 403
    for action in ("comment", "merge", "close"):
        data = {"csrf_token": viewer, "body": "x", "expected": w.head("skripte")}
        answer = client.post(f"/git/r/skripte/merge_requests/1/{action}", data=data)
        assert answer.status_code == 403
    as_user(client, "carla")
    assert client.get("/git/r/skripte/merge_requests").status_code == 404

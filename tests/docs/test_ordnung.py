"""Seit 3.52.0: Schlagwörter, Archiv, Vorlagen je Ordner, Ordner anlegen und „Dokumente, die
hierauf verweisen“ in den anderen Anwendungen."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from infraportal.db import utc_now
from infraportal.docs.repository import DocRepository, FolderSettings, clean_tags
from infraportal.docs.web import app as docs_app
from infraportal.repository import ROLE_ADMIN, Repository
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository

from .test_dokumente import DOC, OTHER, World, as_user
from .test_dokumente import world as world

PLAN_PATH = "Betrieb/Notfall/Wiederanlauf.md"


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def number_of(client: TestClient, w: World, path: str = PLAN_PATH) -> int:
    client.get("/docs/")
    doc = DocRepository(w.database).by_path(path)
    assert doc is not None
    return doc.id


# --- Schlagwörter ---------------------------------------------------------------------------


def test_clean_tags_trims_and_drops_duplicates() -> None:
    assert clean_tags(" Notfall , notfall;  #USV  ,, Strom  aus ") == (
        "Notfall",
        "USV",
        "Strom aus",
    )
    assert len(clean_tags(",".join(f"t{i}" for i in range(30)))) == 10
    assert clean_tags("x" * 80) == ("x" * 30,)


def test_tags_connect_documents_across_folders(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    plan = number_of(client, w)
    firewall = number_of(client, w, "Netz/Firewall.md")
    for number, tags in ((plan, "Notfall, Übung"), (firewall, "notfall")):
        answer = client.post(
            f"/docs/tags/{number}", data={"csrf_token": token, "tags": tags}, follow_redirects=False
        )
        assert answer.status_code == 303
    page = client.get(DOC)
    assert 'href="/docs/list?tag=Notfall"' in page.text
    assert "%C3%9Cbung" in page.text
    listing = client.get("/docs/list", params={"tag": "NOTFALL"})
    assert ">Wiederanlauf</a>" in listing.text
    assert ">Firewall</a>" in listing.text
    assert "style=" not in listing.text
    cloud = client.get("/docs/list").text
    assert 'otfall <span class="muted">2</span>' in cloud
    # bert sieht nur Betrieb: Das Dokument aus Netz zählt für ihn nicht.
    as_user(client, "bert")
    restricted = client.get("/docs/list", params={"tag": "Notfall"}).text
    assert ">Wiederanlauf</a>" in restricted
    assert "Firewall" not in restricted
    assert 'otfall <span class="muted">1</span>' in restricted


def test_tags_and_archive_need_the_write_role_and_the_team(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    as_user(client, "anna")
    plan = number_of(client, w)
    token = as_user(client, "bert")
    assert "Archivieren" not in client.get(DOC).text
    for url, data in (
        (f"/docs/tags/{plan}", {"tags": "x"}),
        (f"/docs/archive/{plan}", {"on": "1"}),
    ):
        assert client.post(url, data={"csrf_token": token, **data}).status_code == 403
    token = as_user(client, "carla")
    for url, data in (
        (f"/docs/tags/{plan}", {"tags": "x"}),
        (f"/docs/archive/{plan}", {"on": "1"}),
    ):
        assert client.post(url, data={"csrf_token": token, **data}).status_code == 404
    doc = DocRepository(w.database).get(plan)
    assert doc is not None
    assert (doc.tags, doc.archived_at) == ((), None)


# --- Archiv ---------------------------------------------------------------------------------


def test_an_archived_document_leaves_tree_lists_and_search(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    plan = number_of(client, w)
    assert "Wiederanlauf" in client.get("/search", params={"q": "Wiederanlauf"}).text
    answer = client.post(
        f"/docs/archive/{plan}", data={"csrf_token": token, "on": "1"}, follow_redirects=False
    )
    assert answer.status_code == 303

    folder = client.get("/docs/view/Betrieb/Notfall").text
    assert "Wiederanlauf" not in folder
    assert "1 archiviertes Dokument" in folder
    assert "Stromlaufplan.pdf" in folder
    assert ">Wiederanlauf</a>" not in client.get("/docs/").text
    assert "/docs/" + str(plan) not in client.get("/search", params={"q": "Wiederanlauf"}).text
    archive = client.get("/docs/list", params={"archived": "1"}).text
    assert ">Wiederanlauf</a>" in archive
    # Die Datei bleibt; über Adresse und Nummer bleibt das Dokument erreichbar, mit Hinweis.
    assert (w.root / "Betrieb" / "Notfall" / "Wiederanlauf.md").is_file()
    page = client.get(DOC)
    assert page.status_code == 200
    assert "archiviert" in page.text
    assert "Aus dem Archiv holen" in page.text
    assert client.get(f"/docs/{plan}", follow_redirects=False).status_code == 307

    client.post(f"/docs/archive/{plan}", data={"csrf_token": token, "on": "0"})
    assert "Wiederanlauf" in client.get("/docs/view/Betrieb/Notfall").text
    assert ">Wiederanlauf</a>" not in client.get("/docs/list", params={"archived": "1"}).text


# --- Ordner und Vorlagen --------------------------------------------------------------------


def test_folder_can_be_created_inside_a_team(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    data = {"csrf_token": token, "parent": "Betrieb/Notfall", "name": "  Übungen  2027 "}
    answer = client.post("/docs/folder", data=data, follow_redirects=False)
    assert answer.status_code == 303
    assert (w.root / "Betrieb" / "Notfall" / "Übungen 2027").is_dir()
    for bad in ("a/b", "..", "_Versionen", "Übungen 2027", ""):
        answer = client.post("/docs/folder", data={**data, "name": bad}, follow_redirects=False)
        assert answer.headers["location"].endswith("msg=folder-bad"), bad
    assert sorted(p.name for p in (w.root / "Betrieb" / "Notfall").iterdir() if p.is_dir()) == [
        "Übungen 2027"
    ]
    # Fremdes Sachgebiet und Nur-Lesen.
    token = as_user(client, "carla")
    assert client.post("/docs/folder", data={**data, "csrf_token": token}).status_code == 404
    token = as_user(client, "bert")
    assert client.post("/docs/folder", data={**data, "csrf_token": token}).status_code == 403


def templates(w: World) -> None:
    folder = w.root / "Betrieb" / "_Vorlagen"
    folder.mkdir()
    (folder / "Anleitung.md").write_bytes(
        b"# {{Titel}}\n\nStand {{Datum}}, angelegt von {{Benutzer}}.\n\n## Schritte\n"
    )
    (folder / "Protokoll.md").write_bytes(b"# Protokoll\n\n## Teilnehmer\n")
    (w.root / "Netz" / "_Vorlagen").mkdir()
    (w.root / "Netz" / "_Vorlagen" / "Regel.md").write_bytes(b"# Regel\n")


def test_a_new_document_starts_from_the_chosen_template(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    templates(w)
    token = as_user(client, "anna")
    form = client.get("/docs/new", params={"in": "Betrieb/Notfall"}).text
    assert '<option value="Betrieb/_Vorlagen/Anleitung.md">Betrieb: Anleitung</option>' in form
    assert "Netz: Regel" in form
    data = {
        "csrf_token": token,
        "folder": "Betrieb/Notfall",
        "name": "USV tauschen",
        "template": "Betrieb/_Vorlagen/Anleitung.md",
    }
    assert client.post("/docs/new", data=data, follow_redirects=False).status_code == 303
    text = w.store.read(("Betrieb", "Notfall", "USV tauschen.md")).text
    assert text.startswith("# USV tauschen\n\nStand ")
    assert "angelegt von anna." in text
    assert "{{" not in text
    # Eine Vorlage eines anderen Sachgebiets geht nicht.
    answer = client.post(
        "/docs/new", data={**data, "name": "Fremd", "template": "Netz/_Vorlagen/Regel.md"}
    )
    assert answer.status_code == 422
    assert "gehört nicht zum Sachgebiet" in answer.text
    assert not (w.root / "Betrieb" / "Notfall" / "Fremd.md").exists()
    # Vorlagen bekommen keine Nummer und stehen nicht unter „Zuletzt geändert“.
    client.get("/docs/")
    docs = DocRepository(w.database)
    assert docs.by_path("Betrieb/_Vorlagen/Anleitung.md") is None
    assert docs.by_path("Betrieb/Notfall/USV tauschen.md") is not None


def test_the_folder_default_applies_to_folders_below(world: tuple[TestClient, World]) -> None:
    client, w = world
    templates(w)
    (w.root / "Betrieb" / "Notfall" / "Tief").mkdir()
    Repository(w.database).set_teams(
        "anna", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",)
    )
    token = as_user(client, "anna")
    page = client.get("/docs/view/Betrieb/Notfall").text
    assert "Einstellungen des Ordners" in page
    data = {
        "csrf_token": token,
        "path": "Betrieb/Notfall",
        "template": "Betrieb/_Vorlagen/Protokoll.md",
    }
    assert client.post("/docs/settings", data=data, follow_redirects=False).status_code == 303
    assert (
        "Neue Dokumente beginnen hier mit der Vorlage"
        in client.get("/docs/view/Betrieb/Notfall/Tief").text
    )
    new = {"csrf_token": token, "folder": "Betrieb/Notfall/Tief", "name": "Montag", "template": ""}
    assert client.post("/docs/new", data=new, follow_redirects=False).status_code == 303
    assert w.store.read(("Betrieb", "Notfall", "Tief", "Montag.md")).text.startswith("# Protokoll")
    # „Ohne Vorlage“ schlägt die Vorgabe.
    client.post("/docs/new", data={**new, "name": "Dienstag", "template": "-"})
    assert w.store.read(("Betrieb", "Notfall", "Tief", "Dienstag.md")).text == "# Dienstag\n"
    # Zurück auf „wie darüber“: Die Zeile verschwindet.
    client.post("/docs/settings", data={**data, "template": ""})
    docs = DocRepository(w.database)
    assert docs.folder_settings(("Betrieb", "Notfall", "Tief")) == FolderSettings()
    # Fremde Vorlage und unbekannter Ordner.
    assert (
        client.post(
            "/docs/settings", data={**data, "template": "Netz/_Vorlagen/Regel.md"}
        ).status_code
        == 422
    )
    assert client.post("/docs/settings", data={**data, "path": "Betrieb/Fehlt"}).status_code == 404


def test_only_the_lead_changes_folder_settings(world: tuple[TestClient, World]) -> None:
    client, w = world
    templates(w)
    token = as_user(client, "anna")
    assert "Einstellungen des Ordners" not in client.get("/docs/view/Betrieb/Notfall").text
    data = {"csrf_token": token, "path": "Betrieb/Notfall", "template": ""}
    assert client.post("/docs/settings", data=data).status_code == 403
    users = Repository(w.database)
    users.record_login(users.create_user("dora", OTHER, ROLE_ADMIN))
    token = as_user(client, "dora")
    assert "Einstellungen des Ordners" in client.get("/docs/view/Betrieb/Notfall").text
    assert (
        client.post(
            "/docs/settings", data={**data, "csrf_token": token}, follow_redirects=False
        ).status_code
        == 303
    )


# --- Verweise aus Dokumenten in den anderen Anwendungen -------------------------------------


def test_a_task_lists_the_documents_that_refer_to_it(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    with w.database.connect() as conn:
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    task = TaskRepository(w.database).create(
        TaskInput(title="USV prüfen", team="Betrieb", assignee_id=anna),
        actor="admin",
        now=utc_now(),
    )
    assert "Dokumente, die hierauf verweisen" not in client.get(f"/tasks/{task}").text
    (w.root / "Betrieb" / "Notfall" / "Wartung.md").write_bytes(f"Siehe #tasks/{task}.\n".encode())
    (w.root / "Netz" / "Plan.md").write_bytes(f"Auch #tasks/{task}.\n".encode())
    client.get("/docs/")
    page = client.get(f"/tasks/{task}").text
    assert "Dokumente, die hierauf verweisen" in page
    assert ">Wartung</a>" in page
    assert ">Plan</a>" in page
    # bert ist auf Betrieb eingeschränkt: Das Dokument aus Netz zeigt ihm die Aufgabe nicht.
    as_user(client, "bert")
    limited = client.get(f"/tasks/{task}").text
    assert ">Wartung</a>" in limited
    assert ">Plan</a>" not in limited


# --- Ordnerbaum ------------------------------------------------------------------------------


def test_the_tree_is_folded_except_the_way_to_the_page(world: tuple[TestClient, World]) -> None:
    """Seit 3.61.0: Ordner mit Inhalt sind <details>; offen ist nur der Weg zur gezeigten Seite.
    Der Link steht neben dem Schalter, nicht in <summary>."""
    client, w = world
    (w.root / "Betrieb" / "Notfall" / "Übungen").mkdir()
    (w.root / "Betrieb" / "Notfall" / "Übungen" / "Plan.md").write_bytes(b"# Plan\n")
    (w.root / "Betrieb" / "Leer").mkdir()
    as_user(client, "anna")

    def tree(path: str) -> str:
        page = client.get(path).text
        start = page.index('<nav class="card docs-tree"')
        return page[start : page.index("</nav>", start)]

    team = tree("/docs/view/Betrieb")
    assert team.count("<details>") == 2
    assert "<details open>" not in team
    assert "<summary><a" not in team
    assert '<span class="visually-hidden">Inhalt von Notfall</span>' in team
    assert 'class="tree-dir tree-empty" href="/docs/view/Betrieb/Leer"' in team
    # Auf der Seite eines Ordners ist er selbst offen, der darunter nicht.
    folder = tree("/docs/view/Betrieb/Notfall")
    assert folder.count("<details open>") == 1
    assert folder.count("<details>") == 1
    # Am Dokument ist der ganze Weg offen.
    doc = tree("/docs/view/Betrieb/Notfall/%C3%9Cbungen/Plan.md")
    assert doc.count("<details open>") == 2
    assert "<details>" not in doc
    # Ein Ordner, dessen Name nur so anfängt wie der gezeigte, bleibt zu.
    (w.root / "Betrieb" / "Not").mkdir()
    (w.root / "Betrieb" / "Not" / "A.md").write_bytes(b"a\n")
    assert tree("/docs/view/Betrieb/Notfall").count("<details open>") == 1

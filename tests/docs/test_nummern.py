"""Seit 3.52.0: feste Nummer je Dokument, Abgleich mit der Freigabe, Verweise in beide
Richtungen, „zuletzt geändert“ und der Änderungskommentar."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.db import _MIGRATIONS, Database, _split_statements, utc_now
from infraportal.docs.repository import DocRepository, is_document
from infraportal.docs.store import Entry, Store
from infraportal.docs.web import app as docs_app
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository

from .test_dokumente import DOC, EDIT, PARTS, World, as_user, save
from .test_dokumente import world as world

PLAN_PATH = "Betrieb/Notfall/Wiederanlauf.md"


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


@pytest.fixture
def repo(tmp_path: Path) -> tuple[DocRepository, Store, Path]:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    root = tmp_path / "doku"
    (root / "Betrieb" / "Alt").mkdir(parents=True)
    (root / "Betrieb" / "Neu").mkdir()
    return DocRepository(database), Store(str(root)), root


def sync(docs: DocRepository, store: Store, team: str = "Betrieb"):
    def parts(entry: Entry) -> tuple[str, ...]:
        return tuple(entry.rel.split("/"))

    return docs.sync(
        team,
        store.files(team, is_document),
        lambda entry: store.file_digest(parts(entry)),
        lambda entry: store.read(parts(entry)).text,
        utc_now(),
    )


# --- Migration ------------------------------------------------------------------------------


def test_migration_76_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:75]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 75")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, created_at, updated_at)"
            " VALUES ('Prüfen', 'Betrieb', ?, ?)",
            (stamp, stamp),
        )

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 76
    with database.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        assert conn.execute("SELECT title FROM tasks").fetchall()[0][0] == "Prüfen"
        assert conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0] == 0
        anna = conn.execute("SELECT id FROM users").fetchone()[0]
        conn.execute(
            "INSERT INTO docs (team, path, title, owner_id, created_at, updated_at)"
            " VALUES ('Betrieb', 'Betrieb/a.md', 'a', ?, ?, ?)",
            (anna, stamp, stamp),
        )
        conn.execute("INSERT INTO doc_links VALUES (1, 'tasks', 1)")
        conn.execute(
            "INSERT INTO doc_versions (doc_id, name, created_at) VALUES (1, 'v0001', ?)", (stamp,)
        )
        conn.execute(
            "INSERT INTO doc_changes (doc_id, author, author_id, text, created_at)"
            " VALUES (1, 'anna', ?, 'neu', ?)",
            (anna, stamp),
        )
        conn.execute(
            "INSERT INTO doc_feedback (doc_id, author, text, created_at)"
            " VALUES (1, 'anna', 'x', ?)",
            (stamp,),
        )
        conn.execute("INSERT INTO doc_votes VALUES (1, ?, 1, ?)", (anna, stamp))
        conn.execute("INSERT INTO doc_watchers VALUES (1, ?, ?, ?)", (anna, stamp, stamp))
        conn.execute(
            "INSERT INTO doc_folders (team, path, review_months, updated_at)"
            " VALUES ('Betrieb', 'Betrieb/Alt', 6, ?)",
            (stamp,),
        )
        # Benutzer weg: Das Dokument bleibt, ohne zuständige Person.
        conn.execute("DELETE FROM users WHERE id = ?", (anna,))
        assert conn.execute("SELECT owner_id, status FROM docs").fetchone()[:] == (
            None,
            "ungeprueft",
        )
        # Stimme und Beobachten gehen mit dem Benutzer, der Antrag bleibt ohne ihn.
        assert conn.execute("SELECT COUNT(*) FROM doc_votes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM doc_watchers").fetchone()[0] == 0
        assert conn.execute("SELECT author_id, status FROM doc_changes").fetchone()[:] == (
            None,
            "offen",
        )
        conn.execute("DELETE FROM docs")
        for table in ("doc_changes", "doc_feedback"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0  # noqa: S608
        assert conn.execute("SELECT COUNT(*) FROM doc_links").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM doc_versions").fetchone()[0] == 0
    assert "docs" in teamscope.TEAM_TABLES


# --- Abgleich -------------------------------------------------------------------------------


def test_sync_numbers_documents_and_ignores_other_files(repo) -> None:
    docs, store, root = repo
    (root / "Betrieb" / "Alt" / "Plan.md").write_bytes(b"# Plan\n")
    (root / "Betrieb" / "Alt" / "Liste.docx").write_bytes(b"docx")
    (root / "Betrieb" / "Alt" / "Foto.png").write_bytes(b"png")

    result = sync(docs, store)
    assert (result.added, result.moved, result.changed, result.missing) == (2, 0, 0, 0)
    found = docs.of_team("Betrieb")
    assert [(d.path, d.title) for d in found] == [
        ("Betrieb/Alt/Liste.docx", "Liste.docx"),
        ("Betrieb/Alt/Plan.md", "Plan"),
    ]
    assert not found[0].assigned
    # Ein zweiter Lauf ohne Änderung liest nichts und ändert nichts.
    again = sync(docs, store)
    assert (again.added, again.moved, again.changed, again.missing) == (0, 0, 0, 0)


def test_a_moved_or_renamed_document_keeps_its_number(repo) -> None:
    docs, store, root = repo
    (root / "Betrieb" / "Alt" / "Plan.md").write_bytes(b"# Plan\n\nInhalt\n")
    sync(docs, store)
    number = docs.of_team("Betrieb")[0].id

    (root / "Betrieb" / "Alt" / "Plan.md").rename(root / "Betrieb" / "Neu" / "Ablauf.md")
    result = sync(docs, store)
    assert (result.added, result.moved, result.missing) == (0, 1, 0)
    moved = docs.get(number)
    assert moved is not None
    assert (moved.path, moved.title) == ("Betrieb/Neu/Ablauf.md", "Ablauf")
    assert docs.by_path("Betrieb/Alt/Plan.md") is None


def test_a_missing_document_keeps_its_number_until_it_returns(repo) -> None:
    docs, store, root = repo
    file = root / "Betrieb" / "Alt" / "Plan.md"
    file.write_bytes(b"# Plan\n")
    sync(docs, store)
    number = docs.of_team("Betrieb")[0].id

    file.unlink()
    assert sync(docs, store).missing == 1
    gone = docs.get(number)
    assert gone is not None
    assert gone.missing_since is not None
    assert docs.of_team("Betrieb") == []
    # Zugleich umbenannt und geändert: gilt als neues Dokument (Grenze laut Konzept).
    (root / "Betrieb" / "Neu" / "Anders.md").write_bytes(b"# Ganz anders\n")
    assert sync(docs, store).added == 1
    assert docs.of_team("Betrieb")[0].id != number
    # Dieselbe Datei wieder am alten Pfad, mit anderem Inhalt: Die Nummer lebt weiter.
    file.write_bytes(b"# Plan, neu geschrieben\n")
    sync(docs, store)
    back = docs.get(number)
    assert back is not None
    assert back.missing_since is None


def test_copies_with_the_same_content_are_not_guessed(repo) -> None:
    docs, store, root = repo
    for name in ("A.md", "B.md"):
        (root / "Betrieb" / "Alt" / name).write_bytes(b"# Vorlage\n")
    sync(docs, store)
    first = {d.path: d.id for d in docs.of_team("Betrieb")}
    for name in ("A.md", "B.md"):
        (root / "Betrieb" / "Alt" / name).unlink()
    (root / "Betrieb" / "Neu" / "C.md").write_bytes(b"# Vorlage\n")
    result = sync(docs, store)
    assert (result.added, result.moved, result.missing) == (1, 0, 2)
    assert docs.of_team("Betrieb")[0].id not in first.values()


def test_links_follow_the_text(repo) -> None:
    docs, store, root = repo
    (root / "Betrieb" / "Alt" / "Ziel.md").write_bytes(b"# Ziel\n")
    sync(docs, store)
    target = docs.of_team("Betrieb")[0].id
    source = root / "Betrieb" / "Alt" / "Quelle.md"
    source.write_bytes(f"Siehe #docs/{target} und #tasks/7\n".encode())
    sync(docs, store)
    assert [d.title for d in docs.referring("docs", target)] == ["Quelle"]
    assert [d.title for d in docs.referring("tasks", 7)] == ["Quelle"]
    source.write_bytes(b"Kein Verweis mehr, aber laenger als vorher.\n")
    sync(docs, store)
    assert docs.referring("docs", target) == []


# --- Oberfläche -----------------------------------------------------------------------------


def number_of(w: World, path: str = PLAN_PATH) -> int:
    doc = DocRepository(w.database).by_path(path)
    assert doc is not None
    return doc.id


def test_the_number_leads_to_the_document_and_survives_a_rename(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    as_user(client, "anna")
    page = client.get(DOC)
    number = number_of(w)
    assert f"#docs/{number}" in page.text
    answer = client.get(f"/docs/{number}", follow_redirects=False)
    assert answer.status_code == 307
    assert answer.headers["location"] == DOC

    (w.root / "Betrieb" / "Notfall" / "Wiederanlauf.md").rename(
        w.root / "Betrieb" / "Notfall" / "Neustart.md"
    )
    client.get("/docs/view/Betrieb")
    moved = client.get(f"/docs/{number}", follow_redirects=False)
    assert moved.headers["location"] == "/docs/view/Betrieb/Notfall/Neustart.md"
    assert client.get("/docs/999999").status_code == 404


def test_the_number_of_a_foreign_team_does_not_exist(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    client.get("/docs/")
    foreign = number_of(w, "Netz/Firewall.md")
    as_user(client, "bert")
    assert client.get(f"/docs/{foreign}", follow_redirects=False).status_code == 404
    own = number_of(w)
    assert client.get(f"/docs/{own}", follow_redirects=False).status_code == 307


def test_tasks_and_documents_show_who_refers_to_a_document(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    client.get("/docs/")
    number = number_of(w)
    with w.database.connect() as conn:
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    task = TaskRepository(w.database).create(
        TaskInput(
            title="Wiederanlauf üben",
            description=f"Nach #docs/{number} vorgehen",
            team="Betrieb",
            assignee_id=anna,
        ),
        actor="admin",
        now=utc_now(),
    )
    (w.root / "Betrieb" / "Notfall" / "Übung.md").write_bytes(
        f"Ablauf steht in #docs/{number}.\n".encode()
    )

    page = client.get(DOC)
    assert "Dokumente, die hierauf verweisen" in page.text
    assert ">Übung</a>" in page.text
    assert "Aufgaben, die hierauf verweisen" in page.text
    assert f'href="/tasks/{task}"' in page.text
    # In der Aufgabe und im anderen Dokument steht der Name des Dokuments als Link.
    assert f'href="/docs/{number}"' in client.get(f"/tasks/{task}").text
    other = client.get("/docs/view/Betrieb/Notfall/%C3%9Cbung.md")
    assert f'<a class="task-ref" href="/docs/{number}"' in other.text
    assert "Wiederanlauf</a>" in other.text
    suggestions = client.get("/refs?target=docs&q=Wieder").json()
    assert suggestions["items"][0]["token"] == f"#docs/{number}"
    assert token


def test_change_comment_shows_in_the_history(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    form = client.get(EDIT)
    assert 'name="comment"' in form.text
    data = {
        "csrf_token": token,
        "text": "neu",
        "digest": w.store.read(PARTS).digest,
        "comment": "  Schritt 3   ergänzt ",
    }
    assert client.post(EDIT, data=data, follow_redirects=False).status_code == 303
    history = client.get("/docs/history/Betrieb/Notfall/Wiederanlauf.md")
    assert "<td>Schritt 3 ergänzt</td>" in history.text
    save(client, w, token, "noch einmal")
    assert client.get("/docs/history/Betrieb/Notfall/Wiederanlauf.md").text.count("<td></td>") >= 1


def test_overview_lists_recent_changes_of_the_own_teams(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "bert")
    page = client.get("/docs/")
    assert "Zuletzt geändert" in page.text
    assert ">Wiederanlauf</a>" in page.text
    assert "Stromlaufplan.pdf</a>" in page.text
    assert "Firewall" not in page.text
    assert "Schaltschrank" not in page.text
    assert "style=" not in page.text

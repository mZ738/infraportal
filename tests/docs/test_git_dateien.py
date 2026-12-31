"""``#git/files/12``: feste Nummern der Dateien im Git, wer sie sieht und verlinkt, und was mit
einem Dokument geschieht, wenn sich eine verlinkte Datei ändert."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.docs.repository import STATUS_CHECKED, STATUS_DRAFT, STATUS_UNCHECKED
from infraportal.docs.web import app as docs_app
from infraportal.git.files import FileIndex
from infraportal.git.repository import GitRepository
from infraportal.git.store import Store as GitStore
from infraportal.repository import ROLE_USER, Repository
from infraportal.tasks.models import STATUS_DONE, Task
from infraportal.tasks.repository import TaskRepository

from ..conftest import base_env, make_client
from .test_dokumente import DOC, EDIT, OTHER, PARTS, World, as_user, save
from .test_pflege import FAR, plan, review, user_id

REPO = "betrieb-skripte"
SCRIPT = ("skripte", "backup job.ps1")
SHOWN = f"{REPO}/skripte/backup job.ps1"


@dataclass(frozen=True)
class Git:
    client: TestClient
    w: World
    store: GitStore
    repos: GitRepository
    files: FileIndex
    repo_id: int

    def commit(self, files: dict[tuple[str, ...], bytes | None]) -> None:
        """Ein neuer Stand auf main an der Oberfläche vorbei, danach der Abgleich."""
        now = utc_now()
        self.store.write(
            self.repo_id,
            list(files.items()),
            author="Anna <anna@portal.invalid>",
            message="Stand",
            now=now,
            zone_seconds=0,
            expected=self.store.head(self.repo_id),
        )
        self.files.sync(self.repo_id, now)

    def upload(self, name: str, content: bytes) -> None:
        """Über die Seite, wie im Browser: Der Abgleich der Dokumente läuft gleich mit."""
        token = as_user(self.client, "anna")
        answer = self.client.post(
            f"/git/r/{REPO}/upload",
            data={
                "csrf_token": token,
                "comment": "neu",
                "folder": "skripte",
                "expected": self.store.head(self.repo_id) or "",
            },
            files=[("files", (name, content, "application/octet-stream"))],
            follow_redirects=False,
        )
        assert answer.status_code == 303

    def number(self, parts: tuple[str, ...] = SCRIPT) -> int:
        found = self.files.number(self.repo_id, parts)
        assert found is not None
        return found

    def tasks(self, name: str = "anna") -> list[Task]:
        tasks = TaskRepository(self.w.database).for_assignee(user_id(self.w, name))
        return [task for task in tasks if "Git geändert" in task.title]


@pytest.fixture
def git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Git]:
    """anna: Dokumentation, Aufgaben und Git; dora: ohne Git; emil: mit Git, nur Netz."""
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)
    root = tmp_path / "doku"
    (root / "Betrieb" / "Notfall").mkdir(parents=True)
    (root / "Netz").mkdir()
    (root / "Betrieb" / "Notfall" / "Wiederanlauf.md").write_bytes(b"# Wiederanlauf\n")
    (root / "Netz" / "Firewall.md").write_bytes(b"# Firewall\n")
    settings = load_settings({**base_env(tmp_path), "DOCS_ROOT": str(root)})
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    for name, apps in (
        ("anna", ["docs", "tasks", "git"]),
        ("dora", ["docs", "tasks"]),
        ("emil", ["docs", "tasks", "git"]),
    ):
        users.record_login(users.create_user(name, OTHER, ROLE_USER, apps=apps))
    users.set_teams("anna", ("Betrieb", "Netz"), restricted=False)
    users.set_teams("dora", ("Betrieb",), restricted=False)
    users.set_teams("emil", ("Netz",), restricted=True)
    store = GitStore(settings.database_path.parent / "git")
    repos = GitRepository(database)
    repo_id = repos.create("Betrieb", REPO, "", "anna", utc_now())
    store.create(repo_id)
    from infraportal.docs.store import Store

    with make_client(settings) as client:
        made = Git(
            client,
            World(root, Store(str(root)), database),
            store,
            repos,
            FileIndex(database, store),
            repo_id,
        )
        made.commit({SCRIPT: b"eins\n", ("LIESMICH.md",): b"# Lies mich\n"})
        yield made


def linked(git: Git, owner: str = "anna") -> int:
    """Wiederanlauf.md verweist auf das Skript und ist geprüft; liefert die Nummer."""
    token = as_user(git.client, "anna")
    save(git.client, git.w, token, f"# Wiederanlauf\n\nSiehe #git/files/{git.number()}.\n")
    doc = plan(git.client, git.w)
    who = str(user_id(git.w, owner))
    assert review(git.client, token, doc.id, action="confirm", owner=who, until=FAR) == "confirmed"
    assert plan(git.client, git.w).status == STATUS_CHECKED
    return doc.id


# --- Nummern --------------------------------------------------------------------------------


def test_a_number_survives_a_rename_and_never_points_elsewhere(git: Git) -> None:
    number = git.number()
    git.commit({SCRIPT: None, ("alt", "sicherung.ps1"): b"eins\n"})
    assert git.number(("alt", "sicherung.ps1")) == number
    # Umbenannt und geändert zugleich ist eine neue Datei; die alte Nummer bleibt frei.
    git.commit({("alt", "sicherung.ps1"): None, ("neu.ps1",): b"zwei\n"})
    assert git.number(("neu.ps1",)) != number
    row = git.files.get(number)
    assert row is not None
    assert (row.path, row.gone) == ("alt/sicherung.ps1", True)
    # Kommt sie an ihrem Pfad zurück, gilt wieder dieselbe Nummer.
    git.commit({("alt", "sicherung.ps1"): b"drei\n"})
    assert git.number(("alt", "sicherung.ps1")) == number


def test_equal_files_are_not_guessed(git: Git) -> None:
    git.commit({("a.ps1",): b"gleich\n", ("b.ps1",): b"gleich\n"})
    old = {git.number(("a.ps1",)), git.number(("b.ps1",))}
    git.commit({("a.ps1",): None, ("b.ps1",): None, ("c.ps1",): b"gleich\n"})
    assert git.number(("c.ps1",)) not in old


def test_the_start_reads_repositories_that_were_never_listed(git: Git) -> None:
    with git.w.database.transaction() as conn:
        conn.execute("DELETE FROM git_files")
        conn.execute("UPDATE git_repos SET files_head = ''")
    assert git.files.sync_all(utc_now()) == (True, [])
    assert git.number() > 0
    assert git.files.sync_all(utc_now()) == (False, [])


# --- Sehen und verlinken --------------------------------------------------------------------


def test_the_fixed_address_leads_to_the_file_or_its_history(git: Git) -> None:
    number = git.number()
    as_user(git.client, "anna")
    answer = git.client.get(f"/git/files/{number}", follow_redirects=False)
    assert answer.headers["location"] == f"/git/r/{REPO}/blob/skripte/backup%20job.ps1"
    page = git.client.get(f"/git/files/{number}").text
    assert f"#git/files/{number}" in page
    git.commit({SCRIPT: None})
    gone = git.client.get(f"/git/files/{number}")
    assert gone.status_code == 200
    assert "gibt es auf main nicht mehr" in gone.text
    assert git.client.get("/git/files/99999").status_code == 404


def test_only_who_may_open_the_file_sees_its_name(git: Git) -> None:
    number = git.number()
    linked(git)
    link = f'href="/git/files/{number}"'
    page = git.client.get(DOC).text
    assert link in page
    assert SHOWN in page
    found = git.client.get("/refs", params={"target": "git/files", "q": "backup"}).json()
    assert [item["token"] for item in found["items"]] == [f"#git/files/{number}"]

    as_user(git.client, "dora")  # sieht das Dokument, darf Git nicht öffnen
    page = git.client.get(DOC).text
    assert f"#git/files/{number}" in page
    assert link not in page
    assert "backup job" not in page
    assert git.client.get("/refs", params={"target": "git/files", "q": "b"}).status_code == 404
    assert git.client.get(f"/git/files/{number}").status_code == 403

    as_user(git.client, "emil")  # darf Git öffnen, aber nicht dieses Sachgebiet
    found = git.client.get("/refs", params={"target": "git/files", "q": "backup"}).json()
    assert found["items"] == []
    assert git.client.get(f"/git/files/{number}").status_code == 404


def test_only_who_may_open_the_file_can_link_it(git: Git) -> None:
    number = git.number()
    token = as_user(git.client, "dora")
    text = f"# Wiederanlauf\n\n#git/files/{number}\n"
    data = {"csrf_token": token, "text": text, "digest": git.w.store.read(PARTS).digest}
    refused = git.client.post(EDIT, data=data)
    assert refused.status_code == 422
    assert "verweist nur, wer sie öffnen darf" in refused.text
    assert text.strip() in refused.text  # der Text geht nicht verloren
    assert "backup job" not in refused.text
    assert "#git" not in git.w.store.read(PARTS).text

    # Steht der Verweis schon da, darf dora das Dokument weiter bearbeiten.
    save(git.client, git.w, as_user(git.client, "anna"), text)
    save(git.client, git.w, as_user(git.client, "dora"), text + "\nErgänzt.\n")
    # Eine Nummer, die es nicht gibt, klingt gleich, auch für anna.
    token = as_user(git.client, "anna")
    data = {"csrf_token": token, "text": "#git/files/99999", "digest": "x"}
    assert git.client.post(EDIT, data=data).status_code == 422


# --- Änderung im Git ------------------------------------------------------------------------


def test_a_changed_file_unchecks_the_document_and_makes_one_task(git: Git) -> None:
    doc_id = linked(git)
    number = git.number()
    git.upload("andere.ps1", b"egal\n")
    assert plan(git.client, git.w).status == STATUS_CHECKED
    assert git.tasks() == []

    git.upload(SCRIPT[-1], b"zwei\n")
    assert plan(git.client, git.w).status == STATUS_UNCHECKED
    (task,) = git.tasks()
    assert task.title == "Dokument prüfen, Git geändert: Wiederanlauf"
    assert f"#docs/{doc_id}" in task.description
    assert f"#git/files/{number}" in task.description
    assert "backup job" not in task.description
    assert task.team == "Betrieb"
    assert task.due_on is not None
    assert abs(task.due_on - date.today() - timedelta(days=14)) <= timedelta(days=1)
    assert "Im Git geändert seit der letzten Prüfung" in git.client.get(DOC).text

    # Noch eine Änderung, solange die Aufgabe offen ist: keine zweite.
    git.upload(SCRIPT[-1], b"drei\n")
    assert len(git.tasks()) == 1

    token = as_user(git.client, "anna")
    who = str(user_id(git.w, "anna"))
    assert review(git.client, token, doc_id, action="confirm", owner=who, until=FAR) == "confirmed"
    done = TaskRepository(git.w.database).get(task.id)
    assert done is not None
    assert done.is_done
    assert plan(git.client, git.w).status == STATUS_CHECKED
    assert "Im Git geändert seit" not in git.client.get(DOC).text

    git.upload(SCRIPT[-1], b"vier\n")
    assert len([t for t in git.tasks() if not t.is_done]) == 1


def test_a_task_closed_without_confirming_returns_with_the_next_change(git: Git) -> None:
    linked(git)
    git.upload(SCRIPT[-1], b"zwei\n")
    tasks = TaskRepository(git.w.database)
    (task,) = git.tasks()
    tasks.set_status(task, STATUS_DONE, "", actor="anna", now=utc_now())
    git.upload("andere.ps1", b"egal\n")
    assert len([t for t in git.tasks() if not t.is_done]) == 0
    git.upload(SCRIPT[-1], b"drei\n")
    assert len([t for t in git.tasks() if not t.is_done]) == 1


def test_a_new_owner_gets_the_task(git: Git) -> None:
    doc_id = linked(git)
    git.upload(SCRIPT[-1], b"zwei\n")
    token = as_user(git.client, "anna")
    dora = str(user_id(git.w, "dora"))
    assert review(git.client, token, doc_id, action="save", owner=dora, until=FAR) == "review"
    assert git.tasks("anna") == []  # erledigt
    (task,) = git.tasks("dora")
    # dora darf Git nicht öffnen: Ihre Aufgabe nennt die Datei nur als Nummer.
    as_user(git.client, "dora")
    page = git.client.get(f"/tasks/{task.id}").text
    assert f"#git/files/{git.number()}" in page
    assert "backup job" not in page


def test_a_deleted_file_counts_and_stands_in_the_care_list(git: Git) -> None:
    linked(git)
    number = git.number()
    git.commit({SCRIPT: None})
    git.upload("andere.ps1", b"egal\n")
    assert plan(git.client, git.w).status == STATUS_UNCHECKED
    assert len(git.tasks()) == 1
    assert f"#git/files/{number}" in git.client.get("/docs/care").text
    assert "(gelöscht)" in git.client.get(DOC).text


def test_a_removed_repository_counts_as_a_change(git: Git) -> None:
    linked(git)
    git.repos.remove(git.repo_id)
    other = git.repos.create("Netz", "anderes", "", "anna", utc_now())
    git.store.create(other)
    token = as_user(git.client, "anna")
    git.client.post(
        "/git/r/anderes/upload",
        data={"csrf_token": token, "comment": "neu", "folder": "", "expected": ""},
        files=[("files", ("x.ps1", b"x\n", "application/octet-stream"))],
        follow_redirects=False,
    )
    assert plan(git.client, git.w).status == STATUS_UNCHECKED


def test_a_rename_without_a_change_leaves_the_document_checked(git: Git) -> None:
    linked(git)
    git.commit({SCRIPT: None, ("neu.ps1",): b"eins\n"})
    git.upload("andere.ps1", b"egal\n")
    assert plan(git.client, git.w).status == STATUS_CHECKED
    assert git.tasks() == []


def test_a_draft_stays_a_draft_but_gets_the_task(git: Git) -> None:
    doc_id = linked(git)
    token = as_user(git.client, "anna")
    who = str(user_id(git.w, "anna"))
    review(git.client, token, doc_id, action="save", owner=who, until=FAR, status=STATUS_DRAFT)
    git.upload(SCRIPT[-1], b"zwei\n")
    assert plan(git.client, git.w).status == STATUS_DRAFT
    assert len(git.tasks()) == 1


def test_a_restricted_user_can_sync_a_document_with_a_foreign_file(git: Git) -> None:
    """emil sieht das Repository nicht; der Abgleich seines Ordners darf daran nicht scheitern."""
    number = git.number()
    path = git.w.root / "Netz" / "Firewall.md"
    path.write_bytes(f"# Firewall\n\n#git/files/{number}\n".encode())
    as_user(git.client, "emil")
    page = git.client.get("/docs/view/Netz/Firewall.md")
    assert page.status_code == 200
    assert "backup job" not in page.text
    # Für ihn ist die Datei nicht „weg“, nur unsichtbar.
    assert f"#git/files/{number}" not in git.client.get("/docs/care").text
    with teamscope.unrestricted(), git.w.database.connect() as conn:
        rows = conn.execute("SELECT file_id, blob <> '' FROM doc_code_refs").fetchall()
    assert [tuple(row) for row in rows] == [(number, 1)]

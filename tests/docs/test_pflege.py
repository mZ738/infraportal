"""Seit 3.52.0 (Stufe B): Prüfung mit zuständiger Person und „geprüft bis“, Aufgabe dazu,
Pflegeliste, Änderungsanträge, gemeldete Fehler, „hilfreich?“ und Beobachten."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.docs import notify
from infraportal.docs.repository import (
    STATUS_CHECKED,
    STATUS_DRAFT,
    STATUS_UNCHECKED,
    Doc,
    DocRepository,
    FolderSettings,
    add_months,
)
from infraportal.docs.review import ReviewService, ReviewTask
from infraportal.docs.web import app as docs_app
from infraportal.docs.workflow import CHANGE_ACCEPTED, CHANGE_REJECTED, WorkflowRepository
from infraportal.followups import MISSING_DAYS, Followups, Gone
from infraportal.repository import ROLE_USER, Repository
from infraportal.tasks.repository import TaskRepository
from infraportal.web.doc_bridge import DocTaskBridge

from ..conftest import base_env, name_person
from .test_dokumente import DOC, EDIT, OTHER, PARTS, World, as_user
from .test_dokumente import world as world

PLAN_PATH = "Betrieb/Notfall/Wiederanlauf.md"
FAR = (date.today() + timedelta(days=200)).isoformat()
FAR_GERMAN = date.fromisoformat(FAR).strftime("%d.%m.%Y")
NEAR = (date.today() + timedelta(days=9)).isoformat()


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def user_id(w: World, name: str) -> int:
    with w.database.connect() as conn:
        return conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]


def plan(client: TestClient, w: World, path: str = PLAN_PATH) -> Doc:
    client.get("/docs/")
    doc = DocRepository(w.database).by_path(path)
    assert doc is not None
    return doc


def review(client: TestClient, token: str, number: int, **data: str) -> str:
    answer = client.post(
        f"/docs/review/{number}", data={"csrf_token": token, **data}, follow_redirects=False
    )
    assert answer.status_code == 303, answer.status_code
    return answer.headers["location"].rpartition("msg=")[2]


# --- Rechnen --------------------------------------------------------------------------------


def test_add_months_keeps_the_day_or_takes_the_last_of_the_month() -> None:
    assert add_months(date(2026, 12, 9), 12) == date(2027, 12, 9)
    assert add_months(date(2026, 12, 9), 1) == date(2027, 1, 9)
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)


# --- Prüfung --------------------------------------------------------------------------------


def test_existing_files_wait_in_the_list_until_someone_is_assigned(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    doc = plan(client, w)
    page = client.get(DOC).text
    assert "noch niemand" in page
    assert "kein Datum" in page
    care = client.get("/docs/care").text
    assert "Noch zuzuordnen" in care
    assert ">Wiederanlauf</a>" in care
    assert "Stromlaufplan.pdf</a>" in care
    assert "Schaltschrank" not in care  # Bilder brauchen keine Prüfung
    assert "3 noch zuzuordnen" in client.get("/docs/").text

    anna = str(user_id(w, "anna"))
    # Ohne Person, mit vergangenem Datum, mit einer Person aus einem anderen Sachgebiet: nichts.
    assert review(client, token, doc.id, action="save", owner="", until=FAR) == "review-bad"
    assert review(client, token, doc.id, action="save", owner=anna, until="2020-01-01") == (
        "review-bad"
    )
    carla = str(user_id(w, "carla"))
    assert review(client, token, doc.id, action="save", owner=carla, until=FAR) == "review-bad"
    assert not plan(client, w).assigned

    assert review(client, token, doc.id, action="save", owner=anna, until=FAR) == "review"
    saved = plan(client, w)
    assert (saved.owner_name, saved.review_until, saved.status) == (
        "anna",
        date.fromisoformat(FAR),
        STATUS_UNCHECKED,
    )
    assert ">Wiederanlauf</a>" not in client.get("/docs/care").text.split("Prüfung überfällig")[0]
    assert "style=" not in client.get("/docs/care").text


def test_confirming_marks_the_document_checked_until_it_changes(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    doc = plan(client, w)
    anna = str(user_id(w, "anna"))
    assert (
        review(client, token, doc.id, action="confirm", owner=anna, until=FAR_GERMAN) == "confirmed"
    )
    checked = plan(client, w)
    assert (checked.status, checked.reviewed_by) == (STATUS_CHECKED, "anna")
    assert "geprüft</span>" in client.get(DOC).text
    assert "geprüft</span>" in client.get("/docs/view/Betrieb/Notfall").text

    (w.root / "Betrieb" / "Notfall" / "Wiederanlauf.md").write_bytes(b"# Ganz neu geschrieben\n")
    changed = plan(client, w)
    assert changed.status == STATUS_UNCHECKED
    assert changed.reviewed_at is not None
    assert "seither geändert" in client.get(DOC).text
    # „in Arbeit“ lässt sich setzen, „geprüft“ nur über die Bestätigung.
    assert review(
        client, token, doc.id, action="save", owner=anna, until=FAR, status="entwurf"
    ) == ("review")
    assert plan(client, w).status == STATUS_DRAFT
    review(client, token, doc.id, action="save", owner=anna, until=FAR, status="geprueft")
    assert plan(client, w).status == STATUS_DRAFT


def test_review_needs_the_write_role_and_the_team(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    doc = plan(client, w)
    anna = str(user_id(w, "anna"))
    token = as_user(client, "bert")
    assert "Prüfen oder ändern" not in client.get(DOC).text
    data = {"csrf_token": token, "action": "save", "owner": anna, "until": FAR}
    assert client.post(f"/docs/review/{doc.id}", data=data).status_code == 403
    assert client.post("/docs/assign", data={**data, "team": "Betrieb"}).status_code == 403
    token = as_user(client, "carla")
    assert client.post(
        f"/docs/review/{doc.id}", data={**data, "csrf_token": token}
    ).status_code == (404)
    assert ">Wiederanlauf</a>" not in client.get("/docs/care").text
    assert (
        client.post(
            "/docs/assign",
            data={**data, "csrf_token": token, "team": "Betrieb", "doc": str(doc.id)},
        ).status_code
        == 404
    )


def test_the_owner_gets_a_task_two_weeks_before_the_date(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    doc = plan(client, w)
    anna = user_id(w, "anna")
    tasks = TaskRepository(w.database)
    # Weit weg: noch keine Aufgabe.
    review(client, token, doc.id, action="save", owner=str(anna), until=FAR)
    assert tasks.for_assignee(anna) == []
    # In neun Tagen: Die Aufgabe entsteht sofort, fällig am Datum.
    review(client, token, doc.id, action="save", owner=str(anna), until=NEAR)
    made = tasks.for_assignee(anna)
    assert len(made) == 1
    task = made[0]
    assert task.title == "Dokument prüfen: Wiederanlauf"
    assert task.due_on == date.fromisoformat(NEAR)
    assert task.start_on == date.fromisoformat(NEAR) - timedelta(days=14)
    assert (task.team, f"#docs/{doc.id}" in task.description) == ("Betrieb", True)
    assert plan(client, w).review_task_id == task.id
    assert f'href="/docs/{doc.id}"' in client.get(f"/tasks/{task.id}").text
    # Dasselbe noch einmal speichern legt keine zweite an.
    review(client, token, doc.id, action="save", owner=str(anna), until=NEAR)
    assert len(tasks.for_assignee(anna)) == 1

    # Bestätigen mit neuem Datum erledigt die Aufgabe; die nächste entsteht erst wieder vorher.
    assert review(client, token, doc.id, action="confirm", owner=str(anna), until=FAR) == (
        "confirmed"
    )
    done = tasks.get(task.id)
    assert done is not None
    assert done.is_done
    after = plan(client, w)
    assert (after.review_task_id, after.review_until) == (None, date.fromisoformat(FAR))
    assert [t for t in tasks.for_assignee(anna) if not t.is_done] == []


def test_many_documents_are_assigned_at_once(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    doc = plan(client, w)
    pdf = plan(client, w, "Betrieb/Notfall/Stromlaufplan.pdf")
    foreign = plan(client, w, "Netz/Firewall.md")
    page = client.get("/docs/care", params={"team": "Betrieb"}).text
    assert f'name="doc" value="{doc.id}"' in page
    assert "Gewählte zuordnen" in page
    # Auswahl und Knopf bleiben als Leiste sichtbar; der Hinweis steht darüber.
    bar = page.index('<div class="care-assign form-bar bar-line">')
    assert page.index("Das ordnet nur zu.") < bar < page.index("Gewählte zuordnen")
    # Bis 720 px einzeilig: Beschriftungen nur für Screenreader, der Knopf zeigt den kurzen Text.
    assert '<label for="field-owner"><span class="bar-label">Zuständige Person</span>' in page
    assert '<option value="">Person wählen</option>' in page
    until = '<label for="field-until" class="care-until"><span class="bar-label">Geprüft bis</span>'
    assert until in page
    assert (
        '<span class="bar-label">Gewählte zuordnen</span>'
        '<span class="bar-short" aria-hidden="true">Zuordnen</span></button>'
    ) in page
    data = {
        "csrf_token": token,
        "team": "Betrieb",
        "owner": str(user_id(w, "anna")),
        "until": FAR,
        "doc": [str(doc.id), str(pdf.id), str(foreign.id)],
    }
    answer = client.post("/docs/assign", data=data, follow_redirects=False)
    assert answer.headers["location"].endswith("msg=assigned")
    assert plan(client, w).assigned
    assert plan(client, w, "Betrieb/Notfall/Stromlaufplan.pdf").assigned
    # Ein Dokument eines anderen Sachgebiets in derselben Anfrage bleibt, wie es ist.
    assert not plan(client, w, "Netz/Firewall.md").assigned
    assert (
        client.post("/docs/assign", data={**data, "doc": []}, follow_redirects=False)
        .headers["location"]
        .endswith("msg=review-bad")
    )


def test_a_new_document_belongs_to_its_author(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    DocRepository(w.database).set_folder(
        ("Betrieb", "Notfall"), FolderSettings(review_months=6), "admin", utc_now()
    )
    data = {"csrf_token": token, "folder": "Betrieb/Notfall", "name": "Neu", "template": ""}
    assert client.post("/docs/new", data=data, follow_redirects=False).status_code == 303
    made = plan(client, w, "Betrieb/Notfall/Neu.md")
    assert (made.owner_name, made.status) == ("anna", STATUS_DRAFT)
    assert made.review_until is not None
    assert 175 <= (made.review_until - date.today()).days <= 190
    assert "in Arbeit</span>" in client.get("/docs/view/Betrieb/Notfall/Neu.md").text


def test_review_service_reminds_once_and_works_without_tasks(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    stamp = "2026-12-01T00:00:00Z"
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        for name in ("a", "b", "c"):
            conn.execute(
                "INSERT INTO docs (team, path, title, created_at, updated_at)"
                " VALUES ('Betrieb', ?, ?, ?, ?)",
                (f"Betrieb/{name}.md", name, stamp, stamp),
            )
    docs = DocRepository(database)
    today = date(2026, 12, 9)

    class Bridge:
        def __init__(self) -> None:
            self.made: list[ReviewTask] = []
            self.finished: list[int] = []

        def create(self, wanted: ReviewTask) -> int:
            self.made.append(wanted)
            return 100 + len(self.made)

        def finish(self, task_id: int, by: str) -> None:
            self.finished.append(task_id)

    bridge = Bridge()
    service = ReviewService(docs, bridge)
    now = utc_now()
    service.assign([1], 1, today + timedelta(days=14), by="anna", today=today, now=now)
    service.assign([2], 1, today + timedelta(days=15), by="anna", today=today, now=now)
    assert [(t.doc_id, t.start_on) for t in bridge.made] == [(1, today)]
    assert service.remind(today) == 0
    # Am nächsten Tag ist auch das zweite fällig; das dritte hat niemanden und bekommt nie eine.
    assert service.remind(today + timedelta(days=1)) == 1
    assert [t.doc_id for t in bridge.made] == [1, 2]
    assert [d.title for d in docs.unassigned()] == ["c"]
    # Ein neues Datum löst die alte Aufgabe ab.
    service.assign([1], 1, today + timedelta(days=300), by="anna", today=today, now=now)
    assert bridge.finished == [101]
    first = docs.get(1)
    assert first is not None
    assert first.review_task_id is None
    assert [d.title for d in docs.due(today + timedelta(days=30), after=today)] == ["b"]

    without = ReviewService(docs, None)
    assert not without.with_tasks
    assert without.remind(today + timedelta(days=400)) == 0
    assert without.proposal(("Betrieb",), today) == date(2027, 12, 9)


def _owned_docs(tmp_path: Path, *names: str) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    stamp = "2026-12-01T00:00:00Z"
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        for name in names:
            conn.execute(
                "INSERT INTO docs (team, path, title, owner_id, review_until, created_at,"
                " updated_at) VALUES ('Betrieb', ?, ?, 1, '2026-12-10', ?, ?)",
                (f"Betrieb/{name}.md", name, stamp, stamp),
            )
    return database


def test_two_reminders_at_once_make_one_task_per_document(tmp_path: Path) -> None:
    """Zeitplan gegen Seite oder zwei Seiten zugleich: Zwischen Anlegen und Merken der Aufgabe
    sah der zweite Aufruf das Dokument noch ohne Aufgabe und legte eine zweite an."""
    database = _owned_docs(tmp_path, "a")
    today = date(2026, 12, 9)
    entered, go_on = threading.Event(), threading.Event()

    class Bridge:
        def __init__(self) -> None:
            self.made: list[ReviewTask] = []

        def create(self, wanted: ReviewTask) -> int:
            self.made.append(wanted)
            if len(self.made) == 1:
                # Der erste Aufruf steht zwischen Anlegen und Merken.
                entered.set()
                assert go_on.wait(10)
            return 100 + len(self.made)

        def finish(self, task_id: int, by: str) -> None:
            raise AssertionError("nicht erwartet")

    bridge = Bridge()
    counts: list[int] = []
    # Zwei Objekte wie nach dem Neuaufbau der Anwendung.
    first = ReviewService(DocRepository(database), bridge)
    second = ReviewService(DocRepository(database), bridge)
    threads = [
        threading.Thread(target=lambda s=s: counts.append(s.remind(today))) for s in (first, second)
    ]
    threads[0].start()
    assert entered.wait(10)
    threads[1].start()
    threads[1].join(0.5)  # Ohne Sperre ist der zweite jetzt fertig und hat angelegt.
    go_on.set()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive()
    assert [t.doc_id for t in bridge.made] == [1]
    assert sorted(counts) == [0, 1]
    doc = DocRepository(database).get(1)
    assert doc is not None
    assert doc.review_task_id == 101


def test_two_runs_for_lost_documents_make_the_tasks_once(tmp_path: Path) -> None:
    """Nach dem Neuaufbau läuft der alte Lauf im Thread weiter; der neue überspringt, statt für
    dasselbe fehlende Dokument noch einmal Aufgaben und Nachrichten anzulegen."""
    database = _owned_docs(tmp_path, "weg")
    with database.transaction() as conn:
        conn.execute(
            "UPDATE docs SET missing_since = ?",
            (to_db_timestamp(utc_now() - timedelta(days=MISSING_DAYS + 1)),),
        )
    root = tmp_path / "doku"
    root.mkdir()
    settings = load_settings({**base_env(tmp_path), "DOCS_ROOT": str(root)})
    entered, go_on = threading.Event(), threading.Event()

    class Tasks:
        def __init__(self) -> None:
            self.asked: list[Gone] = []

        def after_missing(self, gone: Gone, owner_id: int | None) -> int:
            self.asked.append(gone)
            if len(self.asked) == 1:
                entered.set()
                assert go_on.wait(10)
            return 1

    tasks = Tasks()
    made: list[int] = []
    jobs = [
        docs_app.create_app(
            settings, database, server_products=lambda: [], followups=cast(Followups, tasks)
        ).state.lost_job
        for _ in range(2)
    ]
    threads = [threading.Thread(target=lambda job=job: made.append(job())) for job in jobs]
    threads[0].start()
    assert entered.wait(10)
    threads[1].start()
    threads[1].join(0.5)
    go_on.set()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive()
    assert [gone.id for gone in tasks.asked] == [1]
    assert sorted(made) == [0, 1]
    # Der nächste Lauf findet nichts mehr und ist nicht gesperrt.
    assert jobs[1]() == 0
    assert len(tasks.asked) == 1


def test_bridge_creates_and_finishes_the_task(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', '2026-12-01T00:00:00Z')"
        )
    tasks = TaskRepository(database)
    bridge = DocTaskBridge(tasks)
    number = bridge.create(
        ReviewTask(7, "T" * 300, "Betrieb", 1, date(2027, 1, 20), date(2027, 1, 6))
    )
    task = tasks.get(number)
    assert task is not None
    assert len(task.title) == 150
    assert "#docs/7 ist bis 20.01.2027 zu prüfen" in task.description
    bridge.finish(number, "anna")
    bridge.finish(number, "anna")  # schon erledigt: nichts
    bridge.finish(999, "anna")  # gibt es nicht: nichts
    done = tasks.get(number)
    assert done is not None
    assert done.is_done


# --- Rückmeldung ----------------------------------------------------------------------------


def test_everyone_may_report_an_error_and_writers_close_it(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    as_user(client, "anna")
    doc = plan(client, w)
    token = as_user(client, "bert")
    assert "Fehler melden" in client.get(DOC).text
    empty = client.post(
        f"/docs/report/{doc.id}", data={"csrf_token": token, "text": "  "}, follow_redirects=False
    )
    assert empty.headers["location"].endswith("msg=report-bad")
    sent = client.post(
        f"/docs/report/{doc.id}",
        data={"csrf_token": token, "text": "Schritt 2 stimmt nicht mehr: <b>Speicher</b>"},
        follow_redirects=False,
    )
    assert sent.headers["location"].endswith("msg=reported")
    page = client.get(DOC).text
    assert "Schritt 2 stimmt nicht mehr: &lt;b&gt;Speicher&lt;/b&gt;" in page
    assert ">Erledigt</button>" not in page
    report = WorkflowRepository(w.database).reports(doc.id)[0]
    close = {"csrf_token": token, "report": str(report.id), "note": "x"}
    assert client.post(f"/docs/report/{doc.id}/close", data=close).status_code == 403

    token = as_user(client, "anna")
    assert "Schritt 2 stimmt nicht mehr" in client.get("/docs/care").text
    assert "1 gemeldeter Fehler" in client.get("/docs/").text
    close = {"csrf_token": token, "report": str(report.id), "note": "korrigiert"}
    done = client.post(f"/docs/report/{doc.id}/close", data=close, follow_redirects=False)
    assert done.headers["location"].endswith("msg=report-closed")
    assert "Schritt 2 stimmt nicht mehr" not in client.get(DOC).text
    assert client.post(f"/docs/report/{doc.id}/close", data=close).status_code == 404
    token = as_user(client, "carla")
    assert (
        client.post(
            f"/docs/report/{doc.id}", data={"csrf_token": token, "text": "fremd"}
        ).status_code
        == 404
    )


def test_helpful_counts_one_vote_per_person(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    doc = plan(client, w)
    assert "Noch keine Stimme." in client.get(DOC).text
    client.post(f"/docs/vote/{doc.id}", data={"csrf_token": token, "helpful": "1"})
    client.post(f"/docs/vote/{doc.id}", data={"csrf_token": token, "helpful": "1"})
    token = as_user(client, "bert")
    client.post(f"/docs/vote/{doc.id}", data={"csrf_token": token, "helpful": "0"})
    page = client.get(DOC).text
    assert "1 von 2 fanden es hilfreich." in page
    client.post(f"/docs/vote/{doc.id}", data={"csrf_token": token, "helpful": "1"})
    assert "2 von 2 fanden es hilfreich." in client.get(DOC).text


def test_watched_documents_show_changes_until_opened(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    doc = plan(client, w)
    token = as_user(client, "bert")
    assert "Beobachtet" not in client.get("/docs/").text
    answer = client.post(
        f"/docs/watch/{doc.id}", data={"csrf_token": token, "on": "1"}, follow_redirects=False
    )
    assert answer.headers["location"].endswith("msg=watching")
    overview = client.get("/docs/").text
    assert "<h2>Beobachtet</h2>" in overview
    assert ">geändert</span>" not in overview

    file = w.root / "Betrieb" / "Notfall" / "Wiederanlauf.md"
    file.write_bytes(b"# Wiederanlauf\n\nNeu.\n")
    with w.database.transaction() as conn:  # die Uhr der Datei liegt nach dem letzten Öffnen
        conn.execute("UPDATE doc_watchers SET seen_at = '2020-01-01T00:00:00Z'")
    assert ">geändert</span>" in client.get("/docs/").text
    client.get(DOC)
    assert ">geändert</span>" not in client.get("/docs/").text
    client.post(f"/docs/watch/{doc.id}", data={"csrf_token": token, "on": "0"})
    assert "<h2>Beobachtet</h2>" not in client.get("/docs/").text


def test_deliver_never_raises() -> None:
    notice = notify.Notice(notify.KIND_CHANGED, "2026-12-09", "t", "i", "l", "/docs/1")
    seen: list[int] = []

    def send(user: int, _: notify.Notice) -> bool:
        seen.append(user)
        if user == 2:
            raise notify.NotifyError("Ziel antwortet nicht")
        if user == 3:
            raise RuntimeError("geheim")
        return True

    notify.deliver(send, [1, 2, 3, 4], notice)
    assert seen == [1, 2, 3, 4]
    notify.deliver(None, [1], notice)


# --- Änderungsanträge -----------------------------------------------------------------------


def with_approval(w: World) -> None:
    """anna leitet Betrieb und lässt im Ordner Notfall freigeben; emil ist Benutzer dort."""
    users = Repository(w.database)
    users.set_teams("anna", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",))
    users.record_login(users.create_user("emil", OTHER, ROLE_USER, apps=["docs", "tasks"]))
    users.set_teams("emil", ("Betrieb",), restricted=True)
    DocRepository(w.database).set_folder(
        ("Betrieb", "Notfall"), FolderSettings(approval=True), "anna", utc_now()
    )


def propose(client: TestClient, w: World, token: str, text: str, comment: str = "") -> None:
    data = {
        "csrf_token": token,
        "text": text,
        "digest": w.store.read(PARTS).digest,
        "comment": comment,
    }
    answer = client.post(EDIT, data=data, follow_redirects=False)
    assert answer.headers["location"].endswith("msg=proposed")


def test_with_approval_an_edit_becomes_a_request_the_lead_accepts(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    with_approval(w)
    before = w.store.read(PARTS).text
    token = as_user(client, "emil")
    doc = plan(client, w)
    assert "Änderung vorschlagen" in client.get(DOC).text
    form = client.get(EDIT).text
    assert "Als Antrag einreichen" in form
    assert "gibt die Leitung des Sachgebiets Änderungen frei" in form
    propose(client, w, token, "# Wiederanlauf\n\nErst die USV.\n", "Reihenfolge")
    assert w.store.read(PARTS).text == before
    assert w.store.versions(PARTS) == []
    flow = WorkflowRepository(w.database)
    change = flow.open_changes("Betrieb")[0]
    page = client.get(DOC).text
    assert "1 offener Änderungsantrag" in page
    assert f'href="/docs/change/{change.id}"' in page
    shown = client.get(f"/docs/change/{change.id}").text
    assert "Erst die USV." in shown
    assert "Antrag zurückziehen" in shown
    assert ">Annehmen</button>" not in shown
    accept = {"csrf_token": token, "action": "accept", "note": ""}
    assert client.post(f"/docs/change/{change.id}", data=accept).status_code == 403
    # Zurückholen einer Version wäre eine Änderung am Antrag vorbei.
    assert (
        client.post(
            "/docs/restore/Betrieb/Notfall/Wiederanlauf.md",
            data={"csrf_token": token, "version": "v0001_x"},
        ).status_code
        == 403
    )

    token = as_user(client, "anna")
    assert "1 Änderungsantrag" in client.get("/docs/").text
    assert "Reihenfolge" in client.get("/docs/care").text
    name_person(w.database.path, "anna", "Albers, Anna")
    assert ">Annehmen</button>" in client.get(f"/docs/change/{change.id}").text
    done = client.post(
        f"/docs/change/{change.id}",
        data={**accept, "csrf_token": token, "digest": w.store.read(PARTS).digest},
        follow_redirects=False,
    )
    assert done.headers["location"].endswith("msg=accepted")
    assert w.store.read(PARTS).text == "# Wiederanlauf\n\nErst die USV.\n"
    assert w.store.versions(PARTS)[0].author == "emil"
    history = client.get("/docs/history/Betrieb/Notfall/Wiederanlauf.md").text
    assert "Antrag von emil, freigegeben von Albers, Anna: Reihenfolge" in history
    emil = name_person(w.database.path, "emil", "Ernst, Emil")
    assert f"<td>{emil}</td>" in client.get("/docs/history/Betrieb/Notfall/Wiederanlauf.md").text
    assert f"Von {emil} am " in client.get(f"/docs/change/{change.id}").text
    accepted = plan(client, w)
    assert (accepted.status, accepted.reviewed_by) == (STATUS_CHECKED, "anna")
    stored = flow.change(change.id)
    assert stored is not None
    assert (stored.status, stored.decided_by) == (CHANGE_ACCEPTED, "anna")
    again = client.post(
        f"/docs/change/{change.id}", data={**accept, "csrf_token": token}, follow_redirects=False
    )
    assert again.headers["location"].endswith("msg=decided")
    # Der Stand von vor dem Antrag ist als „extern“ gesichert, der Antrag steht einmal darin.
    assert [v.author for v in w.store.versions(PARTS)] == ["emil", "extern"]
    # Die Leitung selbst speichert direkt.
    data = {"csrf_token": token, "text": "direkt", "digest": w.store.read(PARTS).digest}
    assert (
        client.post(EDIT, data=data, follow_redirects=False)
        .headers["location"]
        .endswith("msg=saved")
    )
    assert doc.id == accepted.id


def test_a_request_can_be_rejected_or_withdrawn(world: tuple[TestClient, World]) -> None:
    client, w = world
    with_approval(w)
    before = w.store.read(PARTS).text
    token = as_user(client, "emil")
    plan(client, w)
    # Derselbe Text ist kein Antrag.
    same = {"csrf_token": token, "text": before, "digest": w.store.read(PARTS).digest}
    assert (
        client.post(EDIT, data=same, follow_redirects=False)
        .headers["location"]
        .endswith("msg=same")
    )
    propose(client, w, token, "eins")
    propose(client, w, token, "zwei")
    flow = WorkflowRepository(w.database)
    first, second = flow.open_changes()
    gone = client.post(
        f"/docs/change/{first.id}",
        data={"csrf_token": token, "action": "withdraw"},
        follow_redirects=False,
    )
    assert gone.headers["location"].endswith("msg=withdrawn")
    as_user(client, "carla")
    assert client.get(f"/docs/change/{second.id}").status_code == 404
    token = as_user(client, "anna")
    assert (
        client.post(
            f"/docs/change/{second.id}", data={"csrf_token": token, "action": "withdraw"}
        ).status_code
        == 403
    )
    no = client.post(
        f"/docs/change/{second.id}",
        data={"csrf_token": token, "action": "reject", "note": "  passt  nicht "},
        follow_redirects=False,
    )
    assert no.headers["location"].endswith("msg=rejected")
    stored = flow.change(second.id)
    assert stored is not None
    assert (stored.status, stored.decision_note) == (CHANGE_REJECTED, "passt nicht")
    assert "abgelehnt von anna" in client.get(f"/docs/change/{second.id}").text.lower()
    assert w.store.read(PARTS).text == before
    assert flow.open_changes() == []
    assert (
        client.post(
            f"/docs/change/{second.id}", data={"csrf_token": token, "action": "kaputt"}
        ).status_code
        == 403
    )


def test_folder_settings_take_months_and_approval(world: tuple[TestClient, World]) -> None:
    client, w = world
    Repository(w.database).set_teams(
        "anna", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",)
    )
    token = as_user(client, "anna")
    data = {
        "csrf_token": token,
        "path": "Betrieb",
        "template": "",
        "review_months": "6",
        "approval": "1",
    }
    assert client.post("/docs/settings", data=data, follow_redirects=False).status_code == 303
    client.post(
        "/docs/settings",
        data={**data, "path": "Betrieb/Notfall", "review_months": "", "approval": "0"},
    )
    docs = DocRepository(w.database)
    assert docs.folder_settings(("Betrieb",)) == FolderSettings("", 6, True)
    assert docs.folder_settings(("Betrieb", "Notfall")) == FolderSettings("", 6, False)
    page = client.get("/docs/view/Betrieb/Notfall").text
    assert "Hier gilt: 6 Monate." in page
    assert "Hier gilt: nein." in page
    for bad in ("0", "61", "x", "-3"):
        assert client.post("/docs/settings", data={**data, "review_months": bad}).status_code == 422


# --- Sachgebiet -----------------------------------------------------------------------------


def test_care_list_stays_inside_the_own_teams(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    (w.root / "Netz" / "Quelle.md").write_bytes(b"Siehe #docs/999.\n")
    plan(client, w)
    client.post(
        f"/docs/report/{plan(client, w, 'Netz/Firewall.md').id}",
        data={"csrf_token": token, "text": "Regel 7 fehlt"},
    )
    everything = client.get("/docs/care").text
    assert ">Firewall</a>" in everything
    assert "Regel 7 fehlt" in everything
    assert "verweist auf" in everything
    only = client.get("/docs/care", params={"team": "Betrieb"}).text
    assert ">Firewall</a>" not in only
    assert "Regel 7 fehlt" not in only
    as_user(client, "bert")
    limited = client.get("/docs/care", params={"team": "Netz"}).text
    assert ">Firewall</a>" not in limited
    assert "Regel 7 fehlt" not in limited
    assert ">Wiederanlauf</a>" in limited  # unbekanntes Sachgebiet: wie „Alle“
    (w.root / "Betrieb" / "Notfall" / "Stromlaufplan.pdf").unlink()
    assert "Stromlaufplan.pdf" in client.get("/docs/care").text.split("Datei fehlt")[1]


def test_a_lead_with_read_only_role_decides_and_configures(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    with_approval(w)
    users = Repository(w.database)
    users.set_teams("bert", ("Betrieb",), leads=("Betrieb",), restricted=True)
    token = as_user(client, "emil")
    plan(client, w)
    propose(client, w, token, "Vorschlag")
    change = WorkflowRepository(w.database).open_changes()[0]
    token = as_user(client, "bert")
    assert ">Annehmen</button>" in client.get(f"/docs/change/{change.id}").text
    done = client.post(
        f"/docs/change/{change.id}",
        data={
            "csrf_token": token,
            "action": "accept",
            "note": "",
            "digest": w.store.read(PARTS).digest,
        },
        follow_redirects=False,
    )
    assert done.headers["location"].endswith("msg=accepted")
    assert w.store.read(PARTS).text == "Vorschlag\n"
    data = {"csrf_token": token, "path": "Betrieb", "template": "", "review_months": "24"}
    assert client.post("/docs/settings", data=data, follow_redirects=False).status_code == 303
    assert DocRepository(w.database).folder_settings(("Betrieb",)).review_months == 24
    # Schreiben am Dokument bleibt der Rolle „Benutzer“ vorbehalten.
    assert (
        client.post(
            "/docs/folder", data={"csrf_token": token, "parent": "Betrieb", "name": "x"}
        ).status_code
        == 403
    )

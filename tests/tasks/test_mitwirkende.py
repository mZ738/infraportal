"""Seit 3.47.0: Mitwirkende an einer Aufgabe.

Mehrere je Aufgabe, wählbar wie die verantwortliche Person, nie diese selbst. Sie sehen die
Aufgabe unter „Ich wirke mit“ und in der Tagesübersicht, bekommen die Sofortnachricht, haken
Punkte ab, kommentieren und setzen den Fortschritt (auch mit „Nur-Lesen“). Den Status ändert
weiter nur die verantwortliche Person oder die Rolle „Benutzer“.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import TaskInput
from infraportal.tasks.notify import (
    KIND_ASSIGNED,
    KIND_CONTRIBUTOR,
    SECTION_CONTRIBUTING,
    Message,
    Prefs,
    PrefsStore,
    TaskNotifier,
)
from infraportal.web import apps as web_apps

from ..conftest import base_env, make_client
from .helpers import (
    World,
    add_helper,
    add_task,
    as_user,
    build_world,
    give_receiver,
    let_admin_in,
    task_form,
)

BERLIN = ZoneInfo("Europe/Berlin")
MONDAY_7 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
TODAY = date(2026, 12, 7)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


class Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[int, Message]] = []

    def __call__(self, user_id: int, message: Message) -> bool:
        self.calls.append((user_id, message))
        return True

    def to(self, user_id: int) -> list[Message]:
        return [message for uid, message in self.calls if uid == user_id]


@pytest.fixture
def portal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, World, Sent]]:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        world = build_world(settings)
        for name in ("anna", "bert", "carla"):
            give_receiver(world, name)
        yield client, world, sent


def audit(world: World) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Aufgabe%' ORDER BY id"
        ).fetchall()


def helpers_of(world: World, task_id: int) -> tuple[int, ...]:
    task = world.tasks.get(task_id)
    assert task is not None
    return task.contributor_ids


def new_id(answer) -> int:
    assert answer.status_code == 303, answer.text[:300]
    return int(answer.headers["location"].split("/")[-1].split("?")[0])


def box(page: str, user_id: int) -> str | None:
    found = re.search(rf'<input type="checkbox" name="contributors" value="{user_id}"[^>]*>', page)
    return found.group(0) if found else None


# --- Auswahl --------------------------------------------------------------------------------------


def test_form_offers_the_same_people_as_for_the_responsible_person(world) -> None:
    client, w = world
    let_admin_in(w)
    token = as_user(client, "anna")
    page = client.get("/tasks/new?team=Betrieb").text
    assert '<legend id="field-contributors">Mitwirkende' in page
    for name in ("anna", "bert", "admin"):
        assert box(page, w.ids[name]) is not None, name
    # carla gehört nicht zum Sachgebiet, dora war nie angemeldet, emil ist gesperrt.
    for name in ("carla", "dora", "emil"):
        assert box(page, w.ids[name]) is None, name
    assert "checked" not in str(box(page, w.ids["bert"]))
    for name in ("carla", "dora", "emil"):
        answer = client.post(
            "/tasks/new", data={**task_form(token), "contributors": [str(w.ids[name])]}
        )
        assert answer.status_code == 400, name
        assert "Nicht jede gewählte Person ist im Sachgebiet Betrieb wählbar." in answer.text
        assert 'aria-describedby="field-contributors-hint field-contributors-error"' in answer.text
    bad = client.post("/tasks/new", data={**task_form(token), "contributors": ["x"]})
    assert bad.status_code == 400
    # Die Haken bleiben nach einem Fehler stehen.
    again = client.post(
        "/tasks/new",
        data={**task_form(token, title=""), "contributors": [str(w.ids["bert"])]},
    )
    assert again.status_code == 400
    assert "checked" in str(box(again.text, w.ids["bert"]))
    with w.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_create_and_edit_store_contributors_without_the_responsible_person(world) -> None:
    client, w = world
    let_admin_in(w)
    token = as_user(client, "anna")
    both = [str(w.ids["anna"]), str(w.ids["bert"]), str(w.ids["admin"])]
    task_id = new_id(
        client.post(
            "/tasks/new", data={**task_form(token), "contributors": both}, follow_redirects=False
        )
    )
    # anna ist verantwortlich (Vorgabe): Ihr Haken bei „Mitwirkende“ fällt weg.
    assert helpers_of(w, task_id) == tuple(sorted((w.ids["bert"], w.ids["admin"])))
    edit = client.get(f"/tasks/{task_id}/edit").text
    assert "checked" in str(box(edit, w.ids["bert"]))
    assert "checked" not in str(box(edit, w.ids["anna"]))
    # Bearbeiten: admin raus, bert bleibt.
    client.post(
        f"/tasks/{task_id}/edit", data={**task_form(token), "contributors": [str(w.ids["bert"])]}
    )
    assert helpers_of(w, task_id) == (w.ids["bert"],)
    # bert wird verantwortlich und wirkt nicht mehr mit; anna war verantwortlich und
    # wirkt jetzt von selbst mit, ohne Haken im Formular.
    client.post(
        f"/tasks/{task_id}/edit",
        data={
            **task_form(token, assignee=str(w.ids["bert"])),
            "contributors": [str(w.ids["bert"])],
        },
    )
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.assignee_id, task.contributor_ids) == (w.ids["bert"], (w.ids["anna"],))
    titles = [(e.title, e.old_value, e.new_value) for e in w.tasks.events(task_id)]
    assert ("Mitwirkende entfernt", "admin", "") in titles
    assert ("Mitwirkende entfernt", "bert", "jetzt verantwortlich") in titles
    assert ("Mitwirkende hinzugefügt", "war verantwortlich", "anna") in titles
    # Ohne Haken: niemand wirkt mehr mit.
    client.post(f"/tasks/{task_id}/edit", data=task_form(token, assignee=str(w.ids["bert"])))
    assert helpers_of(w, task_id) == ()


def test_contributor_who_is_no_longer_selectable_stays_until_removed(world) -> None:
    client, w = world
    task_id = add_task(w, "Mit emil", assignee_id=w.ids["anna"])
    add_helper(w, task_id, "emil", "bert")
    token = as_user(client, "anna")
    edit = client.get(f"/tasks/{task_id}/edit").text
    assert "checked" in str(box(edit, w.ids["emil"]))
    assert "nicht mehr wählbar, bleibt bis zur Änderung" in edit
    keep = [str(w.ids["emil"]), str(w.ids["bert"])]
    answer = client.post(
        f"/tasks/{task_id}/edit",
        data={**task_form(token), "contributors": keep},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert helpers_of(w, task_id) == tuple(sorted((w.ids["emil"], w.ids["bert"])))
    client.post(
        f"/tasks/{task_id}/edit", data={**task_form(token), "contributors": [str(w.ids["bert"])]}
    )
    assert helpers_of(w, task_id) == (w.ids["bert"],)
    # Einmal entfernt, lässt er sich nicht wieder eintragen.
    again = client.post(f"/tasks/{task_id}/edit", data={**task_form(token), "contributors": keep})
    assert again.status_code == 400


def test_add_and_remove_on_the_detail_page(world) -> None:
    client, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    page = client.get(f"/tasks/{task_id}").text
    assert '<h3 id="mitwirkende">Mitwirkende</h3>' in page
    choices = page[page.index('<select id="field-contributor"') :]
    choices = choices[: choices.index("</select>")]
    assert f'<option value="{w.ids["bert"]}">' in choices
    # Die verantwortliche Person und nicht Wählbare stehen nicht zur Wahl.
    for name in ("anna", "carla", "dora", "emil"):
        assert f'<option value="{w.ids[name]}">' not in choices, name
        bad = client.post(
            f"/tasks/{task_id}/contributors", data={"csrf_token": token, "user": str(w.ids[name])}
        )
        assert bad.status_code == 400, name
    for value in ("", "x", "99999999999"):
        bad = client.post(
            f"/tasks/{task_id}/contributors", data={"csrf_token": token, "user": value}
        )
        assert bad.status_code == 400, value
    answer = client.post(
        f"/tasks/{task_id}/contributors",
        data={"csrf_token": token, "user": str(w.ids["bert"])},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tasks/{task_id}?tab=angaben&msg=contributor_added"
    assert helpers_of(w, task_id) == (w.ids["bert"],)
    twice = client.post(
        f"/tasks/{task_id}/contributors",
        data={"csrf_token": token, "user": str(w.ids["bert"])},
        follow_redirects=False,
    )
    assert "msg=contributor_same" in twice.headers["location"]
    page = client.get(f"/tasks/{task_id}").text
    assert 'aria-label="bert als Mitwirkende entfernen"' in page
    assert '<span class="helper">bert' in page
    answer = client.post(
        f"/tasks/{task_id}/contributors/{w.ids['bert']}/remove",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tasks/{task_id}?tab=angaben&msg=contributor_removed"
    assert helpers_of(w, task_id) == ()
    gone = client.post(
        f"/tasks/{task_id}/contributors/{w.ids['bert']}/remove", data={"csrf_token": token}
    )
    assert gone.status_code == 404
    events = [(e.title, e.old_value, e.new_value, e.actor) for e in w.tasks.events(task_id)]
    assert events[:2] == [
        ("Mitwirkende entfernt", "bert", "", "anna"),
        ("Mitwirkende hinzugefügt", "", "bert", "anna"),
    ]
    log = audit(w)
    assert ("Aufgabe: Mitwirkende hinzufügen", f"#{task_id}: bert") in log
    assert ("Aufgabe: Mitwirkende entfernen", f"#{task_id}: bert") in log


def test_responsible_and_contributor_swap_on_reassignment(world) -> None:
    """Wer verantwortlich wird, wirkt nicht mehr mit; wer es war, wirkt danach mit."""
    client, w = world
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    add_helper(w, task_id, "bert")
    token = as_user(client, "anna")
    answer = client.post(
        f"/tasks/{task_id}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["bert"])},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.assignee_id, task.contributor_ids) == (w.ids["bert"], (w.ids["anna"],))
    events = [(e.title, e.old_value, e.new_value) for e in w.tasks.events(task_id)]
    assert ("Mitwirkende entfernt", "bert", "jetzt verantwortlich") in events
    assert ("Mitwirkende hinzugefügt", "war verantwortlich", "anna") in events
    # anna lässt sich wie alle Mitwirkenden wieder entfernen und kommt nicht von selbst zurück.
    assert w.tasks.remove_contributor(task, w.ids["anna"], actor="bert", now=utc_now(), labels={})
    again = w.tasks.get(task_id)
    assert again is not None
    assert again.contributor_ids == ()


def test_disabled_former_responsible_does_not_become_contributor(world) -> None:
    client, w = world
    task_id = add_task(w, "Übergabe", assignee_id=w.ids["bert"])
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE users SET disabled_at = ? WHERE id = ?",
            ("2026-12-01T00:00:00Z", w.ids["bert"]),
        )
    token = as_user(client, "anna")
    answer = client.post(
        f"/tasks/{task_id}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["anna"])},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    task = w.tasks.get(task_id)
    assert task is not None
    assert (task.assignee_id, task.contributor_ids) == (w.ids["anna"], ())


# --- Einschränkung nach Sachgebiet, Löschen -------------------------------------------------------


def test_contributor_rows_follow_the_task_and_the_user(world) -> None:
    client, w = world
    own = add_task(w, "Im Netz", team="Netz", assignee_id=w.ids["anna"])
    foreign = add_task(w, "Im Betrieb", team="Betrieb", assignee_id=w.ids["anna"])
    add_helper(w, own, "carla")
    # carla ist auf Netz eingeschränkt; die Zeile im fremden Sachgebiet entstand vorher.
    with w.database.transaction() as conn:
        conn.execute(
            "INSERT INTO task_contributors (task_id, user_id, added_at) VALUES (?, ?, ?)",
            (foreign, w.ids["carla"], "2026-12-01T00:00:00Z"),
        )
    with teamscope.restricted(["Netz"]):
        assert [entry.task.id for entry in w.tasks.contributions(w.ids["carla"])] == [own]
        with w.database.connect() as conn:
            rows = conn.execute("SELECT task_id FROM task_contributors").fetchall()
        assert [row[0] for row in rows] == [own]
        with pytest.raises(teamscope.TeamDenied), w.database.transaction() as conn:
            conn.execute(
                "INSERT INTO task_contributors (task_id, user_id, added_at) VALUES (?, ?, ?)",
                (foreign, w.ids["anna"], "2026-12-01T00:00:00Z"),
            )
    as_user(client, "carla")
    mine = client.get("/tasks/").text
    assert "Im Netz" in mine
    assert "Im Betrieb" not in mine
    assert client.get(f"/tasks/{foreign}").status_code == 404
    # Aufgabe weg: ihre Mitwirkenden mit. Benutzer weg: seine Zeilen mit, die Aufgabe bleibt.
    w.tasks.delete(foreign)
    with w.database.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM task_contributors").fetchone()[0] == 1
        conn.execute("DELETE FROM users WHERE id = ?", (w.ids["carla"],))
        assert conn.execute("SELECT COUNT(*) FROM task_contributors").fetchone()[0] == 0
    assert helpers_of(w, own) == ()


def test_restricted_user_adds_only_people_of_the_team(world) -> None:
    client, w = world
    task_id = add_task(w, "Im Netz", team="Netz", assignee_id=w.ids["carla"])
    token = as_user(client, "carla")
    refused = client.post(
        f"/tasks/{task_id}/contributors", data={"csrf_token": token, "user": str(w.ids["bert"])}
    )
    assert refused.status_code == 400
    answer = client.post(
        f"/tasks/{task_id}/contributors",
        data={"csrf_token": token, "user": str(w.ids["anna"])},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert helpers_of(w, task_id) == (w.ids["anna"],)


# --- Meine Aufgaben, Board ------------------------------------------------------------------------


def test_my_tasks_show_contributions_in_their_own_section(world) -> None:
    client, w = world
    today = utc_now().date()
    add_task(w, "Eigene", assignee_id=w.ids["bert"], due_on=today)
    late = add_task(w, "Hilft spät", assignee_id=w.ids["anna"], due_on=today + timedelta(days=9))
    soon = add_task(w, "Hilft bald", assignee_id=w.ids["anna"], due_on=today - timedelta(days=1))
    done = add_task(w, "Hilft fertig", assignee_id=w.ids["anna"], status="erledigt")
    add_task(w, "Fremd", assignee_id=w.ids["anna"])
    add_helper(w, late, "bert")
    add_helper(w, soon, "bert")
    add_helper(w, done, "bert")
    as_user(client, "bert")
    page = client.get("/tasks/").text
    assert '<h1>Meine Aufgaben <span class="muted">(1)</span></h1>' in page
    start = page.index('<section class="due-group group-contributing" id="ich-wirke-mit"')
    own, section = page[:start], page[start:]
    assert (
        '<h2 id="group-contributing">Ich wirke mit <span class="muted">(2)</span></h2>' in section
    )
    assert "Eigene" in own
    assert "Hilft" not in own
    # Nach Fälligkeit, ohne die erledigte und ohne fremde Aufgaben.
    assert section.index("Hilft bald") < section.index("Hilft spät")
    assert "Hilft fertig" not in page
    assert "Fremd" not in page
    assert "<th>Verantwortlich</th>" in section
    assert '<td data-label="Verantwortlich"><div>anna' in section
    assert "<strong>überfällig</strong>" in section
    # Nur-Lesen ändert dort keinen Status; an der eigenen Aufgabe schon.
    assert "Status setzen" in own
    assert "Status setzen" not in section
    assert "den Status ändert die verantwortliche Person" in section
    # Rolle „Benutzer“: Status auch dort; ohne Mitwirkung kein Abschnitt.
    as_user(client, "anna")
    assert "ich-wirke-mit" not in client.get("/tasks/").text
    add_helper(w, add_task(w, "Für anna", assignee_id=w.ids["bert"]), "anna")
    section = client.get("/tasks/").text
    section = section[section.index('id="ich-wirke-mit"') :]
    assert "Für anna" in section
    assert "Status setzen" in section


def test_board_shows_contributors_as_initials_with_full_names(world) -> None:
    client, w = world
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE users SET display_name = 'Bernd Muster' WHERE id = ?", (w.ids["bert"],)
        )
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    add_helper(w, task_id, "bert", "admin")
    as_user(client, "anna")
    rows = client.get("/tasks/board?team=Betrieb").text
    # Die Karte steht nur in der Zeile der verantwortlichen Person.
    assert rows.count(f'data-task="{task_id}"') == 1
    bert_row = rows[rows.index(f'id="row-{w.ids["bert"]}"') :]
    bert_row = bert_row[: bert_row.index("</section>")]
    assert f'data-task="{task_id}"' not in bert_row
    anna_row = rows[rows.index(f'id="row-{w.ids["anna"]}"') :]
    anna_row = anna_row[: anna_row.index("</section>")]
    assert f'data-task="{task_id}"' in anna_row
    for page in (rows, client.get("/tasks/board?team=Betrieb&view=kanban").text):
        card = page[page.index(f'data-task="{task_id}"') :]
        card = card[: card.index("</article>")]
        assert f'data-contributors="{w.ids["admin"]},{w.ids["bert"]}"' in card
        assert '<span class="visually-hidden">Mitwirkende: admin, Bernd Muster</span>' in card
        assert '<abbr class="initials" title="Bernd Muster" aria-hidden="true">BM</abbr>' in card
        assert '<abbr class="initials" title="admin" aria-hidden="true">AD</abbr>' in card
    other = add_task(w, "Allein", assignee_id=w.ids["anna"])
    page = client.get("/tasks/board?team=Betrieb").text
    card = page[page.index(f'data-task="{other}"') :]
    assert "Mitwirkende" not in card[: card.index("</article>")]


def test_hint_no_notification_next_to_a_contributor(world) -> None:
    client, w = world
    let_admin_in(w)
    give_receiver(w, "anna")
    task_id = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    add_helper(w, task_id, "bert")
    as_user(client, "anna")
    page = client.get(f"/tasks/{task_id}").text
    assert re.search(
        r'<span class="helper">bert<span class="no-channel">.*?erhält keine Benachrichtigung', page
    )
    form = client.get(f"/tasks/{task_id}/edit").text
    row = form[form.index(str(box(form, w.ids["bert"]))) :]
    assert "erhält keine Benachrichtigung" in row[: row.index("</label>")]
    row = form[form.index(str(box(form, w.ids["anna"]))) :]
    assert "erhält keine Benachrichtigung" not in row[: row.index("</label>")]
    other = add_task(w, "Zwei", assignee_id=w.ids["bert"])
    choices = client.get(f"/tasks/{other}").text
    choices = choices[choices.index('<select id="field-contributor"') :]
    assert "admin – erhält keine Benachrichtigung</option>" in choices  # noqa: RUF001
    assert "anna</option>" in choices


# --- Rechte ---------------------------------------------------------------------------------------


def trio(world: World, *, checklist: bool) -> dict[str, int]:
    """Drei Aufgaben aus Sicht von bert (Nur-Lesen): verantwortlich, mitwirkend, unbeteiligt."""
    ids = {
        "verantwortlich": add_task(world, "Eigene", assignee_id=world.ids["bert"]),
        "mitwirkend": add_task(world, "Hilft", assignee_id=world.ids["anna"]),
        "unbeteiligt": add_task(world, "Fremd", assignee_id=world.ids["anna"]),
    }
    add_helper(world, ids["mitwirkend"], "bert")
    if checklist:
        for task_id in ids.values():
            world.tasks.add_item(task_id, "Punkt", now=utc_now())
    return ids


def attempt(client: TestClient, token: str, world: World, task_id: int, action: str) -> int:
    data: dict[str, str]
    if action == "status":
        path, data = f"/tasks/{task_id}/status", {"status": "in_arbeit"}
    elif action == "checklist":
        item = world.tasks.checklist(task_id)[0]
        path, data = f"/tasks/{task_id}/checklist/{item.id}/toggle", {}
    elif action == "comment":
        path, data = f"/tasks/{task_id}/comments", {"text": "Hallo"}
    else:
        path, data = f"/tasks/{task_id}/progress", {"progress": "40"}
    answer = client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
    return answer.status_code


MATRIX = {
    # (Benutzer, Bezug zur Aufgabe): Status, Checkliste, Kommentar, Fortschritt
    ("anna", "verantwortlich"): (303, 303, 303, 303),
    ("anna", "mitwirkend"): (303, 303, 303, 303),
    ("anna", "unbeteiligt"): (303, 303, 303, 303),
    ("bert", "verantwortlich"): (303, 303, 303, 303),
    ("bert", "mitwirkend"): (403, 303, 303, 303),
    ("bert", "unbeteiligt"): (403, 403, 403, 403),
}


@pytest.mark.parametrize(("name", "relation"), sorted(MATRIX))
def test_rights_matrix(world, name: str, relation: str) -> None:
    """anna hat die Rolle „Benutzer“ (ihr Bezug zur Aufgabe ändert nichts), bert „Nur-Lesen“.
    Die Aufgaben sind aus Sicht von bert benannt."""
    client, w = world
    with_items, plain = trio(w, checklist=True), trio(w, checklist=False)
    token = as_user(client, name)
    got = (
        attempt(client, token, w, plain[relation], "status"),
        attempt(client, token, w, with_items[relation], "checklist"),
        attempt(client, token, w, plain[relation], "comment"),
        attempt(client, token, w, plain[relation], "progress"),
    )
    status, ticked, comment, progress = MATRIX[name, relation]
    assert got == (status, ticked, comment, progress)
    task = w.tasks.get(plain[relation])
    assert task is not None
    assert (task.status == "in_arbeit") is (status == 303)
    assert (task.comments == 1) is (comment == 303)
    assert (task.progress == 40) is (progress == 303)
    assert w.tasks.checklist(with_items[relation])[0].done is (ticked == 303)


def test_viewer_as_contributor_sees_what_he_may_do(world) -> None:
    client, w = world
    ids = trio(w, checklist=True)
    w.tasks.add_comment(ids["mitwirkend"], author_id=w.ids["bert"], author_name="bert",
                        text="alt", now=utc_now())  # fmt: skip
    comment = w.tasks.comments(ids["mitwirkend"])[0]
    token = as_user(client, "bert")
    page = client.get(f"/tasks/{ids['mitwirkend']}").text
    assert "Du wirkst an der Aufgabe mit" in page
    assert "Status speichern" not in page
    assert 'class="check-toggle"' in page
    assert "Kommentieren" in page
    assert "Zuweisen</button>" not in page
    assert 'id="field-contributor"' not in page
    assert "Bearbeiten</a>" not in page
    # Eigenen Kommentar löschen geht, Mitwirkende ändern und alles Übrige nicht.
    answer = client.post(
        f"/tasks/{ids['mitwirkend']}/comments/{comment.id}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    for path, data in (
        (f"/tasks/{ids['mitwirkend']}/contributors", {"user": str(w.ids["admin"])}),
        (f"/tasks/{ids['mitwirkend']}/contributors/{w.ids['bert']}/remove", {}),
        (f"/tasks/{ids['mitwirkend']}/assign", {"assignee": str(w.ids["bert"])}),
        (f"/tasks/{ids['mitwirkend']}/checklist", {"text": "Neu"}),
        (f"/tasks/{ids['mitwirkend']}/edit", task_form(token)),
        (f"/tasks/{ids['mitwirkend']}/delete", {}),
    ):
        assert client.post(path, data={**data, "csrf_token": token}).status_code == 403, path
    assert helpers_of(w, ids["mitwirkend"]) == (w.ids["bert"],)
    # Auf dem Board ist die Karte für ihn nicht verschiebbar und ohne „Ändern“.
    board = client.get("/tasks/board?team=Betrieb").text
    card = re.search(
        rf'<article class="task-card[^"]*" data-task="{ids["mitwirkend"]}"[^>]*>', board
    )
    assert card
    assert "data-movable" not in card.group(0)
    unrelated = client.get(f"/tasks/{ids['unbeteiligt']}").text
    assert "Kommentieren" not in unrelated
    assert "Fortschritt speichern" not in unrelated


# --- Benachrichtigungen ---------------------------------------------------------------------------


def notifier(world: World, sent: Sent, targets: set[int]) -> TaskNotifier:
    return TaskNotifier(
        world.database,
        world.tasks,
        send=sent,
        targets=lambda: targets,
        zone=BERLIN,
        daily_time="07:00",
        base_url="https://portal.example.test",
    )


def create(world: World, title: str, *, by: str = "admin", when: datetime = MONDAY_7,
           team: str = "Betrieb", **fields: object) -> int:  # fmt: skip
    data = TaskInput(title=title, team=team, **fields)  # type: ignore[arg-type]
    return world.tasks.create(data, actor=by, now=when, actor_id=world.ids[by])


def texts(message: Message) -> dict[str, list[str]]:
    return {section.title: [line.text for line in section.lines] for section in message.sections}


def test_daily_digest_has_its_own_section_for_contributions(world) -> None:
    _, w = world
    anna, bert = w.ids["anna"], w.ids["bert"]
    create(w, "Eigene heute", assignee_id=bert, due_on=TODAY)
    create(w, "Hilft überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=3),
           contributor_ids=(bert,))  # fmt: skip
    create(w, "Hilft heute", assignee_id=anna, due_on=TODAY, contributor_ids=(bert,))
    create(w, "Hilft später", assignee_id=anna, due_on=TODAY + timedelta(days=5),
           contributor_ids=(bert,))  # fmt: skip
    create(w, "Selbst eingetragen", by="bert", assignee_id=anna, contributor_ids=(bert,))
    create(w, "Im Netz", team="Netz", assignee_id=anna, due_on=TODAY, contributor_ids=(bert,))
    create(w, "Fremd", assignee_id=anna, due_on=TODAY)
    sent = Sent()
    daily = notifier(w, sent, {bert})
    daily.run_due(MONDAY_7)
    message = sent.to(bert)[0]
    sections = texts(message)
    assert list(sections) == ["Heute fällig", "Neu zugewiesen", SECTION_CONTRIBUTING]
    assert sections["Heute fällig"] == ["Eigene heute (Betrieb)"]
    # Vor der ersten Übersicht zählt alles seit dem Werktag davor als neu eingetragen; nicht,
    # was bert selbst eingetragen hat, und nichts aus einem Sachgebiet, das er nicht sieht.
    assert sections[SECTION_CONTRIBUTING] == [
        "Hilft überfällig (Betrieb), verantwortlich: anna, fällig seit 04.12.2026,"
        " neu eingetragen von admin",
        "Hilft heute (Betrieb), verantwortlich: anna, heute fällig, neu eingetragen von admin",
        "Hilft später (Betrieb), verantwortlich: anna, neu eingetragen von admin,"
        " fällig am 12.12.2026",
    ]
    assert message.sections[-1].lines[0].link.startswith("https://portal.example.test/tasks/")
    # Am Dienstag ist nichts mehr neu: nur noch Überfälliges, die spätere Aufgabe entfällt.
    daily.run_due(MONDAY_7 + timedelta(days=1))
    assert texts(sent.to(bert)[1])[SECTION_CONTRIBUTING] == [
        "Hilft überfällig (Betrieb), verantwortlich: anna, fällig seit 04.12.2026",
        "Hilft heute (Betrieb), verantwortlich: anna, fällig seit 07.12.2026",
    ]
    # Die verantwortliche Person bekommt die Aufgabe wie bisher, nicht in diesem Abschnitt.
    notifier(w, sent, {anna}).run_due(MONDAY_7 + timedelta(days=1))
    assert SECTION_CONTRIBUTING not in texts(sent.to(anna)[0])


def test_digest_with_contributions_only_is_still_sent(world) -> None:
    _, w = world
    create(w, "Hilft", assignee_id=w.ids["anna"], due_on=TODAY, contributor_ids=(w.ids["bert"],))
    sent = Sent()
    notifier(w, sent, {w.ids["bert"]}).run_due(MONDAY_7)
    assert list(texts(sent.to(w.ids["bert"])[0])) == [SECTION_CONTRIBUTING]
    # Abgeschaltete Tagesübersicht gilt auch hierfür.
    PrefsStore(w.database).set(w.ids["bert"], Prefs(daily=False, assign=True))
    other = Sent()
    notifier(w, other, {w.ids["bert"]}).run_due(MONDAY_7 + timedelta(days=1))
    assert other.calls == []


def test_message_when_someone_else_adds_a_contributor(portal) -> None:
    client, w, sent = portal
    anna, bert = w.ids["anna"], w.ids["bert"]
    token = as_user(client, "anna")
    # Anlegen: anna verantwortlich, bert und anna angehakt. Nur bert bekommt eine Nachricht.
    task_id = new_id(
        client.post(
            "/tasks/new",
            data={**task_form(token, due_on="10.12.2026"), "contributors": [str(bert), str(anna)]},
            follow_redirects=False,
        )
    )
    assert sent.to(anna) == []
    message = sent.to(bert)[0]
    assert message.kind == KIND_CONTRIBUTOR
    assert message.owner == "bert"
    assert message.title == "Mitwirkung an Aufgabe: Zertifikat erneuern"
    assert message.intro == "anna hat dich an einer Aufgabe als mitwirkend eingetragen."
    assert [line.text for line in message.sections[0].lines] == [
        "Zertifikat erneuern (Sachgebiet Betrieb)",
        "Verantwortlich: anna",
        "Fällig am 10.12.2026",
    ]
    # Bearbeiten ohne Änderung an den Mitwirkenden: keine weitere Nachricht.
    client.post(
        f"/tasks/{task_id}/edit",
        data={**task_form(token, title="Neu"), "contributors": [str(bert)]},
    )
    assert len(sent.to(bert)) == 1
    # Entfernen und über die Detailseite wieder eintragen: eine neue Nachricht.
    client.post(f"/tasks/{task_id}/contributors/{bert}/remove", data={"csrf_token": token})
    client.post(f"/tasks/{task_id}/contributors", data={"csrf_token": token, "user": str(bert)})
    assert [m.kind for m in sent.to(bert)] == [KIND_CONTRIBUTOR, KIND_CONTRIBUTOR]
    # Sich selbst eintragen: nichts.
    other = add_task(w, "Von bert", assignee_id=bert)
    client.post(f"/tasks/{other}/contributors", data={"csrf_token": token, "user": str(anna)})
    assert sent.to(anna) == []
    assert helpers_of(w, other) == (anna,)
    # Bearbeiten mit neuem Haken und neuer verantwortlicher Person: je eine Nachricht.
    third = add_task(w, "Dritte", assignee_id=anna)
    let_admin_in(w)
    give_receiver(w, "admin")
    client.post(
        f"/tasks/{third}/edit",
        data={
            **task_form(token, title="Dritte", assignee=str(w.ids["admin"])),
            "contributors": [str(bert)],
        },
    )
    assert len(sent.to(bert)) == 3
    assert sent.to(bert)[-1].kind == KIND_CONTRIBUTOR
    assert [m.kind for m in sent.to(w.ids["admin"])] == [KIND_ASSIGNED]


def test_contributor_message_respects_switch_and_target(portal) -> None:
    client, w, sent = portal
    let_admin_in(w)
    bert, admin = w.ids["bert"], w.ids["admin"]
    PrefsStore(w.database).set(bert, Prefs(daily=True, assign=False))
    token = as_user(client, "anna")
    task_id = new_id(
        client.post(
            "/tasks/new",
            data={**task_form(token), "contributors": [str(bert), str(admin)]},
            follow_redirects=False,
        )
    )
    # bert hat die Sofortnachricht abgeschaltet, admin hat kein Standardziel.
    assert sent.calls == []
    PrefsStore(w.database).set(bert, Prefs(daily=True, assign=True))
    client.post(f"/tasks/{task_id}/contributors/{bert}/remove", data={"csrf_token": token})
    client.post(f"/tasks/{task_id}/contributors", data={"csrf_token": token, "user": str(bert)})
    assert len(sent.to(bert)) == 1


def test_no_contributor_message_with_monitoring_off(tmp_path: Path, monkeypatch) -> None:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    settings = load_settings({**base_env(tmp_path), "APPS_DISABLED": "monitoring"})
    with make_client(settings) as client:
        w = build_world(settings)
        give_receiver(w, "bert")
        token = as_user(client, "anna")
        answer = client.post(
            "/tasks/new",
            data={**task_form(token), "contributors": [str(w.ids["bert"])]},
            follow_redirects=False,
        )
        task_id = new_id(answer)
        # Ohne Monitoring auch kein Hinweis „erhält keine Benachrichtigung“ an den Namen.
        page = client.get(f"/tasks/{task_id}").text
        assert '<span class="helper">bert</span>' in page
        assert '<span class="no-channel">' not in page
    assert sent.calls == []


# --- Wiederkehrende Aufgaben ----------------------------------------------------------------------


def test_successor_keeps_responsible_person_and_contributors(world) -> None:
    client, w = world
    today = utc_now().date()
    task_id = add_task(w, "Wöchentlich", assignee_id=w.ids["bert"], due_on=today,
                       recurrence="woechentlich")  # fmt: skip
    add_helper(w, task_id, "anna", "admin")
    token = as_user(client, "bert")
    answer = client.post(
        f"/tasks/{task_id}/status",
        data={"csrf_token": token, "status": "erledigt"},
        follow_redirects=False,
    )
    assert "msg=recurred" in answer.headers["location"]
    successor = w.tasks.successor(task_id)
    assert successor is not None
    assert successor.assignee_id == w.ids["bert"]
    assert successor.contributor_ids == tuple(sorted((w.ids["anna"], w.ids["admin"])))
    assert helpers_of(w, task_id) == successor.contributor_ids
    # Wer erledigt hat, gilt als der, der eingetragen hat.
    entry = next(e for e in w.tasks.contributions(w.ids["anna"]) if e.task.id == successor.id)
    assert entry.added_by_id == w.ids["bert"]

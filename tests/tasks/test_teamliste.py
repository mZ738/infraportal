"""Teamliste: Filter und Sammeländerung nach denselben Regeln wie an der einzelnen Aufgabe."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import Task
from infraportal.tasks.notify import KIND_ASSIGNED, Message
from infraportal.web import apps as web_apps

from ..conftest import base_env, make_client
from .helpers import (
    World,
    add_helper,
    add_task,
    as_user,
    build_world,
    day,
    give_receiver,
    let_admin_in,
)

SAVED = "/tasks/list?team=Betrieb&msg=bulk_saved"


class Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[int, Message]] = []

    def __call__(self, user_id: int, message: Message) -> bool:
        self.calls.append((user_id, message))
        return True


@pytest.fixture
def portal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, World, Sent]]:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        world = build_world(settings)
        let_admin_in(world)
        for name in ("anna", "bert", "carla"):
            give_receiver(world, name)
        yield client, world, sent


def get(world: World, task_id: int) -> Task:
    task = world.tasks.get(task_id)
    assert task is not None
    return task


def listed(page: str) -> list[int]:
    body = page.partition("<tbody>")[2].partition("</tbody>")[0]
    return [int(n) for n in re.findall(r'<a href="/tasks/([0-9]+)">', body)]


def bulk(
    client: TestClient,
    token: str,
    field: str,
    value: str,
    ids: list[int] | None = None,
    **extra: str,
) -> tuple[str, str]:
    """Vorschau und Bestätigen wie im Browser; liefert die Vorschau und das Ziel danach."""
    form: dict[str, object] = {
        "csrf_token": token, "field": field, "mode": "add", "value": value,
        "f_team": "Betrieb", **extra,
    }  # fmt: skip
    form.update({"all": "1"} if ids is None else {"id": [str(n) for n in ids]})
    preview = client.post("/tasks/list/bulk", data=form)
    assert preview.status_code == 200, preview.text
    if 'value="apply"' not in preview.text:
        return preview.text, ""
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    done = client.post(
        "/tasks/list/bulk",
        data={**form, "step": "apply", "signature": signature},
        follow_redirects=False,
    )
    assert done.status_code == 303, done.text
    return preview.text, done.headers["location"]


def refused(client: TestClient, token: str, field: str, value: str) -> str:
    form = {
        "csrf_token": token, "field": field, "mode": "add", "value": value,
        "f_team": "Betrieb", "all": "1",
    }  # fmt: skip
    answer = client.post("/tasks/list/bulk", data=form)
    assert answer.status_code == 400
    return answer.text


def audit(world: World) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Aufgabe%' ORDER BY id"
        ).fetchall()


# --- Liste und Filter -----------------------------------------------------------------------------


def test_filters(portal) -> None:
    client, w, _ = portal
    past, later = date(2020, 1, 2), date(2090, 1, 2)
    a = add_task(w, "Alpha", assignee_id=w.ids["anna"], due_on=past, priority="hoch")
    b = add_task(w, "Beta", assignee_id=w.ids["bert"], due_on=later, tenants="Mandant A")
    c = add_task(w, "Gamma", assignee_id=w.ids["bert"], status="in_arbeit", description="Alphabet")
    d = add_task(w, "Delta", due_on=past, status="erledigt", assignee_id=w.ids["anna"])
    e = add_task(w, "Ohne")
    add_task(w, "Fremd", team="Netz")
    as_user(client, "anna")

    def rows(query: str) -> set[int]:
        page = client.get(f"/tasks/list?team=betrieb{query}")
        assert page.status_code == 200
        return set(listed(page.text))

    assert rows("") == {a, b, c, d, e}
    assert rows("&status=in_arbeit") == {c}
    assert rows(f"&person={w.ids['bert']}") == {b, c}
    assert rows("&person=ohne") == {e}
    assert rows("&priority=hoch") == {a}
    # Erledigte sind nie überfällig.
    assert rows("&overdue=1") == {a}
    assert rows("&q=alpha") == {a, c}
    assert rows("&q=MANDANT%20a") == {b}
    assert rows(f"&q=%23{b}") == {b}
    assert rows(f"&q=a&person={w.ids['bert']}&status=offen") == {b}
    # Unbekannte Werte zählen wie „alle“.
    assert rows("&status=x&person=y&priority=z&overdue=2&page=99") == {a, b, c, d, e}
    page = client.get("/tasks/list?team=Betrieb&q=gibtesnicht").text
    assert "Keine Aufgabe passt zu den Filtern." in page
    assert 'href="/tasks/list?team=Betrieb">Filter zurücksetzen</a>' in page
    # Umschalter: Liste neben Zeilen und Kanban, der Knopf des Teams bleibt markiert.
    board = client.get("/tasks/board?team=Betrieb").text
    assert '<a class="button" href="/tasks/list?team=Betrieb">Liste</a>' in board
    assert '<a class="button" href="/tasks/board" aria-current="page">' in page


def test_archived_tasks_are_not_listed_and_long_lists_have_pages(portal) -> None:
    client, w, _ = portal
    old = add_task(w, "Alt", status="erledigt")
    with w.database.transaction() as conn:
        conn.execute("UPDATE tasks SET done_at = '2020-01-01T00:00:00Z' WHERE id = ?", (old,))
    ids = [add_task(w, f"Aufgabe {n}") for n in range(101)]
    token = as_user(client, "anna")
    first = client.get("/tasks/list?team=Betrieb&q=aufgabe").text
    second = client.get("/tasks/list?team=Betrieb&q=aufgabe&page=2").text
    assert (len(listed(first)), len(listed(second))) == (100, 1)
    assert set(listed(first) + listed(second)) == set(ids)
    assert 'href="/tasks/list?team=Betrieb&amp;q=aufgabe&amp;page=2"' in first
    # „alle Treffer“ gilt über die Seiten hinweg.
    _, location = bulk(client, token, "priority", "hoch", f_q="aufgabe")
    assert location == "/tasks/list?team=Betrieb&q=aufgabe&msg=bulk_saved"
    assert all(get(w, n).high for n in ids)
    assert not get(w, old).high


def test_restricted_people_see_their_team_only(portal) -> None:
    client, w, _ = portal
    mine, foreign = add_task(w, "Netz 1", team="Netz"), add_task(w, "Betrieb 1")
    token = as_user(client, "carla")
    page = client.get("/tasks/list?team=Betrieb").text
    assert listed(page) == [mine]
    assert "Betrieb 1" not in page
    form = {"csrf_token": token, "field": "priority", "value": "hoch", "f_team": "Betrieb"}
    answer = client.post("/tasks/list/bulk", data={**form, "id": str(foreign)})
    assert answer.status_code == 400
    assert "Keine Einträge ausgewählt" in answer.text
    assert not get(w, foreign).high


# --- Rechte ---------------------------------------------------------------------------------------


def test_viewers_cannot_change_but_leaders_can(portal) -> None:
    client, w, _ = portal
    task_id = add_task(w, "A")
    form = {"field": "priority", "value": "hoch", "f_team": "Betrieb", "id": str(task_id)}
    token = as_user(client, "bert")
    page = client.get("/tasks/list?team=Betrieb").text
    assert listed(page) == [task_id]
    assert 'action="/tasks/list/bulk"' not in page
    assert 'name="id"' not in page
    answer = client.post("/tasks/list/bulk", data={"csrf_token": token, **form})
    assert answer.status_code == 403
    # Leitung mit der Rolle „Nur-Lesen“: wie an der einzelnen Aufgabe, nur im eigenen Team.
    w.users.set_teams("bert", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",))
    other = add_task(w, "B", team="Netz")
    token = as_user(client, "bert")
    assert 'action="/tasks/list/bulk"' in client.get("/tasks/list?team=Betrieb").text
    assert 'action="/tasks/list/bulk"' not in client.get("/tasks/list?team=Netz").text
    assert bulk(client, token, "priority", "Hoch", [task_id])[1] == SAVED
    assert get(w, task_id).high
    form.update(csrf_token=token, f_team="Netz", id=str(other))
    answer = client.post("/tasks/list/bulk", data=form)
    assert "„Netz“ leitest du nicht" in answer.text
    assert 'value="apply"' not in answer.text
    answer = client.post(
        "/tasks/list/bulk", data={**form, "csrf_token": "falsch"}, follow_redirects=False
    )
    assert answer.status_code == 403
    assert not get(w, other).high


# --- Felder ---------------------------------------------------------------------------------------


def test_assignee_sends_one_bundled_message(portal) -> None:
    client, w, sent = portal
    due = date(2030, 1, 8)
    a = add_task(w, "Alpha", assignee_id=w.ids["anna"], due_on=due)
    b = add_task(w, "Beta", assignee_id=w.ids["admin"], priority="hoch")
    c = add_task(w, "Gamma", assignee_id=w.ids["bert"])
    add_helper(w, a, "bert")
    token = as_user(client, "anna")
    preview, location = bulk(client, token, "assignee", "Bert")
    assert location == SAVED
    assert "<strong>2</strong> ändern sich, 1 bleibt gleich" in preview
    assert "Alpha" in preview
    for task_id in (a, b, c):
        assert get(w, task_id).assignee_id == w.ids["bert"]
    # Dieselben Regeln wie beim Zuweisen: Wer verantwortlich war, wirkt danach mit.
    assert get(w, a).contributor_ids == (w.ids["anna"],)
    assert [e.field for e in w.tasks.events(c)] == ["created"]
    ((user_id, message),) = sent.calls
    assert (user_id, message.kind, message.owner) == (w.ids["bert"], KIND_ASSIGNED, "bert")
    assert message.title == "2 Aufgaben zugewiesen"
    assert message.intro == "anna hat dir 2 Aufgaben zugewiesen."
    (section,) = message.sections
    assert {line.text for line in section.lines} == {
        "Alpha (Sachgebiet Betrieb), fällig am 08.01.2030",
        "Beta (Sachgebiet Betrieb), ohne Fälligkeit, Priorität hoch",
    }
    # Titel stehen nie im Änderungsprotokoll.
    ((action, target),) = audit(w)
    assert action == "Aufgaben: Sammeländerung"
    assert target in {f"Verantwortlich: Bert (2): #{x}, #{y}" for x, y in ((a, b), (b, a))}

    # Eine einzelne Aufgabe: dieselbe Nachricht wie bei der Zuweisung; sich selbst: keine.
    sent.calls.clear()
    bulk(client, token, "assignee", "anna", [a, b])
    assert sent.calls == []
    bulk(client, token, "assignee", "bert", [a])
    assert [m.title for _, m in sent.calls] == ["Aufgabe zugewiesen: Alpha"]


def test_assignee_must_be_selectable_in_the_team(portal) -> None:
    client, w, sent = portal
    task_id = add_task(w, "Alpha", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    # carla gibt es, sie gehört aber nicht zum Team; dora war nie angemeldet, emil ist gesperrt.
    for name in ("carla", "dora", "emil"):
        preview, location = bulk(client, token, "assignee", name)
        assert location == ""
        assert "im Sachgebiet Betrieb nicht wählbar" in preview
    assert "keine Person oder nicht eindeutig" in refused(client, token, "assignee", "niemand")
    assert "Verantwortlich ist Pflicht" in refused(client, token, "assignee", "")
    page = client.get("/tasks/list?team=Betrieb").text
    names = page.partition('id="bulk-list-assignee">')[2].partition("</datalist>")[0]
    assert re.findall('value="([^"]+)"', names) == ["admin", "anna", "bert"]
    assert get(w, task_id).assignee_id == w.ids["anna"]
    assert sent.calls == []


def test_due_date_follows_the_rules_of_the_form(portal) -> None:
    client, w, _ = portal
    old, new = date(2030, 1, 31), date(2030, 3, 15)
    plain = add_task(w, "Alpha", due_on=old)
    monthly = add_task(w, "Beta", due_on=old, recurrence="monatlich")
    started = add_task(w, "Gamma", start_on=date(2030, 4, 1))
    token = as_user(client, "anna")
    preview, location = bulk(client, token, "due_on", "15.03.2030")
    assert location == SAVED
    assert "der Beginn (01.04.2030) liegt nach der Fälligkeit" in preview
    assert [get(w, n).due_on for n in (plain, monthly, started)] == [new, new, None]
    # Von Hand geändert: Der Tag im Monat richtet sich neu aus, der Verlauf nennt beide.
    assert get(w, monthly).recurrence_day == 15
    event = next(e for e in w.tasks.events(plain) if e.field == "due_on")
    assert (event.old_value, event.new_value, event.actor) == ("31.01.2030", "15.03.2030", "anna")
    preview, _ = bulk(client, token, "due_on", "")
    assert "eine wiederkehrende Aufgabe braucht eine Fälligkeit" in preview
    assert [get(w, n).due_on for n in (plain, monthly)] == [None, new]
    assert "error" in refused(client, token, "due_on", "31.02.2030")


def test_done_creates_successors_and_lifts_blocks(portal) -> None:
    client, w, sent = portal
    today = utc_now().astimezone(w.settings.display_timezone).date()
    weekly = add_task(
        w, "Alpha", due_on=today, recurrence="woechentlich", assignee_id=w.ids["bert"]
    )
    blocked = add_task(w, "Beta")
    waiting = add_task(w, "Gamma", team="Netz")
    for task_id, blockers in ((blocked, []), (waiting, [weekly])):
        w.tasks.set_blocked(get(w, task_id), "Grund", blockers, actor="anna", now=utc_now())
    token = as_user(client, "anna")
    preview, location = bulk(client, token, "status", "erledigt")
    assert location == SAVED
    assert "Status: erledigt" in preview
    assert [get(w, n).status for n in (weekly, blocked)] == ["erledigt", "erledigt"]
    assert not get(w, blocked).blocked
    assert not get(w, waiting).blocked
    successor = w.tasks.successor(weekly)
    assert successor is not None
    assert successor.due_on == today + timedelta(days=7)
    assert ("Aufgabe: Folgeaufgabe anlegen", f"#{weekly} → #{successor.id}") in audit(w)
    assert sent.calls == []
    # Wieder öffnen und erneut erledigen: keine zweite Folgeaufgabe.
    bulk(client, token, "status", "Offen", [weekly])
    assert get(w, weekly).done_at is None
    bulk(client, token, "status", "Erledigt", [weekly])
    with w.database.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM tasks WHERE follows_id = ?", (weekly,))
        assert count.fetchone()[0] == 1
    assert "Möglich sind: Offen, In Arbeit, Wartet, Erledigt" in refused(
        client, token, "status", "fertig"
    )
    assert "Möglich sind: normal, hoch" in refused(client, token, "priority", "egal")


def test_other_fields_stay(portal) -> None:
    client, w, _ = portal
    fields = {
        "description": "Text mit #tasks/1", "status": "wartet", "waiting_for": "Freigabe",
        "due_on": date(2030, 1, 8), "start_on": date(2030, 1, 2), "tenants": "Mandant A",
        "recurrence": "patchday:0", "assignee_id": w.ids["anna"],
        "contributor_ids": (w.ids["bert"],),
    }  # fmt: skip
    task_id = add_task(w, "Alpha", **fields)
    before = get(w, task_id)
    token = as_user(client, "anna")
    bulk(client, token, "priority", "hoch", [task_id])
    after = get(w, task_id)
    assert after.high
    for name in (*fields, "title", "team", "assigned_at", "recurrence_day"):
        assert getattr(after, name) == getattr(before, name), name
    assert [e.field for e in w.tasks.events(task_id)] == ["created"]
    assert day(date(2030, 1, 8)) in client.get("/tasks/list?team=Betrieb").text

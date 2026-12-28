"""Seite einer Aufgabe: Kopf und Reiter.

Im Kopf stehen Titel, Marken, Aktionen sowie Status, Zuweisung und Fortschritt; darunter die
Reiter „Aufgabe“ (Beschreibung, Checkliste, Kommentare), „Angaben“, „Verweise“ und „Verlauf“.
Jede frühere Sprungmarke ist die Kennung eines Reiters oder liegt in einem; ein Reiter zeigt
niemandem ein Formular, das er nicht absenden darf.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now

from ..conftest import base_env, make_client
from .helpers import World, add_helper, add_task, as_user, build_world


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def panels(page: str) -> dict[str, str]:
    """Kennung eines Reiters → HTML seines Bereichs."""
    parts = re.split(r'<div class="tab-panel" id="([a-z-]+)" data-tab-panel>', page)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def tabs(page: str) -> list[tuple[str, str]]:
    """Reiter in ihrer Reihenfolge: Kennung und Zähler („“ ohne Zähler)."""
    nav = re.search(r"<nav class=\"page-tabs\" data-tabs.*?</nav>", page, re.S)
    assert nav is not None
    return [
        (key, count or "")
        for key, count in re.findall(
            r'href="#([a-z-]+)"[^>]*>[^<]*(?:<span class="tab-count">(\d+)</span>)?', nav.group(0)
        )
    ]


def posts(html: str, task_id: int) -> set[str]:
    """Ziele der Formulare in einem Stück Seite, ohne das Präfix der Aufgabe und Nummern."""
    found = re.findall(rf'<form method="post" action="/tasks/{task_id}(/[^"]*)"', html)
    return {re.sub(r"/\d+", "/N", target) for target in found}


def filled(world: tuple[TestClient, World]) -> int:
    """Aufgabe von anna mit Checkliste, Kommentar, Mitwirkendem und vermerktem Ticket."""
    client, w = world
    task = add_task(
        w, "Patchfenster vorbereiten", assignee_id=w.ids["anna"], description="Vorher sichern."
    )
    token = as_user(client, "anna")
    for path, data in (
        ("checklist", {"text": "Sicherung prüfen"}),
        ("comments", {"text": "Erledige ich morgen."}),
        ("tickets", {"number": "123456"}),
        ("contributors", {"user": str(w.ids["bert"])}),
    ):
        answer = client.post(
            f"/tasks/{task}/{path}", data={"csrf_token": token, **data}, follow_redirects=False
        )
        assert answer.status_code == 303, path
    return task


def test_head_then_tabs_with_the_work_in_front(world) -> None:
    client, w = world
    task = filled(world)
    page = client.get(f"/tasks/{task}").text
    events = len(w.tasks.events(task))
    assert tabs(page) == [
        ("aufgabe", ""),
        ("angaben", ""),
        ("verweise", "1"),
        ("verlauf", str(events)),
    ]
    assert '<a id="tab-aufgabe" href="#aufgabe" data-tab-selected>' in page
    assert "/-/static/tabs.js" in page
    head, rest = page.split('<nav class="page-tabs"', 1)
    # Im Kopf: Titel, Aktionen, Status und Zuweisung; nichts davon steht weiter unten noch einmal.
    assert "<h1>Patchfenster vorbereiten" in head
    for target in ("/status", "/assign"):
        assert head.count(f'action="/tasks/{task}{target}"') == 1, target
        assert f'action="/tasks/{task}{target}"' not in rest, target
    assert f'href="/tasks/{task}/edit">Bearbeiten</a>' in head
    assert "Bearbeiten</a>" not in rest
    # Was die Auswahl schon zeigt, steht nicht zusätzlich als Marke.
    assert '<span class="pill">Offen</span>' not in head
    assert "Verantwortlich: " not in head
    parts = panels(page)
    assert list(parts) == ["aufgabe", "angaben", "verweise", "verlauf"]
    front = parts["aufgabe"]
    assert front.index("<h2>Beschreibung</h2>") < front.index('id="checkliste"')
    assert front.index('id="checkliste"') < front.index('id="kommentare"')
    assert "Sicherung prüfen" in front
    assert "Erledige ich morgen." in front
    # Keine Kennung zweimal: Sprungmarken und Feldnamen bleiben eindeutig.
    ids = re.findall(r'\sid="([^"]+)"', page)
    assert sorted(ids) == sorted(set(ids))


def test_every_former_anchor_is_a_tab_or_lies_in_one(world) -> None:
    client, w = world
    task = filled(world)
    add_helper(w, task, "carla")
    w.tasks.set_blocked(w.tasks.get(task), "Ersatzteil fehlt", [], actor="anna", now=utc_now())
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    parts = panels(page)
    where = {
        "checkliste": "aufgabe",
        "kommentare": "aufgabe",
        "mitwirkende": "angaben",
        "blockiert": "angaben",
        "tickets": "verweise",
    }
    for anchor, tab in where.items():
        assert f'id="{anchor}"' in parts[tab], anchor
    # „Fortschritt“ steht im Kopf über den Reitern: Der Sprung lässt den Reiter stehen.
    assert 'id="fortschritt"' in page.split('<nav class="page-tabs"', 1)[0]
    # Der Hinweis im Kopf führt zum Formular im Reiter „Angaben“.
    assert '<a href="#blockiert">ändern oder aufheben</a>' in page


def test_recurrence_and_origin_stay_reachable(world) -> None:
    client, w = world
    task = add_task(
        w,
        "Monatsbericht",
        assignee_id=w.ids["anna"],
        recurrence="monatlich",
        due_on=date.today() + timedelta(days=7),
    )
    as_user(client, "anna")
    details = panels(client.get(f"/tasks/{task}").text)["angaben"]
    assert 'id="wiederholung"' in details
    assert f'action="/tasks/{task}/recurrence/stop"' in details


def selected(page: str) -> list[str]:
    """Kennung des Reiters, der ohne Sprungziel vorn steht."""
    return re.findall(r'href="#([a-z]+)" data-tab-selected', page)


def test_every_redirect_keeps_the_page_on_top_with_message_and_tab(world, monkeypatch) -> None:
    """Nach jedem Speichern: kein Sprungziel, die Meldung über dem Kopf, der Reiter des
    Formulars vorn. ``limit`` und ``empty`` kommen aus mehreren Formularen; ihren Reiter nennt
    ``?tab=``."""
    client, w = world
    task = add_task(
        w,
        "Patchen",
        assignee_id=w.ids["anna"],
        recurrence="monatlich",
        due_on=date.today() + timedelta(days=7),
    )
    token = as_user(client, "anna")
    home = f"/tasks/{task}"
    bert = str(w.ids["bert"])

    def send(path: str, expected: str, tab: str, **data: str) -> str:
        answer = client.post(
            f"{home}/{path}", data={"csrf_token": token, **data}, follow_redirects=False
        )
        assert answer.status_code == 303, path
        target = answer.headers["location"]
        query = f"?tab={tab}&msg={expected}" if tab else f"?msg={expected}"
        assert target == home + query, path
        page = client.get(target).text
        assert selected(page) == [tab or "aufgabe"], path
        assert page.index('role="status"') < page.index('<section class="card task-head">'), path
        return page

    def number(page: str, pattern: str) -> str:
        found = re.search(pattern, page)
        assert found is not None, pattern
        return found.group(1)

    # Kopf: Status, Zuweisung, Fortschritt.
    send("status", "status", "", status="in_arbeit")
    send("assign", "assigned", "", assignee=str(w.ids["anna"]))
    send("progress", "progress", "", progress="30")
    # Reiter „Aufgabe“: Checkliste und Kommentare.
    send("checklist", "empty", "", text=" ")
    page = send("checklist", "item_added", "", text="Sicherung prüfen")
    item = number(page, rf'action="{home}/checklist/(\d+)/delete"')
    send(f"checklist/{item}/delete", "item_deleted", "")
    send("checklist/from-template", "preset_missing", "", preset="999")
    send("after-tickets", "after_saved", "", after="pruefung")
    send("comments", "empty", "", text=" ")
    page = send("comments", "comment_added", "", text="Erledige ich morgen.")
    comment = number(page, rf'action="{home}/comments/(\d+)/delete"')
    send(f"comments/{comment}/delete", "comment_deleted", "")
    # Reiter „Angaben“: Mitwirkende, Blockade, Wiederholung.
    send("contributors", "contributor_added", "angaben", user=bert)
    send("contributors", "contributor_same", "angaben", user=bert)
    send(f"contributors/{bert}/remove", "contributor_removed", "angaben")
    send("blocked", "blocked_reason", "angaben", reason=" ")
    send("blocked", "blocked_missing", "angaben", reason="Teil fehlt", blockers="99999")
    send("blocked", "blocked", "angaben", reason="Teil fehlt")
    send("blocked", "unblocked", "angaben", action="unblock")
    send("recurrence/stop", "recurrence_stopped", "angaben")
    # Reiter „Verweise“: Tickets.
    send("tickets", "ticket_invalid", "verweise", number="abc")
    send("tickets", "ticket_noted", "verweise", number="123456")
    send("tickets", "ticket_same", "verweise", number="123456")
    monkeypatch.setattr("infraportal.tasks.repositories.tickets.MAX_TICKETS", 1)
    send("tickets", "limit", "verweise", number="123457")
    send("tickets/123456/delete", "ticket_removed", "verweise")


@pytest.mark.parametrize(
    ("query", "front"),
    [
        ("", "aufgabe"),
        ("?msg=saved", "aufgabe"),
        ("?tab=angaben", "angaben"),
        ("?tab=verlauf&msg=saved", "verlauf"),
        # Unbekanntes und ein Reiter, den es für diese Aufgabe nicht gibt: der erste.
        ("?tab=verweise", "aufgabe"),
        ("?tab=kommentare", "aufgabe"),
        ("?tab=%22%3E%3Cb%3E", "aufgabe"),
    ],
)
def test_tab_in_the_address_is_checked_against_the_tabs_of_the_page(
    world, query: str, front: str
) -> None:
    client, w = world
    task = add_task(w, "Patchen", assignee_id=w.ids["anna"])
    as_user(client, "bert")
    page = client.get(f"/tasks/{task}{query}").text
    assert [key for key, _ in tabs(page)] == ["aufgabe", "angaben", "verlauf"]
    assert selected(page) == [front]
    assert "<b>" not in page


def test_ticking_an_item_stays_at_the_checklist(world) -> None:
    """Abhaken und Sortieren melden nichts; die Seite bleibt an der Checkliste."""
    client, _ = world
    task = filled(world)
    token = as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    found = re.search(rf'action="/tasks/{task}/checklist/(\d+)/toggle"', page)
    assert found is not None
    answer = client.post(
        f"/tasks/{task}/checklist/{found.group(1)}/toggle",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.headers["location"] == f"/tasks/{task}#checkliste"


def test_history_is_folded_until_the_script_makes_it_a_tab(world) -> None:
    """Ohne Skript stehen alle Bereiche untereinander: Der Verlauf bleibt zugeklappt."""
    client, _ = world
    task = filled(world)
    page = client.get(f"/tasks/{task}").text
    history = panels(page)["verlauf"]
    assert '<details class="history-fold" data-open-as-tab>' in history
    assert history.index("<details") < history.index("<table")
    assert history.index("</table>") < history.index("</details>")
    assert "/tasks/static/task.js" in page


def test_no_tab_offers_a_form_the_reader_may_not_send(world) -> None:
    client, w = world
    task = filled(world)
    other = add_task(w, "Ohne bert", assignee_id=w.ids["anna"])
    own = add_task(w, "Von bert", assignee_id=w.ids["bert"])
    # anna schreibt: alle Formulare, jedes in seinem Bereich.
    page = client.get(f"/tasks/{task}").text
    head = page.split('<nav class="page-tabs"', 1)[0]
    parts = panels(page)
    assert posts(head, task) == {"/status", "/assign"}
    assert posts(parts["aufgabe"], task) == {
        "/checklist",
        "/checklist/N/toggle",
        "/checklist/N/delete",
        "/comments",
        "/comments/N/delete",
    }
    # Im Sachgebiet ist außer bert niemand wählbar: Das Formular zum Hinzufügen entfällt.
    assert posts(parts["angaben"], task) == {"/contributors/N/remove", "/blocked"}
    assert "ist keine weitere Person wählbar" in parts["angaben"]
    assert posts(parts["verweise"], task) == {"/tickets", "/tickets/N/delete"}
    assert posts(parts["verlauf"], task) == set()

    as_user(client, "bert")
    # Nur-Lesen, wirkt mit: abhaken, kommentieren, Ticket vermerken; kein Status, keine
    # Zuweisung, keine Blockade, keine Mitwirkenden. Der Fortschritt kommt aus der Checkliste.
    page = client.get(f"/tasks/{task}").text
    head = page.split('<nav class="page-tabs"', 1)[0]
    parts = panels(page)
    assert posts(head, task) == set()
    assert "Du wirkst an der Aufgabe mit" in head
    assert '<span class="pill">Offen</span>' in head
    assert "Verantwortlich: anna" in head
    assert posts(parts["aufgabe"], task) == {"/checklist/N/toggle", "/comments"}
    assert posts(parts["angaben"], task) == set()
    assert 'id="blockiert"' not in page
    assert posts(parts["verweise"], task) == {"/tickets", "/tickets/N/delete"}
    assert "Bearbeiten</a>" not in page
    assert "Löschen</a>" not in page

    # Nur-Lesen, verantwortlich: dazu Status, Fortschritt (ohne Checkliste) und Blockade.
    page = client.get(f"/tasks/{own}").text
    head = page.split('<nav class="page-tabs"', 1)[0]
    parts = panels(page)
    assert posts(head, own) == {"/status", "/progress"}
    assert "Du bist für die Aufgabe verantwortlich" in head
    assert posts(parts["angaben"], own) == {"/blocked"}

    # Nur-Lesen, nicht beteiligt: kein einziges Formular, kein leerer Reiter.
    page = client.get(f"/tasks/{other}").text
    assert f'action="/tasks/{other}' not in page
    assert tabs(page) == [("aufgabe", ""), ("angaben", ""), ("verlauf", "1")]
    for key, html in panels(page).items():
        assert "<h2" in html, key


def test_done_task_has_no_progress_and_no_blocking_form(world) -> None:
    client, w = world
    task = add_task(w, "Fertig", assignee_id=w.ids["anna"], status="erledigt")
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    assert f'action="/tasks/{task}/progress"' not in page
    assert f'action="/tasks/{task}/blocked"' not in page
    assert "Eine erledigte Aufgabe ist nicht blockiert." in panels(page)["angaben"]
    assert "erledigt zählt als 100 %" in page


def test_hints_stand_above_their_field(world) -> None:
    """Ein Hinweis steht im Feldnamen über dem Feld, nicht als Absatz darunter."""
    client, _ = world
    task = filled(world)
    page = client.get(f"/tasks/{task}").text
    assert not re.search(r'</(?:select|textarea)>\s*<p[^>]*class="hint"', page)
    assert not re.search(r'<input type="text"[^>]*>\s*<p[^>]*class="hint"', page)
    assert not re.search(r'</div>\s*<p id="[a-z-]+-hint" class="hint"', page)

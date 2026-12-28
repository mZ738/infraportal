"""Seit 3.65.0: Aufgaben „blockiert“.

Schalter bei „Offen“ und „In Arbeit“ mit Pflicht-Grund und wahlweise
Aufgaben, von denen die Blockade abhängt; sind diese alle erledigt, hebt das Portal sie selbst
auf (Kommentar des Portals). Gelb in allen Übersichten, Grund auf der Karte, Filter im Board.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import (
    PORTAL_AUTHOR,
    STATUS_DONE,
    STATUS_WAITING,
    STATUS_WORKING,
    BlockError,
    Task,
)

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def _get(w: World, task_id: int) -> Task:
    task = w.tasks.get(task_id)
    assert task is not None
    return task


def _block(client: TestClient, token: str, task_id: int, **fields: str) -> str:
    answer = client.post(
        f"/tasks/{task_id}/blocked",
        data={"csrf_token": token, "reason": "", "blockers": "", "action": "", **fields},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    return answer.headers["location"]


def test_blockieren_zeigt_gelb_und_grund_in_allen_uebersichten(world) -> None:
    client, w = world
    anna = w.ids["anna"]
    lieferant = add_task(w, "Lieferant liefert Netzteile", assignee_id=anna)
    task = add_task(w, "Server tauschen", assignee_id=anna)
    token = as_user(client, "anna")
    location = _block(client, token, task, reason="Ersatzteil fehlt", blockers=f"#{lieferant}")
    assert "msg=blocked" in location
    found = _get(w, task)
    assert found.blocked
    assert found.blocked_reason == "Ersatzteil fehlt"
    assert found.blocker_ids == (lieferant,)

    board = client.get("/tasks/board?team=Betrieb&view=kanban").text
    assert 'task-card blocked"' in board or "task-card blocked " in board
    assert "<strong>Blockiert:</strong> Ersatzteil fehlt" in board
    # Der Verweis auf die abhängige Aufgabe steht mit Namen da.
    assert "abhängig von Lieferant liefert Netzteile" in board
    assert 'nur blockierte <span class="muted">(1)</span>' in board
    only = client.get("/tasks/board?team=Betrieb&view=kanban&blocked=1").text
    assert "Server tauschen" in only
    assert "Lieferant liefert Netzteile</a>" not in only

    mine = client.get("/tasks/").text
    assert '<tr class="blocked">' in mine
    assert "Ersatzteil fehlt" in mine
    page = client.get(f"/tasks/{task}").text
    # Der Grund steht gleich hinter dem Wort.
    assert "<strong>Blockiert:</strong> Ersatzteil fehlt" in page
    assert f'href="/tasks/{lieferant}">Lieferant liefert Netzteile</a>' in page
    timeline = client.get("/tasks/timeline?team=Betrieb").text
    assert "<strong>Blockiert:</strong> Ersatzteil fehlt" in timeline  # ohne Datum
    dated = add_task(w, "Mit Termin", assignee_id=anna, due_on=date.today())
    w.tasks.set_blocked(_get(w, dated), "Termin fehlt", [], actor="anna", now=utc_now())
    timeline = client.get("/tasks/timeline?team=Betrieb").text
    assert "<strong>blockiert</strong>: Termin fehlt" in timeline


def test_alle_abhaengigen_erledigt_hebt_die_blockade_auf(world) -> None:
    _, w = world
    anna = w.ids["anna"]
    first = add_task(w, "Freigabe holen", assignee_id=anna)
    second = add_task(w, "Firewall-Regel", assignee_id=anna)
    task = add_task(w, "Dienst umziehen", assignee_id=anna)
    w.tasks.set_blocked(_get(w, task), "wartet auf Vorarbeiten", [first, second],
                        actor="anna", now=utc_now())  # fmt: skip
    w.tasks.set_status(_get(w, first), STATUS_DONE, "", actor="anna", now=utc_now())
    assert _get(w, task).blocked  # eine fehlt noch
    w.tasks.set_status(_get(w, second), STATUS_DONE, "", actor="anna", now=utc_now())
    freed = _get(w, task)
    assert not freed.blocked
    assert freed.blocker_ids == ()
    comment = w.tasks.comments(task)[-1]
    assert comment.author_name == PORTAL_AUTHOR
    assert comment.text.startswith(f"Blockade aufgehoben: #tasks/{first}, #tasks/{second}")
    assert "Grund war: wartet auf Vorarbeiten" in comment.text
    events = [(e.field, e.new_value) for e in w.tasks.events(task)]
    assert ("blocked", "aufgehoben") in events


def test_aufheben_ueber_einen_fremden_sachgebiet_hinweg(world) -> None:
    """carla (eingeschränkt auf Netz) erledigt ihre Aufgabe; die blockierte liegt in Betrieb.
    Das Erledigen darf nicht an der Sachgebiets-Einschränkung scheitern."""
    client, w = world
    netz = add_task(w, "VLAN anlegen", team="Netz", assignee_id=w.ids["carla"])
    betrieb = add_task(w, "Server anbinden", assignee_id=w.ids["anna"])
    w.tasks.set_blocked(_get(w, betrieb), "VLAN fehlt", [netz], actor="anna", now=utc_now())
    token = as_user(client, "carla")
    answer = client.post(
        f"/tasks/{netz}/status",
        data={"csrf_token": token, "status": STATUS_DONE, "waiting_for": "", "back": ""},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert _get(w, netz).status == STATUS_DONE
    assert not _get(w, betrieb).blocked


def test_wartet_behaelt_die_blockade_erledigt_hebt_sie_auf(world) -> None:
    client, w = world
    task = add_task(w, "Zertifikat", assignee_id=w.ids["anna"])
    w.tasks.set_blocked(_get(w, task), "Antrag offen", [], actor="anna", now=utc_now())
    w.tasks.set_status(_get(w, task), STATUS_WORKING, "", actor="anna", now=utc_now())
    assert _get(w, task).blocked  # „In Arbeit“ bleibt blockierbar
    # „Wartet“ lässt die Blockade stehen.
    w.tasks.set_status(_get(w, task), STATUS_WAITING, "Rückruf", actor="anna", now=utc_now())
    assert _get(w, task).blocked
    w.tasks.set_blocked(_get(w, task), "Antrag beim Einkauf", [], actor="anna", now=utc_now())
    assert _get(w, task).blocked_reason == "Antrag beim Einkauf"
    w.tasks.set_status(_get(w, task), STATUS_DONE, "", actor="anna", now=utc_now())
    assert not _get(w, task).blocked
    # Frei kombinierbar: auch eine wartende Aufgabe lässt sich neu blockieren.
    other = add_task(w, "Rückruf", assignee_id=w.ids["anna"])
    w.tasks.set_status(_get(w, other), STATUS_WAITING, "Kunde", actor="anna", now=utc_now())
    w.tasks.set_blocked(_get(w, other), "Testumgebung fehlt", [], actor="anna", now=utc_now())
    assert _get(w, other).blocked
    # Erledigt: nicht blockierbar.
    with pytest.raises(BlockError) as error:
        w.tasks.set_blocked(_get(w, task), "doch", [], actor="anna", now=utc_now())
    assert error.value.code == "blocked_state"
    as_user(client, "anna")
    page = client.get(f"/tasks/{task}").text
    assert "Eine erledigte Aufgabe ist nicht blockiert." in page
    assert "<strong>Wartet:</strong> Der Ball liegt woanders" in client.get(f"/tasks/{other}").text


def test_pruefungen_grund_selbst_ring_unsichtbar(world) -> None:
    client, w = world
    anna = w.ids["anna"]
    a = add_task(w, "A", assignee_id=anna)
    b = add_task(w, "B", assignee_id=anna)
    netz = add_task(w, "Nur Netz", team="Netz", assignee_id=w.ids["carla"])
    w.tasks.set_blocked(_get(w, b), "wartet auf A", [a], actor="anna", now=utc_now())
    token = as_user(client, "anna")
    assert "msg=blocked_reason" in _block(client, token, a, reason="  ", blockers=str(b))
    assert "msg=blocked_self" in _block(client, token, a, reason="x", blockers=str(a))
    assert "msg=blocked_ring" in _block(client, token, a, reason="x", blockers=str(b))
    assert "msg=blocked_missing" in _block(client, token, a, reason="x", blockers="99999")
    assert "msg=blocked_many" in _block(
        client, token, a, reason="x", blockers=",".join(str(n) for n in range(1, 13))
    )
    # bert ist auf Betrieb eingeschränkt und sieht die Aufgabe in Netz nicht.
    task_b = add_task(w, "Berts Aufgabe", assignee_id=w.ids["bert"])
    token = as_user(client, "bert")
    assert "msg=blocked_missing" in _block(client, token, task_b, reason="x", blockers=str(netz))
    # Nur-Lesen darf an eigener Aufgabe blockieren und aufheben (wie den Status ändern).
    assert "msg=blocked" in _block(client, token, task_b, reason="Wartet auf Termin")
    assert "msg=unblocked" in _block(client, token, task_b, action="unblock")
    assert not _get(w, task_b).blocked


def test_fremde_aufgabe_ohne_recht_wird_abgelehnt(world) -> None:
    client, w = world
    task = add_task(w, "Annas Aufgabe", assignee_id=w.ids["anna"])
    token = as_user(client, "bert")
    answer = client.post(
        f"/tasks/{task}/blocked",
        data={"csrf_token": token, "reason": "x", "blockers": "", "action": ""},
        follow_redirects=False,
    )
    assert answer.status_code == 403
    assert not _get(w, task).blocked

"""Seit 4.14.0: den Text eines Punkts der Checkliste nachträglich ändern.

Auf der Seite der Aufgabe steht am Punkt „bearbeiten“; die Seite lädt mit ``?edit=<Punkt>`` und
zeigt den Text im Feld, mit „Speichern“ und „Abbrechen“. Es darf, wer die Checkliste pflegt
(Rolle „Benutzer“ oder Leitung des Sachgebiets). Haken, Platz und ein gebundenes Ticket bleiben.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.models import MAX_ITEM
from infraportal.web.common import assignee_post

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world

ACTION = "Aufgabe: Punkt ändern"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def _task(w: World, *texts: str, **fields: object) -> int:
    task_id = add_task(w, "Umzug Serverraum", **fields)
    for text in texts:
        w.tasks.add_item(task_id, text, now=utc_now())
    return task_id


def _edit(client: TestClient, task_id: int, item_id: int, token: str, text: str):
    return client.post(
        f"/tasks/{task_id}/checklist/{item_id}/edit",
        data={"csrf_token": token, "text": text},
        follow_redirects=False,
    )


def _changes(w: World) -> list[str]:
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT target FROM audit_log WHERE action = ? ORDER BY id", (ACTION,)
        ).fetchall()
    return [row[0] for row in rows]


def test_text_aendern_laesst_haken_und_platz(world) -> None:
    client, w = world
    task_id = _task(w, "Kabel bestellen", "Schrank aufbauen", "Abnahme")
    first, second, third = w.tasks.checklist(task_id)
    w.tasks.toggle_item(task_id, second.id, now=utc_now())
    token = as_user(client, "anna")

    answer = _edit(client, task_id, second.id, token, "  Schrank   aufbauen und erden ")
    assert answer.status_code == 303
    # Oben bei der Meldung, Reiter „Aufgabe“ vorn: kein Sprungziel, kein ?tab=.
    assert answer.headers["location"] == f"/tasks/{task_id}?msg=item_saved"
    assert "Der Punkt wurde geändert." in client.get(answer.headers["location"]).text

    items = w.tasks.checklist(task_id)
    assert [(item.id, item.text, item.done) for item in items] == [
        (first.id, "Kabel bestellen", False),
        (second.id, "Schrank aufbauen und erden", True),
        (third.id, "Abnahme", False),
    ]
    assert [item.position for item in items] == [first.position, second.position, third.position]
    assert _changes(w) == [f"#{task_id}: „Schrank aufbauen“ → „Schrank aufbauen und erden“"]
    # Der Fortschritt ist derselbe: nichts Neues im Verlauf der Aufgabe.
    assert w.tasks.get(task_id).percent == 33


def test_unveraenderter_text_schreibt_nichts(world) -> None:
    client, w = world
    task_id = _task(w, "Kabel bestellen")
    (item,) = w.tasks.checklist(task_id)
    before = w.tasks.get(task_id).updated_at
    events = w.tasks.events(task_id)
    token = as_user(client, "anna")

    answer = _edit(client, task_id, item.id, token, " Kabel  bestellen ")
    assert answer.headers["location"] == f"/tasks/{task_id}?msg=item_same"
    assert "Der Punkt ist unverändert." in client.get(answer.headers["location"]).text
    assert _changes(w) == []
    assert w.tasks.events(task_id) == events
    assert w.tasks.get(task_id).updated_at == before


@pytest.mark.parametrize("text", ["", "   ", "x" * (MAX_ITEM + 1)])
def test_leer_oder_zu_lang_bleibt_im_feld(world, text: str) -> None:
    client, w = world
    task_id = _task(w, "Kabel bestellen")
    (item,) = w.tasks.checklist(task_id)
    token = as_user(client, "anna")

    answer = _edit(client, task_id, item.id, token, text)
    assert answer.status_code == 303
    assert answer.headers["location"] == f"/tasks/{task_id}?edit={item.id}&msg=empty"
    page = client.get(answer.headers["location"]).text
    assert "Nicht gespeichert: Der Text war leer oder zu lang." in page
    assert 'id="field-item-edit"' in page
    assert w.tasks.checklist(task_id)[0].text == "Kabel bestellen"
    assert _changes(w) == []


def test_genau_die_groesste_laenge_geht(world) -> None:
    client, w = world
    task_id = _task(w, "Kabel bestellen")
    (item,) = w.tasks.checklist(task_id)
    token = as_user(client, "anna")
    assert (
        "msg=item_saved"
        in _edit(client, task_id, item.id, token, "x" * MAX_ITEM).headers["location"]
    )
    assert w.tasks.checklist(task_id)[0].text == "x" * MAX_ITEM
    # Im Änderungsprotokoll stehen beide Texte gekürzt.
    (target,) = _changes(w)
    assert target == f"#{task_id}: „Kabel bestellen“ → „{'x' * 59}…“"


def test_punkt_einer_anderen_aufgabe_und_unbekannter_punkt(world) -> None:
    client, w = world
    task_id = _task(w, "Kabel bestellen")
    other_id = _task(w, "Fremder Punkt")
    (foreign,) = w.tasks.checklist(other_id)
    token = as_user(client, "anna")

    assert _edit(client, task_id, foreign.id, token, "Geändert").status_code == 404
    assert _edit(client, task_id, foreign.id, token, "").status_code == 404
    assert _edit(client, task_id, foreign.id + 50, token, "Geändert").status_code == 404
    assert _edit(client, 9999, foreign.id, token, "Geändert").status_code == 404
    assert w.tasks.checklist(other_id)[0].text == "Fremder Punkt"
    assert _changes(w) == []


def test_ohne_csrf_token_abgewiesen(world) -> None:
    client, w = world
    task_id = _task(w, "Kabel bestellen")
    (item,) = w.tasks.checklist(task_id)
    as_user(client, "anna")
    assert _edit(client, task_id, item.id, "falsch", "Geändert").status_code == 403
    assert w.tasks.checklist(task_id)[0].text == "Kabel bestellen"


def test_nur_lesen_auch_als_verantwortliche_person_nicht(world) -> None:
    """bert (Nur-Lesen) hakt an seiner Aufgabe ab, pflegt die Checkliste aber nicht."""
    client, w = world
    task_id = _task(w, "Kabel bestellen", assignee_id=w.ids["bert"])
    (item,) = w.tasks.checklist(task_id)
    token = as_user(client, "bert")

    assert not assignee_post(f"/tasks/{task_id}/checklist/{item.id}/edit")
    assert _edit(client, task_id, item.id, token, "Geändert").status_code == 403
    page = client.get(f"/tasks/{task_id}?edit={item.id}").text
    assert 'id="field-item-edit"' not in page
    assert f"?edit={item.id}" not in page
    assert w.tasks.checklist(task_id)[0].text == "Kabel bestellen"


def test_fremdes_sachgebiet_ist_nicht_zu_finden(world) -> None:
    """carla ist auf „Netz“ eingeschränkt: Die Aufgabe aus „Betrieb“ gibt es für sie nicht."""
    client, w = world
    task_id = _task(w, "Kabel bestellen")
    (item,) = w.tasks.checklist(task_id)
    token = as_user(client, "carla")
    assert _edit(client, task_id, item.id, token, "Geändert").status_code == 404
    assert w.tasks.checklist(task_id)[0].text == "Kabel bestellen"
    assert _changes(w) == []


def test_leitung_des_sachgebiets_darf_nur_dort(world) -> None:
    """bert leitet „Betrieb“: dort ändert er den Punkt, an einer Aufgabe aus „Netz“ nicht."""
    client, w = world
    w.users.set_teams("bert", ("Betrieb", "Netz"), restricted=False, leads=("Betrieb",))
    own = _task(w, "Kabel bestellen")
    other = _task(w, "Raum buchen", team="Netz")
    (mine,) = w.tasks.checklist(own)
    (theirs,) = w.tasks.checklist(other)
    token = as_user(client, "bert")

    assert _edit(client, own, mine.id, token, "Kabel abholen").status_code == 303
    assert w.tasks.checklist(own)[0].text == "Kabel abholen"
    assert _edit(client, other, theirs.id, token, "Geändert").status_code == 403
    assert w.tasks.checklist(other)[0].text == "Raum buchen"


def test_ticketpunkt_bleibt_am_ticket(world) -> None:
    client, w = world
    task_id = _task(w)
    assert w.tasks.add_ticket_item(task_id, 123456, "Ticket #123456: Drucker", now=utc_now())
    (item,) = w.tasks.checklist(task_id)
    assert item.ticket == 123456
    token = as_user(client, "anna")

    assert _edit(client, task_id, item.id, token, "Drucker im Lager tauschen").status_code == 303
    (after,) = w.tasks.checklist(task_id)
    assert (after.text, after.ticket, after.done) == ("Drucker im Lager tauschen", 123456, False)


def test_seite_zeigt_feld_nur_am_gewaehlten_punkt(world) -> None:
    client, w = world
    task_id = _task(w, "Kabel <bestellen>", "Schrank aufbauen")
    first, second = w.tasks.checklist(task_id)
    as_user(client, "anna")

    plain = client.get(f"/tasks/{task_id}").text
    assert 'id="field-item-edit"' not in plain
    for item in (first, second):
        assert f'href="/tasks/{task_id}?edit={item.id}"' in plain

    page = client.get(f"/tasks/{task_id}?edit={first.id}").text
    assert f'action="/tasks/{task_id}/checklist/{first.id}/edit"' in page
    assert 'name="text" value="Kabel &lt;bestellen&gt;" maxlength="200" required' in page
    assert f'<a class="button" href="/tasks/{task_id}#checkliste">Abbrechen</a>' in page
    # Am Punkt im Feld stehen keine Werkzeuge, am anderen schon.
    assert f"/checklist/{first.id}/delete" not in page
    assert f"/checklist/{first.id}/toggle" not in page
    assert f"/checklist/{second.id}/delete" in page
    assert f'href="/tasks/{task_id}?edit={second.id}"' in page

    # Unbekannter oder unlesbarer Wert: die Seite wie sonst.
    for raw in ("999999", "x", f"{first.id}x"):
        assert 'id="field-item-edit"' not in client.get(f"/tasks/{task_id}?edit={raw}").text

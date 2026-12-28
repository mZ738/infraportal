"""Seit 3.51.0: Ticketnummern von Hand an einer Aufgabe vermerken.

Bis dahin stand an einer Aufgabe nur, was das Portal selbst angelegt hat. Ein Ticket, das
außerhalb des Portals entstand, lässt sich jetzt mit seiner Nummer vermerken. Wie viele
Stellen sie hat, sagen seit 5.0.0 zwei Einstellungen.
Das Portal legt dabei nichts an und fragt Azure DevOps nicht. Vermerken darf, wer an der
Aufgabe arbeiten darf: Rolle „Benutzer“, die verantwortliche Person und Mitwirkende.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.runtime_settings import SettingsStore, resolve_settings
from infraportal.tasks.models import (
    FIELD_TICKET_NOTED,
    FIELD_TICKET_REMOVED,
    MAX_TICKETS,
    LimitError,
    TicketDigits,
)
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login, make_client
from ..tickets.test_tickets import FakeAzure
from .helpers import World, add_helper, add_task, as_user, build_world

AZDO = "https://devops.example.test/sammlung"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def post(client: TestClient, token: str, path: str, **data: str):
    return client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)


def numbers(world: World, task_id: int) -> list[int]:
    return [ticket.number for ticket in world.tasks.noted_tickets(task_id)]


def audit(world: World) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Aufgabe: Ticket%' ORDER BY id"
        ).fetchall()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("123456", 123456),
        (" 123456 ", 123456),
        ("#654321", 654321),
        ("12345", None),
        ("1234567", None),
        ("012345", None),
        ("12a456", None),
        ("١٢٣٤٥٦", None),
        ("", None),
        ("##123456", None),
    ],
)
def test_only_six_digits_are_a_ticket_number(raw: str, expected: int | None) -> None:
    assert TicketDigits(6, 6).number(raw) == expected


@pytest.mark.parametrize(
    ("low", "high", "text", "pattern"),
    [
        (1, 9, "1 bis 9 Ziffern", "#?[1-9][0-9]{0,8}"),
        (4, 6, "4 bis 6 Ziffern", "#?[1-9][0-9]{3,5}"),
        (6, 6, "genau 6 Ziffern", "#?[1-9][0-9]{5}"),
        (1, 1, "genau 1 Ziffer", "#?[1-9][0-9]{0}"),
    ],
)
def test_text_and_pattern_follow_the_limits(low: int, high: int, text: str, pattern: str) -> None:
    digits = TicketDigits(low, high)
    assert (digits.text, digits.pattern) == (text, pattern)
    # Browser und Server nehmen dieselben Eingaben an.
    for raw in (
        "0",
        "#0",
        "",
        "#",
        *(("#" * n) + "7" * size for n in (0, 1) for size in range(11)),
    ):
        assert (digits.number(raw) is not None) == bool(re.fullmatch(pattern, raw)), raw


def test_limits_are_read_and_checked(tmp_path: Path) -> None:
    def limits(**values: str) -> tuple[int, int]:
        return load_settings({**base_env(tmp_path), **values}).tasks_ticket_digits

    assert limits() == (1, 9)
    assert limits(TASKS_TICKET_MIN_DIGITS="5", TASKS_TICKET_MAX_DIGITS="5") == (5, 5)
    for key in ("TASKS_TICKET_MIN_DIGITS", "TASKS_TICKET_MAX_DIGITS"):
        for raw in ("0", "10", "sechs"):
            with pytest.raises(ConfigError, match=key):
                limits(**{key: raw})
    with pytest.raises(ConfigError, match=r"Mindestzahl der Stellen \(7.*Höchstzahl \(4"):
        limits(TASKS_TICKET_MIN_DIGITS="7", TASKS_TICKET_MAX_DIGITS="4")


def test_the_page_follows_the_settings(tmp_path: Path) -> None:
    settings = load_settings(
        {**base_env(tmp_path), "TASKS_TICKET_MIN_DIGITS": "4", "TASKS_TICKET_MAX_DIGITS": "5"}
    )
    with make_client(settings) as client:
        w = build_world(settings)
        task_id = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
        token = as_user(client, "anna")
        page = client.get(f"/tasks/{task_id}").text
        assert 'pattern="#?[1-9][0-9]{3,4}" maxlength="6"' in page
        assert "Nummer mit 4 bis 5 Ziffern, für ein Ticket" in page
        for number in ("123", "123456", "01234"):
            answer = post(client, token, f"/tasks/{task_id}/tickets", number=number)
            shown = client.get(answer.headers["location"]).text
            assert (
                "Nicht vermerkt: Die Ticketnummer hat 4 bis 5 Ziffern und beginnt nicht mit 0."
                in shown
            )
        for number in ("1234", "#12345"):
            post(client, token, f"/tasks/{task_id}/tickets", number=number)
        assert sorted(numbers(w, task_id)) == [1234, 12345]


def test_an_admin_sets_the_limits(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        page = client.get("/admin/settings?app=tasks").text
        assert "Ticketnummer vermerken" in page
        data = {"csrf_token": csrf_from(page), "app": "tasks", "TASKS_TICKET_MIN_DIGITS": "7"}
        refused = client.post("/admin/settings", data={**data, "TASKS_TICKET_MAX_DIGITS": "4"})
        assert refused.status_code == 400
        assert "Die Mindestzahl der Stellen (7" in refused.text
        store = SettingsStore(Database(Path(env["DATABASE_PATH"])))
        assert "TASKS_TICKET_MIN_DIGITS" not in store.values()
        saved = client.post(
            "/admin/settings",
            data={**data, "TASKS_TICKET_MAX_DIGITS": "7"},
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert resolve_settings(env)[0].tasks_ticket_digits == (7, 7)


def test_a_user_notes_a_ticket_and_removes_it_again(world) -> None:
    client, w = world
    task_id = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")

    page = client.get(f"/tasks/{task_id}").text
    assert 'name="number"' in page
    assert "Noch kein Ticket an dieser Aufgabe." in page

    answer = post(client, token, f"/tasks/{task_id}/tickets", number="123456")
    assert answer.status_code == 303
    assert answer.headers["location"] == f"/tasks/{task_id}?tab=verweise&msg=ticket_noted"
    assert numbers(w, task_id) == [123456]

    page = client.get(f"/tasks/{task_id}").text
    assert "#123456" in page
    assert "von Hand vermerkt" in page
    # Ohne Anbindung an Azure DevOps gibt es keinen Link.
    assert "_workitems" not in page
    events = [(e.field, e.old_value, e.new_value) for e in w.tasks.events(task_id)]
    assert (FIELD_TICKET_NOTED, "", "123456") in events

    answer = post(client, token, f"/tasks/{task_id}/tickets/123456/delete")
    assert answer.headers["location"] == f"/tasks/{task_id}?tab=verweise&msg=ticket_removed"
    assert numbers(w, task_id) == []
    events = [(e.field, e.old_value, e.new_value) for e in w.tasks.events(task_id)]
    assert (FIELD_TICKET_REMOVED, "123456", "") in events
    assert audit(w) == [
        ("Aufgabe: Ticket vermerken", f"#{task_id}: 123456"),
        ("Aufgabe: Ticketvermerk entfernen", f"#{task_id}: 123456"),
    ]
    # Ein zweites Entfernen findet nichts mehr.
    assert post(client, token, f"/tasks/{task_id}/tickets/123456/delete").status_code == 404


@pytest.mark.parametrize("raw", ["1234567890", "12 34", "abc", "", "012345"])
def test_anything_else_is_refused(world, raw: str) -> None:
    client, w = world
    task_id = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    answer = post(client, token, f"/tasks/{task_id}/tickets", number=raw)
    assert answer.headers["location"] == f"/tasks/{task_id}?tab=verweise&msg=ticket_invalid"
    assert numbers(w, task_id) == []
    assert audit(w) == []


def test_a_number_stands_once_per_task(world) -> None:
    client, w = world
    first = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
    second = add_task(w, "Server abbauen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    post(client, token, f"/tasks/{first}/tickets", number="123456")
    again = post(client, token, f"/tasks/{first}/tickets", number="#123456")
    assert again.headers["location"] == f"/tasks/{first}?tab=verweise&msg=ticket_same"
    assert numbers(w, first) == [123456]
    # Dieselbe Nummer an einer anderen Aufgabe ist erlaubt.
    post(client, token, f"/tasks/{second}/tickets", number="123456")
    assert numbers(w, second) == [123456]


def test_read_only_notes_only_where_they_take_part(world) -> None:
    client, w = world
    foreign = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
    own = add_task(w, "Server abbauen", assignee_id=w.ids["anna"])
    add_helper(w, own, "bert")
    token = as_user(client, "bert")

    assert 'name="number"' not in client.get(f"/tasks/{foreign}").text
    assert post(client, token, f"/tasks/{foreign}/tickets", number="123456").status_code == 403
    assert numbers(w, foreign) == []

    assert 'name="number"' in client.get(f"/tasks/{own}").text
    assert post(client, token, f"/tasks/{own}/tickets", number="123456").status_code == 303
    assert numbers(w, own) == [123456]
    assert post(client, token, f"/tasks/{own}/tickets/123456/delete").status_code == 303
    assert numbers(w, own) == []


def test_the_number_links_to_azure_devops_when_connected(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "AZDO_URL": AZDO, "AZDO_PAT": "p" * 52})
    # Seit 3.55.0 liest die Seite Angaben zum Ticket; der Ersatz hält den Test vom Netz fern.
    app = create_app(settings, start_scheduler=False, work_items=FakeAzure())
    with TestClient(app, base_url="https://portal.example.test") as client:
        w = build_world(settings)
        task_id = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
        token = as_user(client, "anna")
        post(client, token, f"/tasks/{task_id}/tickets", number="123456")
        page = client.get(f"/tasks/{task_id}").text
    # Das Projekt kennt das Portal nicht; die Adresse führt über die Sammlung zum Ticket.
    assert f'href="{AZDO}/_workitems/edit/123456/"' in page


def test_the_count_per_task_is_limited_and_goes_with_the_task(world) -> None:
    _client, w = world
    task_id = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
    for offset in range(MAX_TICKETS):
        assert w.tasks.add_noted_ticket(
            task_id, 100000 + offset, actor="anna", by="anna", now=utc_now()
        )
    with pytest.raises(LimitError):
        w.tasks.add_noted_ticket(task_id, 999999, actor="anna", by="anna", now=utc_now())
    w.tasks.delete(task_id)
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM task_tickets").fetchone()[0] == 0

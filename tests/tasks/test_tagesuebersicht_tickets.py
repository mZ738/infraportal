"""Seit 4.9.0: die eigenen Tickets aus Azure DevOps in der
Tagesübersicht der Aufgaben. Ein eigener Schalter unter Mein Konto → Benachrichtigungen
(Migration 127, Vorgabe aus); überfällige und heute fällige Tickets stehen in den Abschnitten
der Aufgaben, die übrigen liegengebliebenen in einem eigenen. Ein Ticket allein reicht als
Anlass. Ein Fehler von Azure DevOps hält die Übersicht der Aufgaben nie auf."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.tasklinks import OwnTicket, OwnTickets
from infraportal.tasks.notify import (
    NOTE_TICKETS_CUT,
    NOTE_TICKETS_FAILED,
    Prefs,
    PrefsStore,
    TaskNotifier,
)
from infraportal.web import apps as web_apps

from ..conftest import base_env, make_client
from .helpers import World, as_user, build_world, give_receiver
from .test_benachrichtigung import TODAY, Sent, at, create, notifier
from .test_eigene_tickets import (
    BASE,
    DUE,
    OWN,
    SECRET_DETAIL,
    Devops,
    Record,
    devops_env,
    give_token,
    item,
    noon,
    open_portal,
)

SATURDAY = date(2026, 12, 12)
AUDIT = "Benachrichtigung: Aufgaben einstellen"


def stamp(days_ago: int) -> datetime:
    """Letzte Änderung so viele Tage vor ``TODAY`` (Montag, 7. Dezember 2026)."""
    return datetime(TODAY.year, TODAY.month, TODAY.day, 8, 0, tzinfo=UTC) - timedelta(days=days_ago)


def old_task(world: World, title: str, **fields: object) -> int:
    """Eine Aufgabe, die schon lange zugewiesen ist (zählt nicht als „neu zugewiesen“)."""
    return create(world, title, when=at(TODAY - timedelta(days=10), 9), **fields)


def tickets() -> list[dict[str, object]]:
    """Fristen in ``devops_env``: Normal 14 Tage, Hoch 7, Kritisch 3."""
    return [
        # Ohne Anlass: weder fällig noch liegengeblieben.
        item(34, "Ohne Anlass", stamp=stamp(1), due=noon(TODAY + timedelta(days=13))),
        # Liegengeblieben mit Termin in der Zukunft.
        item(35, "Wartet auf Freigabe", stamp=stamp(36), due=noon(TODAY + timedelta(days=23))),
        # Liegengeblieben ohne Termin.
        item(33, "Speicher erweitern", priority="Kritisch", stamp=stamp(4)),
        item(32, "Abnahme", priority="Hoch", stamp=stamp(1), due=noon(TODAY)),
        # Überfällig und liegengeblieben: steht nur einmal.
        item(31, "Schnittstelle prüfen", stamp=stamp(17), due=noon(TODAY - timedelta(days=6))),
        # Überfällig, nicht liegengeblieben.
        item(36, "Firewall-Regel", stamp=stamp(1), due=noon(TODAY - timedelta(days=1))),
    ]


@dataclass
class Desk:
    client: TestClient
    world: World
    record: Record
    sent: Sent
    daily: TaskNotifier

    def switch_on(self, user: str = "anna") -> None:
        PrefsStore(self.world.database).set(self.world.ids[user], Prefs(tickets=True))

    def run(self, hour: int = 7, day: date = TODAY) -> str | None:
        return self.daily.run_due(at(day, hour))

    def summary(self, user: str = "anna", day: date = TODAY) -> str:
        found = self.daily.log.get(day.isoformat(), self.world.ids[user])
        assert found is not None
        return found.summary


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    """Das Portal mit Azure DevOps (samt Feld für die Fälligkeit) und einem Versand, der nur
    mitschreibt. Nur anna hat ein Standardziel."""
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    devops = Devops()
    devops.record.fields.add(DUE)
    devops.record.items = tickets()
    env = {
        **devops_env(tmp_path),
        "AZDO_FIELD_DUE_DATE": DUE,
        "BASE_URL": "https://portal.example.test",
    }
    for portal in open_portal(env, devops):
        give_receiver(portal.world, "anna")
        daily = portal.client.app.state.tasks.state.daily  # type: ignore[attr-defined]
        assert isinstance(daily, TaskNotifier)
        yield Desk(portal.client, portal.world, portal.record, sent, daily)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    """Ohne Azure DevOps: für die Tests, die dem Versand einen eigenen Leser geben."""
    settings = load_settings(base_env(tmp_path))
    with make_client(settings):  # legt beim Start den Admin an
        yield build_world(settings)


def texts(desk: Desk, title: str, user: str = "anna") -> list[str]:
    message = desk.sent.to(desk.world.ids[user])[-1]
    return [line.text for s in message.sections if s.title == title for line in s.lines]


# --- Schalter -----------------------------------------------------------------------------------


def test_migration_127_adds_the_switch_off_and_keeps_rows(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:126]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 126")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', '2026-12-01T00:00:00Z'),"
            " ('bert', 'x', 'viewer', '2026-12-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO task_notify_prefs (user_id, daily, assign, updated_at)"
            " VALUES (1, 0, 1, '2026-12-01T00:00:00Z')"
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == latest_schema_version() >= 127
    store = PrefsStore(database)
    # Bestehende Zeile bleibt, der neue Schalter ist aus; ohne Zeile gilt dasselbe.
    assert store.get(1) == Prefs(daily=False, assign=True, tickets=False)
    assert store.get(2) == Prefs(daily=True, assign=True, tickets=False)
    store.set_switches(2, daily=True, assign=False, tickets=True)
    assert store.get(2) == Prefs(daily=True, assign=False, tickets=True)
    # Ohne Angabe bleibt der Schalter für die Tickets, wie er ist.
    store.set_switches(2, daily=False, assign=False)
    assert store.everything()[2] == Prefs(daily=False, assign=False, tickets=True)
    # „Erhält keine Benachrichtigung“ hängt weiter nur an den beiden anderen.
    assert store.silenced() == {2}
    with closing(sqlite3.connect(path)) as conn, conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE task_notify_prefs SET tickets = 2")


def test_switch_is_off_by_default_saved_per_user_and_noted(desk: Desk) -> None:
    world = desk.world
    token = as_user(desk.client, "anna")
    page = desk.client.get("/account/notifications").text
    assert "Tickets aus Azure DevOps in der Tagesübersicht" in page
    assert 'type="checkbox" name="tickets" value="1">' in page
    answer = desk.client.post(
        "/account/notifications/tasks",
        data={"csrf_token": token, "daily": "1", "assign": "1", "tickets": "1"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    store = PrefsStore(world.database)
    assert store.get(world.ids["anna"]) == Prefs(daily=True, assign=True, tickets=True)
    page = desk.client.get("/account/notifications").text
    assert 'type="checkbox" name="tickets" value="1" checked>' in page
    # Unabhängig von der Wahl auf „Meine Aufgaben“: Dort stehen weiter nur die Aufgaben.
    with world.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM task_user_options").fetchone()[0] == 0
    desk.client.post("/account/notifications/tasks", data={"csrf_token": token, "daily": "1"})
    assert store.get(world.ids["anna"]) == Prefs(daily=True, assign=False, tickets=False)
    with world.database.connect() as conn:
        noted = [
            row[0]
            for row in conn.execute(
                "SELECT target FROM audit_log WHERE action = ? ORDER BY id", (AUDIT,)
            )
        ]
    assert noted == [
        "Tagesübersicht an, Zuweisung an, Tickets in der Tagesübersicht an",
        "Tagesübersicht an, Zuweisung aus, Tickets in der Tagesübersicht aus",
    ]
    # Das Speichern selbst fragt Azure DevOps nichts.
    assert desk.record.queries == []


def test_read_only_role_may_set_the_switch_for_itself(desk: Desk) -> None:
    token = as_user(desk.client, "bert")
    answer = desk.client.post(
        "/account/notifications/tasks",
        data={"csrf_token": token, "daily": "1", "tickets": "1"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert PrefsStore(desk.world.database).get(desk.world.ids["bert"]).tickets is True


def test_no_switch_without_azure_devops_and_a_stored_one_survives_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    env = {k: v for k, v in devops_env(tmp_path).items() if not k.startswith("AZDO_")}
    for portal in open_portal(env, Devops()):
        world = portal.world
        anna = world.ids["anna"]
        give_receiver(world, "anna")
        old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))
        store = PrefsStore(world.database)
        store.set(anna, Prefs(tickets=True))  # aus der Zeit mit Anbindung
        token = as_user(portal.client, "anna")
        page = portal.client.get("/account/notifications").text
        assert 'name="daily"' in page
        assert 'name="tickets"' not in page
        portal.client.post(
            "/account/notifications/tasks", data={"csrf_token": token, "assign": "1"}
        )
        assert store.get(anna) == Prefs(daily=False, assign=True, tickets=True)
        with world.database.connect() as conn:
            noted = conn.execute(
                "SELECT target FROM audit_log WHERE action = ?", (AUDIT,)
            ).fetchall()
        assert [row[0] for row in noted] == ["Tagesübersicht aus, Zuweisung an"]
        # Die Übersicht geht ohne Anbindung wie bisher raus, ohne Tickets und ohne Hinweis.
        store.set(anna, Prefs(tickets=True))
        daily = portal.client.app.state.tasks.state.daily  # type: ignore[attr-defined]
        assert daily.own_tickets is None
        daily.run_due(at(TODAY, 7))
        message = sent.to(anna)[0]
        assert [section.title for section in message.sections] == ["Überfällig"]
        assert "Ticket" not in message.text()
        assert portal.record.queries == []


# --- Inhalt -------------------------------------------------------------------------------------


def test_tickets_join_the_sections_of_the_tasks_and_get_one_of_their_own(desk: Desk) -> None:
    world = desk.world
    anna = world.ids["anna"]
    give_token(world, "anna")
    desk.switch_on()
    old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))
    old_task(world, "Aufgabe heute", assignee_id=anna, due_on=TODAY, priority="hoch")
    assert desk.run() == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    message = desk.sent.to(anna)[0]
    assert message.title == "Tagesübersicht Aufgaben: Montag, 07.12.2026"
    assert [section.title for section in message.sections] == [
        "Überfällig",
        "Heute fällig",
        "Liegengebliebene Tickets",
    ]
    # Erst die Aufgaben, dann die Tickets in der Reihenfolge des Lesers (Fälligkeit).
    assert texts(desk, "Überfällig") == [
        "Aufgabe überfällig (Betrieb), fällig seit 05.12.2026",
        "Ticket 31: Schnittstelle prüfen, fällig seit 01.12.2026, Priorität Normal,"
        " liegengeblieben (17 Tage ohne Änderung)",
        "Ticket 36: Firewall-Regel, fällig seit 06.12.2026, Priorität Normal",
    ]
    assert texts(desk, "Heute fällig") == [
        "Aufgabe heute (Betrieb), Priorität hoch",
        "Ticket 32: Abnahme, Priorität Hoch",
    ]
    assert texts(desk, "Liegengebliebene Tickets") == [
        "Ticket 35: Wartet auf Freigabe, Priorität Normal, liegengeblieben (36 Tage ohne Änderung)",
        "Ticket 33: Speicher erweitern, Priorität Kritisch, liegengeblieben (4 Tage ohne Änderung)",
    ]
    text = message.text()
    # Jedes Ticket steht einmal, das ohne Anlass gar nicht.
    for number in (31, 32, 33, 35, 36):
        assert text.count(f"Ticket {number}:") == 1
    assert "Ohne Anlass" not in text
    # Der Link führt nach Azure DevOps, der einer Aufgabe ins Portal.
    links = {line.text.split(":")[0]: line.link for s in message.sections for line in s.lines}
    assert links["Ticket 31"] == f"{BASE}/Projekt%20A/_workitems/edit/31/"
    assert links["Aufgabe heute (Betrieb), Priorität hoch"].startswith(
        "https://portal.example.test/tasks/"
    )
    assert NOTE_TICKETS_FAILED not in message.intro
    assert NOTE_TICKETS_CUT not in message.intro
    assert desk.summary() == "gesendet, 3 Abschnitte, 7 Einträge"
    # Gelesen mit dem eigenen Token, einmal.
    assert [pat for pat, _, _ in desk.record.queries] == [OWN]


def test_example_one_task_one_overdue_and_one_stale_ticket(desk: Desk) -> None:
    world = desk.world
    anna = world.ids["anna"]
    give_token(world, "anna")
    desk.switch_on()
    desk.record.items = [
        item(33, "Speicher erweitern", priority="Kritisch", stamp=stamp(4)),
        item(36, "Firewall-Regel", stamp=stamp(1), due=noon(TODAY - timedelta(days=1))),
    ]
    number = old_task(
        world, "Zertifikat erneuern", assignee_id=anna, due_on=TODAY - timedelta(days=3)
    )
    desk.run()
    assert desk.sent.to(anna)[0].text() == (
        "Tagesübersicht Aufgaben: Montag, 07.12.2026\n"
        "\n"
        "Stand 07.12.2026 07:00. Neu zugewiesen und neue Kommentare seit 04.12.2026 07:00.\n"
        "\n"
        "Überfällig\n"
        f"- Zertifikat erneuern (Betrieb), fällig seit 04.12.2026"
        f" <https://portal.example.test/tasks/{number}>\n"
        "- Ticket 36: Firewall-Regel, fällig seit 06.12.2026, Priorität Normal"
        f" <{BASE}/Projekt%20A/_workitems/edit/36/>\n"
        "\n"
        "Liegengebliebene Tickets\n"
        "- Ticket 33: Speicher erweitern, Priorität Kritisch,"
        " liegengeblieben (4 Tage ohne Änderung)"
        f" <{BASE}/Projekt%20A/_workitems/edit/33/>\n"
        "\n"
        "Meine Aufgaben: https://portal.example.test/tasks/\n"
    )


def test_a_ticket_alone_is_reason_enough(desk: Desk) -> None:
    anna = desk.world.ids["anna"]
    give_token(desk.world, "anna")
    desk.switch_on()
    desk.record.items = [item(33, "Speicher erweitern", priority="Kritisch", stamp=stamp(4))]
    assert desk.run() == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    message = desk.sent.to(anna)[0]
    assert [section.title for section in message.sections] == ["Liegengebliebene Tickets"]
    # Am selben Tag kein zweites Mal.
    assert desk.run(9) is None
    assert len(desk.sent.calls) == 1


def test_open_tickets_without_a_reason_send_nothing(desk: Desk) -> None:
    give_token(desk.world, "anna")
    desk.switch_on()
    desk.record.items = [
        item(34, "Ohne Anlass", stamp=stamp(1), due=noon(TODAY + timedelta(days=13)))
    ]
    assert desk.run() == "0 gesendet, 1 ohne Inhalt, 0 gescheitert"
    assert desk.sent.calls == []
    assert desk.summary() == "ohne Inhalt, nichts gesendet"


def test_switch_off_asks_azure_devops_nothing(desk: Desk) -> None:
    world = desk.world
    anna = world.ids["anna"]
    give_token(world, "anna")  # Token da, Schalter aus (Vorgabe)
    old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))
    desk.run()
    message = desk.sent.to(anna)[0]
    assert [section.title for section in message.sections] == ["Überfällig"]
    assert "Ticket" not in message.text()
    assert desk.record.queries == desk.record.batches == []
    assert desk.record.field_calls == []


def test_only_those_who_switched_it_on_are_read(desk: Desk) -> None:
    world = desk.world
    give_receiver(world, "carla")
    for name in ("anna", "carla"):
        give_token(world, name, OWN if name == "anna" else "c" * 52)
    desk.switch_on("carla")
    desk.run()
    assert [pat for pat, _, _ in desk.record.queries] == ["c" * 52]
    assert desk.sent.to(world.ids["anna"]) == []
    assert len(desk.sent.to(world.ids["carla"])) == 1


def test_weekend_sends_and_reads_nothing(desk: Desk) -> None:
    give_token(desk.world, "anna")
    desk.switch_on()
    assert desk.run(day=SATURDAY) is None
    assert desk.sent.calls == []
    assert desk.record.queries == []


# --- Ohne Token, Fehler, Wartezeit --------------------------------------------------------------


def test_without_own_token_no_call_no_note_and_no_mail_of_its_own(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    world = desk.world
    anna = world.ids["anna"]
    desk.switch_on()
    with caplog.at_level(logging.WARNING):
        assert desk.run() == "0 gesendet, 1 ohne Inhalt, 0 gescheitert"
    assert desk.sent.calls == []
    assert desk.summary() == "ohne Inhalt, nichts gesendet"
    # Mit einer Aufgabe geht die Übersicht wie immer raus, ohne ein Wort zu den Tickets.
    old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))
    tuesday = TODAY + timedelta(days=1)
    desk.run(day=tuesday)
    message = desk.sent.to(anna)[0]
    assert "Ticket" not in message.text()
    assert desk.record.queries == []
    assert not any("Tickets" in entry.getMessage() for entry in caplog.records)


def test_error_never_stops_the_tasks_and_is_one_sentence(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    world = desk.world
    anna = world.ids["anna"]
    give_token(world, "anna")
    desk.switch_on()
    desk.record.fail = f"Azure DevOps antwortete mit HTTP 503: {SECRET_DETAIL}"
    old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))
    with caplog.at_level(logging.WARNING):
        assert desk.run() == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    message = desk.sent.to(anna)[0]
    assert [section.title for section in message.sections] == ["Überfällig"]
    assert texts(desk, "Überfällig") == ["Aufgabe überfällig (Betrieb), fällig seit 05.12.2026"]
    assert message.intro.endswith(f"seit 04.12.2026 07:00. {NOTE_TICKETS_FAILED}")
    assert desk.summary() == "gesendet, 1 Abschnitte, 1 Einträge; Tickets nicht lesbar"
    logged = "\n".join(entry.getMessage() for entry in caplog.records)
    assert f"Tagesübersicht: Tickets von Benutzer {anna} nicht gelesen" in logged
    for secret in (SECRET_DETAIL, "TF401019", OWN):
        assert secret not in logged
        assert secret not in message.text()


def test_error_alone_sends_nothing(desk: Desk) -> None:
    give_token(desk.world, "anna")
    desk.switch_on()
    desk.record.fail = "Azure DevOps antwortete mit HTTP 401: abgelehnt"
    assert desk.run() == "0 gesendet, 1 ohne Inhalt, 0 gescheitert"
    assert desk.sent.calls == []
    assert desk.summary() == "ohne Inhalt, nichts gesendet; Tickets nicht lesbar"
    # Kein neuer Versuch am selben Tag: Der Lauf gilt als erledigt.
    assert desk.run(8) is None


# --- Der Abruf selbst: wirft nie, wartet begrenzt ----------------------------------------------


def overdue_ticket() -> OwnTickets:
    ticket = OwnTicket(
        id=36,
        title="Firewall-Regel",
        state="Aktiv",
        priority="Normal",
        url=f"{BASE}/_workitems/edit/36",
        due=TODAY - timedelta(days=1),
        changed_on=TODAY - timedelta(days=1),
        stale_after=14,
    )
    return OwnTickets(tickets=(ticket,), total=1)


def test_unexpected_error_of_the_reader_is_logged_by_kind_only(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    anna, carla = world.ids["anna"], world.ids["carla"]
    old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))

    def read(user_id: int) -> OwnTickets:
        if user_id == anna:
            raise RuntimeError(f"https://devops.example.test/?pat={OWN}")
        return overdue_ticket()

    sent = Sent()
    daily = notifier(world, sent, targets={anna, carla})
    daily.own_tickets = read
    for user in (anna, carla):
        daily.prefs.set(user, Prefs(tickets=True))
    with caplog.at_level(logging.WARNING):
        assert daily.run_due(at(TODAY, 7)) == "2 gesendet, 0 ohne Inhalt, 0 gescheitert"
    # anna: Aufgaben mit Hinweis; carla: ihr Ticket, von annas Fehler unberührt.
    assert NOTE_TICKETS_FAILED in sent.to(anna)[0].intro
    assert "Ticket 36: Firewall-Regel" in sent.to(carla)[0].text()
    assert NOTE_TICKETS_FAILED not in sent.to(carla)[0].intro
    logged = "\n".join(entry.getMessage() for entry in caplog.records)
    assert "(RuntimeError)" in logged
    assert OWN not in logged


def test_a_hanging_read_does_not_hold_the_digest(world: World) -> None:
    anna, carla = world.ids["anna"], world.ids["carla"]
    old_task(world, "Aufgabe überfällig", assignee_id=anna, due_on=TODAY - timedelta(days=2))
    release = threading.Event()
    started = threading.Event()

    def read(user_id: int) -> OwnTickets:
        if user_id == anna:
            started.set()
            release.wait(30)
        return overdue_ticket()

    sent = Sent()
    daily = notifier(world, sent, targets={anna, carla})
    daily.own_tickets = read
    daily.ticket_wait = 0.5
    for user in (anna, carla):
        daily.prefs.set(user, Prefs(tickets=True))
    try:
        assert daily.run_due(at(TODAY, 7)) == "2 gesendet, 0 ohne Inhalt, 0 gescheitert"
        assert started.is_set()
        assert NOTE_TICKETS_FAILED in sent.to(anna)[0].intro
        assert "Ticket 36: Firewall-Regel" in sent.to(carla)[0].text()
    finally:
        release.set()


def test_more_tickets_than_read_is_said_in_the_intro(world: World) -> None:
    anna = world.ids["anna"]
    sent = Sent()
    daily = notifier(world, sent, targets={anna})
    daily.own_tickets = lambda _: OwnTickets(
        tickets=overdue_ticket().tickets, total=80, capped=False
    )
    daily.prefs.set(anna, Prefs(tickets=True))
    daily.run_due(at(TODAY, 7))
    assert sent.to(anna)[0].intro.endswith(NOTE_TICKETS_CUT)

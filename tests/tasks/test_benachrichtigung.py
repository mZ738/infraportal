"""Seit 3.47.0 (Stufe 2): Tagesübersicht, Sofortnachricht bei Zuweisung, Schalter unter Mein
Konto, Einstellung der Uhrzeit und der Versand über die persönlichen Ziele von Monitoring."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.store import UserReceiverStore
from infraportal.runtime_settings import DEFINITIONS, GROUP_TASKS_DAILY
from infraportal.tasks.models import TaskInput
from infraportal.tasks.notify import (
    KIND_ASSIGNED,
    KIND_DAILY,
    Message,
    NotifyError,
    Prefs,
    PrefsStore,
    TaskNotifier,
)
from infraportal.tasks.web import create_app as create_tasks_app
from infraportal.web import apps as web_apps
from infraportal.web.settings_notes import group_notes
from infraportal.web.task_notifications import as_digest, task_sender

from ..conftest import base_env, csrf_from, login, make_client
from .helpers import World, add_task, as_user, build_world, give_receiver, task_form

BERLIN = ZoneInfo("Europe/Berlin")
# Montag, 7. Dezember 2026, 06:00 UTC = 07:00 in Berlin (Winterzeit).
MONDAY_7 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
TODAY = date(2026, 12, 7)


class Sent:
    """Ersatz für den Versand: merkt sich (Benutzer, Nachricht); scheitert ``fail`` Mal."""

    def __init__(self, fail: int = 0, error: Exception | None = None) -> None:
        self.calls: list[tuple[int, Message]] = []
        self.fail = fail
        self.error = error or NotifyError("Gegenstelle antwortet mit HTTP 503")

    def __call__(self, user_id: int, message: Message) -> bool:
        if self.fail:
            self.fail -= 1
            raise self.error
        self.calls.append((user_id, message))
        return True

    def to(self, user_id: int) -> list[Message]:
        return [message for uid, message in self.calls if uid == user_id]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings):  # legt beim Start den Admin an
        yield build_world(settings)


def notifier(world: World, sent: Sent, targets: set[int] | None = None) -> TaskNotifier:
    return TaskNotifier(
        world.database,
        world.tasks,
        send=sent,
        targets=lambda: targets if targets is not None else set(world.ids.values()),
        zone=BERLIN,
        daily_time="07:00",
        base_url="https://portal.example.test",
    )


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=BERLIN).astimezone(UTC)


def create(world: World, title: str, *, by: str = "admin", team: str = "Betrieb",
           when: datetime = MONDAY_7, **fields: Any) -> int:  # fmt: skip
    return world.tasks.create(
        TaskInput(title=title, team=team, **fields),
        actor=by,
        now=when,
        actor_id=world.ids[by],
    )


# --- Einstellung --------------------------------------------------------------------------------


def test_daily_time_is_checked_like_the_weekly_one(tmp_path: Path) -> None:
    assert load_settings(base_env(tmp_path)).tasks_daily_time == "07:00"
    settings = load_settings({**base_env(tmp_path), "TASKS_DAILY_TIME": "6:45"})
    assert settings.tasks_daily_time == "06:45"
    for raw in ("25:00", "07:60", "7 Uhr", "0730"):
        with pytest.raises(ConfigError, match="TASKS_DAILY_TIME"):
            load_settings({**base_env(tmp_path), "TASKS_DAILY_TIME": raw})
    definition = next(d for d in DEFINITIONS if d.key == "TASKS_DAILY_TIME")
    assert definition.app == "tasks"
    assert definition.default == "07:00"
    assert definition.gui_only


def test_settings_page_saves_the_time_and_says_where_messages_go(tmp_path: Path) -> None:
    host = PortalHost(base_env(tmp_path), start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        page = client.get("/admin/settings?app=tasks").text
        assert "Uhrzeit der Tagesübersicht" in page
        assert 'name="TASKS_DAILY_TIME"' in page
        assert "Mein Konto → Benachrichtigungen" in page
        token = csrf_from(page)
        for raw, status in (("25:00", 400), ("6:30", 303)):
            answer = client.post(
                "/admin/settings",
                data={"csrf_token": token, "app": "tasks", "TASKS_DAILY_TIME": raw},
                follow_redirects=False,
            )
            assert answer.status_code == status, raw
        assert "6:30" in client.get("/admin/settings?app=tasks").text
    off = load_settings({**base_env(tmp_path), "APPS_DISABLED": "monitoring"})
    note = group_notes(off)[GROUP_TASKS_DAILY][0]
    assert str(note["label"]).startswith("Benachrichtigungen aus: Anwendung Monitoring")


# --- Tagesübersicht: Takt -----------------------------------------------------------------------


def test_daily_runs_on_working_days_from_the_time_once(world: World) -> None:
    create(world, "Überfällig", assignee_id=world.ids["anna"], due_on=TODAY - timedelta(days=2))
    sent = Sent()
    daily = notifier(world, sent)
    assert daily.run_due(at(TODAY, 6, 59)) is None
    assert sent.calls == []
    assert daily.run_due(at(TODAY, 7, 0)) == "1 gesendet, 4 ohne Inhalt, 0 gescheitert"
    assert [uid for uid, _ in sent.calls] == [world.ids["anna"]]
    # Einmal je Tag und Person.
    assert daily.run_due(at(TODAY, 9, 0)) is None
    assert len(sent.calls) == 1
    # Startet das Portal erst mittags, kommt die Übersicht trotzdem noch am selben Tag.
    assert daily.run_due(at(TODAY + timedelta(days=1), 12, 0)) is not None
    assert len(sent.to(world.ids["anna"])) == 2
    # Am Wochenende nichts.
    for weekend in (date(2026, 12, 12), date(2026, 12, 13)):
        assert daily.slot(at(weekend, 8)) is None
        assert daily.run_due(at(weekend, 8)) is None
    assert len(sent.calls) == 2
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        job = conn.execute("SELECT ok, summary FROM job_runs WHERE job = 'tasks_daily'").fetchone()
    assert job[0] == 1
    assert job[1].startswith("2026-12-08: 1 gesendet")


def test_nothing_to_report_sends_nothing(world: World) -> None:
    create(world, "Später", assignee_id=world.ids["anna"], due_on=TODAY + timedelta(days=5),
           by="anna")  # fmt: skip
    create(world, "Erledigt", assignee_id=world.ids["anna"], due_on=TODAY - timedelta(days=1),
           status="erledigt")  # fmt: skip
    sent = Sent()
    assert notifier(world, sent).run_due(at(TODAY, 7)) == "0 gesendet, 5 ohne Inhalt, 0 gescheitert"
    assert sent.calls == []
    run = notifier(world, sent).log.get(TODAY.isoformat(), world.ids["anna"])
    assert run is not None
    assert run.ok
    assert run.summary == "ohne Inhalt, nichts gesendet"


def test_failed_delivery_is_retried_after_30_minutes(world: World) -> None:
    create(world, "Heute", assignee_id=world.ids["anna"], due_on=TODAY)
    sent = Sent(fail=1)
    daily = notifier(world, sent, targets={world.ids["anna"]})
    assert daily.run_due(at(TODAY, 7)) == "0 gesendet, 0 ohne Inhalt, 1 gescheitert"
    run = daily.log.get(TODAY.isoformat(), world.ids["anna"])
    assert run is not None
    assert not run.ok
    assert run.summary == "Gegenstelle antwortet mit HTTP 503"
    assert daily.run_due(at(TODAY, 7, 20)) is None
    assert daily.run_due(at(TODAY, 7, 31)) == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    run = daily.log.get(TODAY.isoformat(), world.ids["anna"])
    assert run is not None
    assert run.ok
    assert run.attempts == 2
    # Unerwartete Fehler: nur die Art, nie der Text (er könnte Adresse oder Antwort enthalten).
    other = Sent(fail=1, error=RuntimeError("https://hook.example.test/geheim"))
    daily = notifier(world, other, targets={world.ids["anna"]})
    tomorrow = TODAY + timedelta(days=1)
    daily.run_due(at(tomorrow, 7))
    run = daily.log.get(tomorrow.isoformat(), world.ids["anna"])
    assert run is not None
    assert run.summary == "Versand gescheitert (RuntimeError)"


def test_only_people_with_target_access_and_switch_on(world: World) -> None:
    for name in ("anna", "bert", "carla", "dora", "emil"):
        create(world, f"Für {name}", team="Betrieb" if name != "carla" else "Netz",
               assignee_id=world.ids[name], due_on=TODAY)  # fmt: skip
    PrefsStore(world.database).set(world.ids["carla"], Prefs(daily=False, assign=True))
    sent = Sent()
    # anna ohne Ziel, emil gesperrt, carla hat die Übersicht abgeschaltet.
    targets = {world.ids[name] for name in ("bert", "carla", "dora", "emil")}
    notifier(world, sent, targets=targets).run_due(at(TODAY, 7))
    assert sorted(uid for uid, _ in sent.calls) == sorted([world.ids["bert"], world.ids["dora"]])


def test_monitoring_off_means_no_notifier(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    off = create_tasks_app(settings, database, send=Sent(), notifications_on=False)
    assert off.state.daily is None
    on = create_tasks_app(settings, database, send=Sent(), notifications_on=True)
    assert isinstance(on.state.daily, TaskNotifier)
    assert create_tasks_app(settings, database, notifications_on=True).state.daily is None


# --- Tagesübersicht: Inhalt ---------------------------------------------------------------------


def test_daily_content_sections_and_since_last_digest(world: World) -> None:
    anna = world.ids["anna"]
    create(world, "Zertifikat erneuern", assignee_id=anna, due_on=TODAY - timedelta(days=3),
           priority="hoch")  # fmt: skip
    create(world, "Backup prüfen", assignee_id=anna, due_on=TODAY)
    sent = Sent()
    daily = notifier(world, sent, targets={anna})
    daily.run_due(at(TODAY, 7))
    first = sent.to(anna)[0]
    assert first.kind == KIND_DAILY
    assert first.key == "2026-12-07"
    assert first.owner == "anna"
    assert first.title == "Tagesübersicht Aufgaben: Montag, 07.12.2026"
    titles = [section.title for section in first.sections]
    # Vor der ersten Übersicht gilt der Werktag davor (Freitag): beide sind neu zugewiesen.
    assert titles == ["Überfällig", "Heute fällig", "Neu zugewiesen"]
    overdue = first.sections[0].lines[0]
    assert overdue.text == ("Zertifikat erneuern (Betrieb), fällig seit 04.12.2026, Priorität hoch")
    assert overdue.link.startswith("https://portal.example.test/tasks/")
    assert first.links[0].text == "Meine Aufgaben"
    assert first.links[0].link == "https://portal.example.test/tasks/"

    # Bis Dienstag: neu zugewiesen von carla und von anna selbst, Kommentare von carla und anna.
    later = at(TODAY, 10)
    other = create(world, "Von carla", by="carla", team="Netz", assignee_id=anna, when=later)
    create(world, "Selbst", by="anna", assignee_id=anna, when=later)
    backup = next(t for t in world.tasks.for_assignee(anna) if t.title == "Backup prüfen")
    for author in ("carla", "carla", "anna"):
        world.tasks.add_comment(backup.id, author_id=world.ids[author], author_name=author,
                                text="geheimer Inhalt", now=later)  # fmt: skip
    tuesday = TODAY + timedelta(days=1)
    daily.run_due(at(tuesday, 7))
    second = sent.to(anna)[1]
    sections = {section.title: section for section in second.sections}
    assert [line.text for line in sections["Neu zugewiesen"].lines] == [
        "Von carla (Netz), von carla"
    ]
    assert sections["Neu zugewiesen"].lines[0].link.endswith(f"/tasks/{other}")
    assert [line.text for line in sections["Neue Kommentare"].lines] == [
        "Backup prüfen: 2 neue Kommentare von carla"
    ]
    assert "geheimer Inhalt" not in second.text()
    # Am Mittwoch ist nichts davon mehr neu; überfällig bleibt.
    daily.run_due(at(tuesday + timedelta(days=1), 7))
    third = sent.to(anna)[2]
    assert [section.title for section in third.sections] == ["Überfällig"]


def test_restricted_person_gets_only_their_teams(world: World) -> None:
    bert = world.ids["bert"]  # Nur-Lesen, eingeschränkt auf Betrieb
    create(world, "Im Betrieb", assignee_id=bert, due_on=TODAY)
    create(world, "Im Netz", team="Netz", assignee_id=bert, due_on=TODAY)
    sent = Sent()
    notifier(world, sent, targets={bert}).run_due(at(TODAY, 7))
    message = sent.to(bert)[0]
    texts = [line.text for section in message.sections for line in section.lines]
    assert any("Im Betrieb" in text for text in texts)
    assert not any("Im Netz" in text for text in texts)


# --- Darstellung und Versand über Monitoring ---------------------------------------------------


@dataclass
class Receiver:
    name: str = "Mail"
    kind: str = "email"


class Receivers:
    def __init__(self, default: Receiver | None) -> None:
        self.default = default

    def default_for(self, user_id: int) -> Receiver | None:
        return self.default

    def secrets(self, receiver: Receiver) -> tuple[str, str]:
        return "", ""


def test_sender_uses_the_default_target_and_hides_errors(tmp_path: Path, world: World) -> None:
    calls: list[tuple[Any, ...]] = []

    def deliver(*args: Any) -> None:
        calls.append(args)

    settings = load_settings({**base_env(tmp_path), "BASE_URL": "https://portal.example.test"})
    daily = notifier(world, Sent())
    task_id = create(world, "Neu", assignee_id=world.ids["bert"], due_on=TODAY)
    task = world.tasks.get(task_id)
    assert task is not None
    message = daily.assignment_message(task, "Anna Beispiel", MONDAY_7)
    send = task_sender(settings, cast(UserReceiverStore, Receivers(Receiver())), deliver)
    assert send(world.ids["bert"], message) is True
    receiver, _, digest, key, owner = calls[0]
    assert receiver.name == "Mail"
    assert (key, owner) == ("2026-12-07", "bert")
    assert digest.title == "Aufgabe zugewiesen: Neu"
    assert "Benachrichtigungen ändern" in digest.text()
    # Ohne Standardziel: nichts gesendet.
    assert (
        task_sender(settings, cast(UserReceiverStore, Receivers(None)), deliver)(1, message)
        is False
    )

    def broken(*_: Any) -> None:
        raise DeliveryError("Mailserver nicht erreichbar (OSError)")

    with pytest.raises(NotifyError, match="Mailserver nicht erreichbar"):
        task_sender(settings, cast(UserReceiverStore, Receivers(Receiver())), broken)(1, message)


def test_digest_formats_carry_links_footer_and_kind(world: World) -> None:
    create(world, "<b>Fett</b>", assignee_id=world.ids["anna"], due_on=TODAY)
    sent = Sent()
    notifier(world, sent, targets={world.ids["anna"]}).run_due(at(TODAY, 7))
    digest = as_digest(sent.calls[0][1], "https://portal.example.test")
    text = digest.text()
    assert "Heute fällig\n- <b>Fett</b> (Betrieb) <https://portal.example.test/tasks/" in text
    assert "Meine Aufgaben: https://portal.example.test/tasks/" in text
    assert text.rstrip().endswith(
        "Benachrichtigungen ändern: https://portal.example.test/account/notifications"
    )
    html = digest.html()
    assert "&lt;b&gt;Fett&lt;/b&gt;" in html
    assert '<p><a href="https://portal.example.test/tasks/">Meine Aufgaben</a></p>' in html
    assert ">Benachrichtigungen ändern</a>" in html
    hook = digest.webhook("2026-12-07", "anna")
    assert hook["type"] == KIND_DAILY
    assert hook["day"] == "2026-12-07"
    assert "week" not in hook
    assert hook["links"] == [
        {"text": "Meine Aufgaben", "link": "https://portal.example.test/tasks/"}
    ]
    card = str(digest.teams())
    assert "[Meine Aufgaben](https://portal.example.test/tasks/)" in card


# --- Sofortnachricht bei Zuweisung --------------------------------------------------------------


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


def test_assignment_message_only_when_someone_else_assigns(portal) -> None:
    client, w, sent = portal
    token = as_user(client, "anna")
    # Anlegen mit Person bert: Nachricht an bert.
    answer = client.post("/tasks/new", data=task_form(token, assignee=str(w.ids["bert"]),
                                                      due_on="10.12.2026"))  # fmt: skip
    assert answer.status_code == 200
    message = sent.to(w.ids["bert"])[0]
    assert message.kind == KIND_ASSIGNED
    assert message.title == "Aufgabe zugewiesen: Zertifikat erneuern"
    assert message.intro == "anna hat dir eine Aufgabe zugewiesen."
    assert [line.text for line in message.sections[0].lines] == [
        "Zertifikat erneuern (Sachgebiet Betrieb)",
        "Fällig am 10.12.2026",
    ]
    # An sich selbst: nichts.
    client.post("/tasks/new", data=task_form(token, title="Selbst", assignee=str(w.ids["anna"])))
    assert sent.to(w.ids["anna"]) == []
    # Über „Zuweisen“ (auch vom Board): an anna nichts, an bert wieder.
    task_id = add_task(w, "Ohne Person")
    client.post(
        f"/tasks/{task_id}/assign", data={"csrf_token": token, "assignee": str(w.ids["anna"])}
    )
    assert sent.to(w.ids["anna"]) == []
    client.post(
        f"/tasks/{task_id}/assign", data={"csrf_token": token, "assignee": str(w.ids["bert"])}
    )
    assert len(sent.to(w.ids["bert"])) == 2
    # Dieselbe Person noch einmal: keine neue Nachricht.
    client.post(
        f"/tasks/{task_id}/assign", data={"csrf_token": token, "assignee": str(w.ids["bert"])}
    )
    assert len(sent.to(w.ids["bert"])) == 2
    # Bearbeiten mit Personenwechsel; die Zuweisung merkt sich, wer sie gesetzt hat.
    back = task_form(token, title="Ohne Person", assignee=str(w.ids["anna"]))
    client.post(f"/tasks/{task_id}/edit", data=back)
    again = task_form(token, title="Ohne Person", assignee=str(w.ids["bert"]))
    client.post(f"/tasks/{task_id}/edit", data=again)
    assert len(sent.to(w.ids["bert"])) == 3
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.assigned_by_id == w.ids["anna"]
    assert task.assigned_at is not None


def test_assignment_message_respects_the_switch(portal) -> None:
    client, w, sent = portal
    PrefsStore(w.database).set(w.ids["bert"], Prefs(daily=True, assign=False))
    token = as_user(client, "anna")
    client.post("/tasks/new", data=task_form(token, assignee=str(w.ids["bert"])))
    assert sent.calls == []


def test_failed_assignment_message_does_not_break_the_request(portal, caplog) -> None:
    client, w, sent = portal
    sent.fail = 1
    sent.error = RuntimeError("https://hook.example.test/geheim-123")
    token = as_user(client, "anna")
    task_id = add_task(w, "Ohne Person")
    answer = client.post(
        f"/tasks/{task_id}/assign",
        data={"csrf_token": token, "assignee": str(w.ids["bert"]), "back": "/tasks/board"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/tasks/board?msg=assigned"
    task = w.tasks.get(task_id)
    assert task is not None
    assert task.assignee_id == w.ids["bert"]
    assert "RuntimeError" in caplog.text
    assert "geheim-123" not in caplog.text


def test_no_assignment_message_with_monitoring_off(tmp_path: Path, monkeypatch) -> None:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    settings = load_settings({**base_env(tmp_path), "APPS_DISABLED": "monitoring"})
    with make_client(settings) as client:
        w = build_world(settings)
        give_receiver(w, "bert")
        token = as_user(client, "anna")
        client.post("/tasks/new", data=task_form(token, assignee=str(w.ids["bert"])))
    assert sent.calls == []


# --- Mein Konto --------------------------------------------------------------------------------


def test_account_switches_save_and_count_as_no_notification(portal) -> None:
    client, w, _ = portal
    add_task(w, "Für anna", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    page = client.get("/account/notifications").text
    assert 'id="aufgaben"' in page
    assert "Tagesübersicht an Werktagen um 07:00 Uhr" in page
    assert page.count('type="checkbox" name="daily" value="1" checked') == 1
    assert "Du erhältst keine Benachrichtigung" not in client.get("/tasks/").text
    # Nur die Übersicht aus: zählt nicht als „keine Benachrichtigung“.
    answer = client.post(
        "/account/notifications/tasks",
        data={"csrf_token": token, "assign": "1"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert PrefsStore(w.database).get(w.ids["anna"]) == Prefs(daily=False, assign=True)
    assert "Du erhältst keine Benachrichtigung" not in client.get("/tasks/").text
    # Beide aus: Hinweis bei anna selbst und an seiner Zeile im Board.
    client.post("/account/notifications/tasks", data={"csrf_token": token})
    assert PrefsStore(w.database).get(w.ids["anna"]) == Prefs(daily=False, assign=False)
    mine = client.get("/tasks/").text
    assert "weil du Tagesübersicht und Sofortnachricht unter Mein Konto abgeschaltet hast" in mine
    as_user(client, "admin")
    board = client.get("/tasks/board?team=Betrieb").text
    assert "erhält keine Benachrichtigung" in board
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        actions = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Benachrichtigung: Aufgaben einstellen'"
        ).fetchall()
    assert ("Tagesübersicht aus, Zuweisung aus",) in actions


def test_account_switches_only_for_people_of_the_app(portal) -> None:
    client, w, _ = portal
    w.users.create_user("fritz", "Ein-anderes-Passwort-2026!", "user", apps=["licenses"])
    token = as_user(client, "fritz")
    assert 'id="aufgaben"' not in client.get("/account/notifications").text
    answer = client.post("/account/notifications/tasks", data={"csrf_token": token, "daily": "1"})
    assert answer.status_code == 404

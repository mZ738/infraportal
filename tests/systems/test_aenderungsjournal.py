"""Von Hand eingetragene Änderungen im Verlauf eines Servers (systems/journal.py)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.dates import parse_moment
from infraportal.db import Database, latest_schema_version, utc_now
from infraportal.fielderrors import FormError
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.journal import JournalEntry, JournalInput, JournalStore, parse_journal
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import csrf_from, login, name_person
from .conftest import AUTH, OTHER, REPORT, report

PAGE = "/systems/systems/1"
NEW = f"{PAGE}/journal/new"
ZONE = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


@pytest.fixture
def database(settings: Settings, client: TestClient) -> Database:
    """Portal mit einem Server (zwei Meldungen, also einer gemeldeten Änderung) und Benutzern."""
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    software = [{"name": "Editor", "version": "2.0", "publisher": "Firma A", "installed": ""}]
    assert client.post(REPORT, json=report(software=software), headers=AUTH).status_code == 200
    db = Database(settings.database_path)
    users = Repository(db)
    for name, role in (("anna", ROLE_USER), ("ben", ROLE_USER), ("liest", ROLE_VIEWER)):
        users.create_user(name, OTHER, role, apps=["systems"])
    return db


def sign_in(client: TestClient, name: str) -> None:
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303


def send(client: TestClient, url: str, **fields: str):
    token = csrf_from(client.get("/account").text)
    return client.post(url, data={"csrf_token": token, **fields}, follow_redirects=False)


def entry(client: TestClient, **changes: str):
    fields = {
        "at": "24.12.2026 18:30",
        "text": "Arbeitsspeicher erhöht",
        "details": "",
        "ticket_reference": "",
    }
    return send(client, NEW, **{**fields, **changes})


def audit(database: Database) -> list[tuple[str, str, str]]:
    with database.connect() as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT actor, action, target FROM audit_log WHERE action LIKE '%ingetragene%'"
                " OR action = 'Änderung eintragen' ORDER BY id"
            )
        ]


# --- Eingaben -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw", ["24.12.2026 08:05", " 24.12.2026  8:05 ", "2026-12-24T08:05", "2026-12-24 08:05"]
)
def test_parse_moment_accepts_german_and_iso(raw: str) -> None:
    assert parse_moment(raw) == datetime(2026, 12, 24, 8, 5)


@pytest.mark.parametrize(
    "raw", ["", "24.12.2026", "08:05", "12/24/2026 08:05", "31.02.2026 08:05", "24.12.2026 24:00"]
)
def test_parse_moment_rejects_the_rest(raw: str) -> None:
    with pytest.raises(ValueError, match="als TT"):
        parse_moment(raw)


def test_local_time_is_stored_in_utc() -> None:
    winter = parse_journal("24.12.2026 18:30", "x", "", "", zone=ZONE, now=NOW)
    summer = parse_journal("24.07.2026 18:30", "x", "", "", zone=ZONE, now=NOW)
    assert winter.changed_at == datetime(2026, 12, 24, 17, 30, tzinfo=UTC)
    assert summer.changed_at == datetime(2026, 7, 24, 16, 30, tzinfo=UTC)


def test_an_unchanged_time_survives_the_repeated_hour() -> None:
    """02:30 gibt es am 25.10.2026 zweimal; der Text allein meint die erste."""
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    before = JournalEntry(changed_at=second, text="x", id=1, author_id=1, author="anna")
    kept = parse_journal("25.10.2026 02:30", "y", "", "", zone=ZONE, now=NOW, before=before)
    assert kept.changed_at == second


def test_all_errors_are_named_at_once() -> None:
    with pytest.raises(FormError) as caught:
        parse_journal("29.12.2026 13:01", " ", "x" * 4001, "1" * 51, zone=ZONE, now=NOW)
    assert list(caught.value.errors) == ["at", "text", "details", "ticket_reference"]
    assert "Zukunft" in caught.value.errors["at"]
    for raw in ("01.01.0001 00:00", "31.12.9999 23:59"):
        with pytest.raises(FormError):
            parse_journal(raw, "x", "", "", zone=ZONE, now=NOW)
    parse_journal("29.12.2026 13:00", "x", "", "", zone=ZONE, now=NOW)


# --- Seiten -------------------------------------------------------------------------------------


def test_entries_mix_with_reported_changes(
    client: TestClient, database: Database, settings: Settings
) -> None:
    person = name_person(settings.database_path, "anna", "Muster, Anna")
    sign_in(client, "anna")
    form = client.get(NEW).text
    assert re.search(r'name="at" value="\d\d\.\d\d\.\d{4} \d\d:\d\d"', form)
    done = entry(client, details="Zeile 1\nZeile <2>", ticket_reference="123456")
    assert done.headers["location"] == f"{PAGE}?msg=journal_added#changes"
    now = utc_now().astimezone(settings.display_timezone)
    assert entry(client, at=now.strftime("%d.%m.%Y %H:%M"), text="Danach").status_code == 303

    page = client.get(PAGE).text
    table = page[page.index('id="changes"') :]
    # Die gemeldete Änderung ist von eben; der erste Eintrag liegt davor.
    assert table.index("Version geändert") < table.index("Arbeitsspeicher erhöht")
    assert "Danach" in table
    assert person in table
    assert "Zeile 1\nZeile &lt;2&gt;" in table
    assert "123456" in table
    assert "24.12.2026 18:30" in table

    only = client.get(f"{PAGE}?verlauf=eingetragen").text
    only = only[only.index('id="changes"') :]
    assert "Arbeitsspeicher erhöht" in only
    assert "Version geändert" not in only
    assert audit(database)[0] == (
        "anna",
        "Änderung eintragen",
        "web01.firma.example: 24.12.2026 18:30 Arbeitsspeicher erhöht (Ticket 123456)",
    )


def test_an_invalid_form_keeps_its_values(client: TestClient, database: Database) -> None:
    sign_in(client, "anna")
    answer = entry(client, at="gestern", details="bleibt stehen")
    assert answer.status_code == 400
    assert "Fehler: Änderung eintragen" in answer.text
    assert 'value="gestern"' in answer.text
    assert "bleibt stehen" in answer.text
    assert JournalStore(database).for_system(1) == []
    assert audit(database) == []


def test_only_the_author_and_admins_change_an_entry(client: TestClient, database: Database) -> None:
    sign_in(client, "anna")
    entry(client)
    number = JournalStore(database).for_system(1)[0].id
    edit, delete = f"{PAGE}/journal/{number}/edit", f"{PAGE}/journal/{number}/delete"
    assert f'href="{edit}"' in client.get(PAGE).text
    fields = {"at": "24.12.2026 19:00", "text": "Platte vergrößert", "details": "neu"}

    for name in ("ben", "liest"):
        sign_in(client, name)
        page = client.get(PAGE).text
        assert "Arbeitsspeicher erhöht" in page
        assert f'href="{edit}"' not in page
        assert client.get(edit).status_code == 403
        assert send(client, edit, **fields).status_code == 403
        assert send(client, delete, confirm="1").status_code == 403
    assert f'href="{NEW}"' not in client.get(PAGE).text
    assert client.get(NEW).status_code == 403
    assert entry(client).status_code == 403

    client.cookies.clear()
    login(client)
    assert 'value="24.12.2026 18:30"' in client.get(edit).text
    assert send(client, edit, **fields).status_code == 303
    [changed] = JournalStore(database).for_system(1)
    assert (changed.text, changed.details, changed.author) == ("Platte vergrößert", "neu", "anna")
    assert audit(database)[-1][1:] == (
        "Eingetragene Änderung bearbeiten",
        "web01.firma.example: 24.12.2026 18:30 Arbeitsspeicher erhöht →"
        " 24.12.2026 19:00 Platte vergrößert, Einzelheiten geändert",
    )

    sign_in(client, "anna")
    assert send(client, delete).status_code == 400
    assert send(client, delete, confirm="1").status_code == 303
    assert JournalStore(database).for_system(1) == []
    assert send(client, delete, confirm="1").status_code == 404
    assert [action for _, action, _ in audit(database)] == [
        "Änderung eintragen",
        "Eingetragene Änderung bearbeiten",
        "Eingetragene Änderung löschen",
    ]


def test_a_token_is_required(client: TestClient, database: Database) -> None:
    sign_in(client, "anna")
    data = {"at": "24.12.2026 18:30", "text": "ohne Token"}
    assert client.post(NEW, data=data).status_code == 403
    assert JournalStore(database).for_system(1) == []


def test_another_team_neither_reads_nor_writes(client: TestClient, database: Database) -> None:
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO servers (system_id, name, team, created_at, updated_at) VALUES"
            " (1, 'web01.firma.example', 'Betrieb', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
        )
    sign_in(client, "anna")
    entry(client)
    number = JournalStore(database).for_system(1)[0].id
    Repository(database).set_teams("anna", ("Einkauf",), restricted=True)
    sign_in(client, "anna")
    edit = f"{PAGE}/journal/{number}/edit"
    assert client.get(PAGE).status_code == 404
    assert client.get(NEW).status_code == 404
    assert client.get(edit).status_code == 404
    assert entry(client, text="fremd").status_code == 404
    assert send(client, edit, at="24.12.2026 18:30", text="fremd").status_code == 404
    assert send(client, f"{PAGE}/journal/{number}/delete", confirm="1").status_code == 404
    assert [e.text for e in JournalStore(database).for_system(1)] == ["Arbeitsspeicher erhöht"]
    Repository(database).set_teams("anna", ("Betrieb",), restricted=True)
    sign_in(client, "anna")
    assert "Arbeitsspeicher erhöht" in client.get(PAGE).text


def test_a_deleted_account_leaves_its_entry(client: TestClient, database: Database) -> None:
    sign_in(client, "anna")
    entry(client)
    Repository(database).delete_user("anna")
    Repository(database).create_user("anna", OTHER, ROLE_USER, apps=["systems"])
    [left] = JournalStore(database).for_system(1)
    assert (left.author, left.author_id) == ("anna", None)
    # Ein neues Konto gleichen Namens erbt das Recht nicht.
    sign_in(client, "anna")
    assert client.get(f"{PAGE}/journal/{left.id}/edit").status_code == 403


# --- Lebensdauer --------------------------------------------------------------------------------


def _reported(name: str, **more: object):
    return parse_report(report(name=name, fqdn=name, **more))


def test_entries_move_when_systems_merge_and_go_with_the_server(
    client: TestClient, database: Database
) -> None:
    user = Repository(database).active_user(1)
    assert user is not None
    systems, store = SystemRepository(database), JournalStore(database)
    other = systems.store_report(_reported("web02.firma.example")).system_id
    store.add(1, JournalInput(NOW, "am ersten"), user)
    store.add(other, JournalInput(NOW - timedelta(days=1), "am zweiten"), user)
    kept = systems.rename_system(1, "web02.firma.example")
    assert [e.text for e in store.for_system(kept)] == ["am ersten", "am zweiten"]
    assert systems.delete_system(kept)
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM system_journal").fetchone()[0] == 0


def test_the_retention_keeps_entries(client: TestClient, database: Database) -> None:
    user = Repository(database).active_user(1)
    assert user is not None
    systems, store = SystemRepository(database), JournalStore(database)
    store.add(1, JournalInput(NOW - timedelta(days=4000), "lange her"), user)
    assert systems.changes(1)
    later = utc_now() + timedelta(days=100)
    systems.store_report(_reported("web03.firma.example"), now=later, history_days=30)
    assert systems.changes(1) == []
    assert [e.text for e in store.for_system(1)] == ["lange her"]


def test_a_vanished_entry_rolls_the_audit_back(client: TestClient, database: Database) -> None:
    """Zwei löschen zugleich: Der zweite bekommt 404, ohne Eintrag im Änderungsprotokoll."""
    user = Repository(database).active_user(1)
    assert user is not None
    store = JournalStore(database)
    store.add(1, JournalInput(NOW, "x"), user)
    [found] = store.for_system(1)
    store.delete(found.id)
    login(client)
    original = JournalStore.get
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(JournalStore, "get", lambda *_: replace(found))
        answer = send(client, f"{PAGE}/journal/{found.id}/delete", confirm="1")
    assert JournalStore.get is original
    assert answer.status_code == 404
    assert audit(database) == []


def test_migration_141_keeps_systems_and_starts_empty(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    systems = SystemRepository(database)
    systems.store_report(_reported("web01.firma.example"))
    systems.store_report(_reported("web01.firma.example", software=[]))
    before = systems.changes(1)
    assert before
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE system_journal")
        conn.execute("PRAGMA user_version = 140")
    Database(path).migrate()
    assert database.schema_version() == latest_schema_version() >= 141
    assert systems.changes(1) == before
    assert JournalStore(database).for_system(1) == []

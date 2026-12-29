"""Anmerkung zu einem Bericht: je Bericht, Zeitraum und Team (reports/notes.py)."""

from __future__ import annotations

import html
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.audit import AuditFilter, AuditLog
from infraportal.config import FIREWALL_APP, VULNERABILITIES_APP, Settings
from infraportal.db import Database, utc_now
from infraportal.notifications.report_abo import ReportAbo, ReportAboRunner
from infraportal.notifications.store import UserReceiverStore
from infraportal.reports import notes
from infraportal.reports.kinds import KINDS, SUMMARY, TICKETS, VULN
from infraportal.reports.notes import MAX_TEXT, NoteStore
from infraportal.reports.period import month_period
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox
from infraportal.suggestions import SuggestionStore

from ..conftest import csrf_from, login
from .test_berichte import OTHER, client, settings, today_of  # noqa: F401 - Fixtures
from .test_management_summary import pdf_text
from .test_sachgebiet_verlaeufe import own_server

ADMIN = "admin"
pytestmark = pytest.mark.usefixtures("client")


def month(settings: Settings):  # noqa: F811
    today = today_of(settings)
    found = month_period(today.strftime("%Y-%m"), today)
    assert found is not None
    return found


def person(settings: Settings, name: str, role: str, teams: tuple[str, ...] = ()) -> None:  # noqa: F811
    users = Repository(Database(settings.database_path))
    users.create_user(name, OTHER, role)
    if teams:
        users.set_teams(name, teams, restricted=True)


def as_user(client: TestClient, name: str) -> None:  # noqa: F811
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303


def form(client: TestClient, settings: Settings, **values: str) -> dict[str, str]:  # noqa: F811
    page = client.get("/reports/zusammenfassung").text
    return {
        "csrf_token": csrf_from(page),
        "report": SUMMARY,
        "period": month(settings).key,
        "team": "",
        "text": "Wartungsfenster verschoben.",
        "seen": "",
    } | values


def send(client: TestClient, data: dict[str, str], what: str = ""):  # noqa: F811
    return client.post(f"/reports/anmerkung{what}", data=data, follow_redirects=False)


def stored(settings: Settings) -> list[tuple[str, str, str]]:  # noqa: F811
    with Database(settings.database_path).connect() as conn:
        rows = conn.execute("SELECT report, team, text FROM report_notes ORDER BY id").fetchall()
    return [tuple(row) for row in rows]


def seen_in(page: str) -> str:
    found = re.search(r'name="seen" value="([^"]*)"', page)
    assert found is not None
    return found[1]


def test_a_user_writes_edits_and_deletes(client: TestClient, settings: Settings) -> None:  # noqa: F811
    person(settings, "schreiber", ROLE_USER)
    as_user(client, "schreiber")
    answer = send(client, form(client, settings, text="Erste Zeile\r\n<b>zweite</b> & Zeile\r\n"))
    assert answer.status_code == 303
    page = client.get(answer.headers["location"]).text
    assert "Anmerkung gespeichert." in page
    assert f"Erste Zeile\n{html.escape('<b>zweite</b> & Zeile')}</p>" in page
    assert "<b>zweite</b>" not in page
    assert "schreiber" in page

    # Ein anderer Bericht oder Zeitraum hat seine eigene Anmerkung.
    assert "zweite" not in client.get("/reports/schwachstellen").text
    week = client.get(f"/reports/zusammenfassung?week={today_of(settings):%G-W%V}").text
    assert "zweite" not in week

    data = form(client, settings, text="Neu gefasst", seen=seen_in(page))
    assert send(client, data).status_code == 303
    assert stored(settings) == [(SUMMARY, "", "Neu gefasst")]

    data["seen"] = seen_in(client.get("/reports/zusammenfassung").text)
    assert send(client, data, "/delete").headers["location"].endswith("&msg=note_confirm")
    assert len(stored(settings)) == 1
    gone = send(client, data | {"confirm": "1"}, "/delete")
    assert gone.headers["location"].endswith("&msg=note_deleted")
    assert stored(settings) == []

    log = AuditLog(Database(settings.database_path))
    # Der Versuch ohne Bestätigung steht wie überall nur mit seiner Adresse im Protokoll.
    entries = log.entries(filters=AuditFilter(text="Anmerkung zum Bericht"))
    title = f"Management-Summary {month(settings).title}"
    assert [(e.action, e.target, e.actor) for e in entries] == [
        ("Anmerkung zum Bericht löschen", title, "schreiber"),
        ("Anmerkung zum Bericht speichern", title, "schreiber"),
        ("Anmerkung zum Bericht speichern", title, "schreiber"),
    ]


def test_read_only_sees_but_never_writes(client: TestClient, settings: Settings) -> None:  # noqa: F811
    login(client)
    assert send(client, form(client, settings)).status_code == 303
    person(settings, "leserin", ROLE_VIEWER)
    as_user(client, "leserin")
    page = client.get("/reports/zusammenfassung").text
    assert "Wartungsfenster verschoben." in page
    assert "/reports/anmerkung" not in page
    data = form(client, settings, text="fremd", confirm="1")
    with Database(settings.database_path).connect() as conn:
        data["seen"] = conn.execute("SELECT updated_at FROM report_notes").fetchone()[0]
    assert send(client, data).status_code == 403
    assert send(client, data, "/delete").status_code == 403
    assert stored(settings) == [(SUMMARY, "", "Wartungsfenster verschoben.")]


def test_every_post_of_the_app_needs_a_token(client: TestClient, settings: Settings) -> None:  # noqa: F811
    login(client)
    data = form(client, settings, confirm="1") | {"csrf_token": "falsch"}
    assert send(client, data).status_code == 403
    assert send(client, data, "/delete").status_code == 403
    assert stored(settings) == []


@pytest.mark.parametrize(
    "change",
    [
        {"report": "unbekannt"},
        {"period": "2001-01"},
        {"period": ""},
        {"team": "gibt es nicht"},
        {"report": TICKETS, "team": "SG-A"},
    ],
)
def test_unknown_targets_are_not_found(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    change: dict[str, str],
) -> None:
    own_server(settings)
    login(client)
    assert send(client, form(client, settings) | change).status_code == 404
    assert stored(settings) == []


@pytest.mark.parametrize("text", ["", "  \r\n ", "x" * (MAX_TEXT + 1)])
def test_a_bad_text_comes_back_with_its_message(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    text: str,
) -> None:
    login(client)
    answer = send(client, form(client, settings, text=text))
    assert answer.status_code == 400
    assert "Bitte korrigieren" in answer.text
    assert text in answer.text
    assert stored(settings) == []


def test_the_limit_counts_line_breaks_once(client: TestClient, settings: Settings) -> None:  # noqa: F811
    login(client)
    text = "\r\n".join(["x" * 9] * (MAX_TEXT // 10))
    assert send(client, form(client, settings, text=text)).status_code == 303
    assert len(stored(settings)[0][2]) == MAX_TEXT - 1


def test_a_change_of_someone_else_is_not_lost(client: TestClient, settings: Settings) -> None:  # noqa: F811
    login(client)
    data = form(client, settings, text="Meine Fassung")
    assert send(client, data | {"text": "Fremde Fassung"}).status_code == 303
    answer = send(client, data)
    assert answer.status_code == 409
    assert "inzwischen geändert" in answer.text
    assert "Fremde Fassung" in answer.text
    assert "Meine Fassung" in answer.text
    assert stored(settings) == [(SUMMARY, "", "Fremde Fassung")]
    gone = send(client, data | {"confirm": "1"}, "/delete")
    assert gone.headers["location"].endswith("&msg=note_changed")
    assert len(stored(settings)) == 1
    assert send(client, data | {"seen": seen_in(answer.text)}).status_code == 303
    assert stored(settings) == [(SUMMARY, "", "Meine Fassung")]


def test_the_note_of_a_report_needs_its_app(client: TestClient, settings: Settings) -> None:  # noqa: F811
    person(settings, "schreiber", ROLE_USER)
    database = Database(settings.database_path)
    with database.transaction() as conn:
        conn.execute(
            "DELETE FROM user_app_roles WHERE app = ? AND user_id ="
            " (SELECT id FROM users WHERE username = 'schreiber')",
            (VULNERABILITIES_APP,),
        )
    as_user(client, "schreiber")
    assert send(client, form(client, settings, report=VULN)).status_code == 403
    assert send(client, form(client, settings)).status_code == 303


def test_restricted_users_only_reach_their_teams(client: TestClient, settings: Settings) -> None:  # noqa: F811
    database = own_server(settings)
    login(client)
    for team, text in (("", "Text für alle"), ("SG-A", "Text zu A"), ("SG-B", "Text zu B")):
        assert send(client, form(client, settings, team=team, text=text)).status_code == 303
    person(settings, "eng", ROLE_USER, ("SG-A",))
    as_user(client, "eng")
    alle = client.get("/reports/zusammenfassung").text
    eigen = client.get("/reports/zusammenfassung?team=SG-A").text
    fremd = client.get("/reports/zusammenfassung?team=SG-B").text
    assert "Text zu A" in eigen
    for page in (alle, fremd):
        assert "Text " not in page
        assert "/reports/anmerkung" not in page
    assert "Text zu B" not in eigen
    assert b"Text zu A" in pdf_text(client.get("/reports/zusammenfassung.pdf?team=SG-A").content)
    assert b"Text " not in pdf_text(client.get("/reports/zusammenfassung.pdf").content)

    assert send(client, form(client, settings, text="x")).status_code == 403
    assert send(client, form(client, settings, team="SG-B", text="x")).status_code == 404
    assert send(client, form(client, settings, report=TICKETS, text="x")).status_code == 403
    data = form(client, settings, team="SG-A", text="Von eng", seen=seen_in(eigen))
    assert send(client, data).status_code == 303
    assert [text for _, _, text in stored(settings)] == ["Text für alle", "Von eng", "Text zu B"]

    # Auch am Speicher vorbei an den Prüfungen der Seite.
    kind, period = KINDS[SUMMARY], month(settings)
    with teamscope.restricted(("SG-A",)):
        assert NoteStore(database).get(kind, period, "SG-B") is None
        assert not notes.writable("")
        assert not notes.writable("SG-B")


def test_the_pdf_carries_the_note(client: TestClient, settings: Settings) -> None:  # noqa: F811
    login(client)
    assert b"Anmerkung" not in pdf_text(client.get("/reports/zusammenfassung.pdf").content)
    send(client, form(client, settings, text="Zeile eins\nZeile zwei (geprüft)"))
    body = pdf_text(client.get("/reports/zusammenfassung.pdf").content)
    assert b"(Anmerkung)" in body
    assert b"(Zeile eins)" in body
    assert "Zeile zwei \\(geprüft\\)".encode("cp1252") in body


def test_the_subscription_shows_the_note_its_owner_may_see(
    settings: Settings,  # noqa: F811
    tmp_path: Path,
) -> None:
    database = own_server(settings)
    person(settings, "eng", ROLE_USER, ("SG-A",))
    period = month(settings)
    store = NoteStore(database)
    for team, text in (("", "Text für alle"), ("SG-A", "Text zu A")):
        store.save(KINDS[SUMMARY], period, team, text, ADMIN, "")
    with database.connect() as conn:
        ids = {row["username"]: row["id"] for row in conn.execute("SELECT id, username FROM users")}
    sent: list[bytes] = []
    runner = ReportAboRunner(
        database,
        settings,
        user_receivers=UserReceiverStore(database, lambda: SecretBox(tmp_path / "abo.key")),
        send=lambda _abo, _found, _link, document: sent.append(pdf_text(document)),
    )
    for name, team in ((ADMIN, ""), ("eng", ""), ("eng", "SG-A")):
        abo = ReportAbo(1, ids[name], 1, "monat", team, True, "", None, True, "")
        assert runner.send(abo, period, utc_now())[0]
    everyone, own, filtered = sent
    assert "Text für alle".encode("cp1252") in everyone
    assert b"Anmerkung" not in own
    assert b"Text zu A" in filtered


def test_a_renamed_team_keeps_its_note(client: TestClient, settings: Settings) -> None:  # noqa: F811
    database = own_server(settings)
    store, kind, period = NoteStore(database), KINDS[SUMMARY], month(settings)
    store.save(kind, period, "SG-A", "Text zu A", ADMIN, "")
    names = SuggestionStore(database, (FIREWALL_APP,))
    names.rename("team", "SG-A", "SG-C", apply_to_records=True)
    found = store.get(kind, period, "SG-C")
    assert found is not None
    assert found.text == "Text zu A"
    assert store.get(kind, period, "SG-A") is None


def test_the_byline_names_time_in_local_zone(client: TestClient, settings: Settings) -> None:  # noqa: F811
    database = Database(settings.database_path)
    store, kind, period = NoteStore(database), KINDS[SUMMARY], month(settings)
    store.save(kind, period, "", "Text", ADMIN, "")
    note = store.get(kind, period, "")
    assert note is not None
    assert utc_now() - note.updated_at < timedelta(minutes=1)
    local = note.updated_at.astimezone(settings.display_timezone)
    assert note.printed(database, settings.display_timezone)[1].endswith(f"{local:%d.%m.%Y %H:%M}")

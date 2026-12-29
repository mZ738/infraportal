# ruff: noqa: F811 - die Fixtures board, client und settings kommen aus test_ticket_uebersicht
"""Seit 3.28.0: Tickets je Status und Projekt, mit Verlauf und Bericht.

Anzahl je Status (neu, aktiv, erledigt usw.) je Projekt, die
verfügbaren Status je Projekt aus Azure DevOps gelesen. Es gelten dieselben Typen wie in
der Übersicht; Bestand je Status, dazu „im Zeitraum abgeschlossen“.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.integrations.azuredevops.client import AzureDevOpsClient, AzureDevOpsError
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.ticketboard.collect import collect
from infraportal.ticketboard.config import BoardSettings
from infraportal.ticketboard.leadtime import LeadRepository
from infraportal.ticketboard.state_view import matrix, period_projects, project_rows, spark_points
from infraportal.ticketboard.states import (
    COMPLETED,
    QUERY_LIMIT,
    StateCount,
    StateRepository,
    closed_tickets,
    count_states,
    done_per_day,
    project_states,
)

from ..conftest import FakeDevops, login
from .test_ticket_uebersicht import (  # noqa: F401 - Fixtures
    OTHER,
    FakeBoard,
    board,
    client,
    fetched,
    settings,
)

SETTINGS = BoardSettings(excluded_types=("User Story", "Epic"))
TODAY = date(2026, 11, 28)


def repo(settings: Settings) -> StateRepository:
    database = Database(settings.database_path)
    database.migrate()
    return StateRepository(database)


# --- Zählen -------------------------------------------------------------------------------------


def test_states_come_from_the_project_and_its_counted_types(board: FakeBoard) -> None:
    # „Gelöst“ kennt nur der Typ Fehler; User Story und Epic zählen nicht und werden nicht gefragt.
    assert project_states(board, "Projekt A", SETTINGS) == {
        "Neu": "Proposed",
        "Aktiv": "InProgress",
        "Gelöst": "Resolved",
        "Erledigt": "Completed",
    }
    assert "Entfernt" in project_states(board, "Projekt B", SETTINGS)


def test_one_counting_query_per_state(board: FakeBoard) -> None:
    board.state_counts = {"= 'Neu'": 4, "= 'Aktiv'": 7, "= 'Erledigt'": QUERY_LIMIT + 5}
    states = project_states(board, "O'Neil", SETTINGS)
    counts = count_states(board, "O'Neil", states, SETTINGS)
    assert [(c.state, c.category, c.count, c.capped) for c in counts] == [
        ("Neu", "Proposed", 4, False),
        ("Aktiv", "InProgress", 7, False),
        ("Gelöst", "Resolved", 0, False),
        ("Erledigt", "Completed", QUERY_LIMIT, True),
    ]
    assert counts[-1].text == f"{QUERY_LIMIT} oder mehr"
    query = board.count_queries[0]
    assert query == (
        "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = 'O''Neil'"
        " AND [System.State] = 'Neu' AND [System.WorkItemType] NOT IN ('User Story', 'Epic')"
    )
    assert len(board.count_queries) == 4


def test_done_is_counted_per_day_of_the_state_change(board: FakeBoard) -> None:
    field = "Microsoft.VSTS.Common.StateChangeDate"
    board.state_counts = {"IN ('Erledigt')": 4}
    board.items = [
        {"id": 1, "fields": {"System.Id": 1, field: "2026-11-28T08:00:00Z"}},
        {"id": 2, "fields": {"System.Id": 2, field: "2026-11-27T23:30:00Z"}},
        {"id": 3, "fields": {"System.Id": 3, field: "2026-11-25T10:00:00Z"}},
        {"id": 4, "fields": {"System.Id": 4, field: "kein Datum"}},
    ]
    states = {"Aktiv": "InProgress", "Erledigt": COMPLETED}
    closed = closed_tickets(board, "Projekt A", states, SETTINGS, field, UTC)
    days = done_per_day(closed, TODAY)
    assert len(days) == 8
    assert days[TODAY] == 1
    assert days[TODAY - timedelta(days=1)] == 1
    assert days[TODAY - timedelta(days=3)] == 1
    assert sum(days.values()) == 3
    assert "[Microsoft.VSTS.Common.StateChangeDate] >= @Today - 7" in board.count_queries[-1]
    # Ohne abgeschlossenen Status: nichts zu fragen, alle Tage 0.
    board.count_queries.clear()
    assert closed_tickets(board, "P", {"Aktiv": "InProgress"}, SETTINGS, field, UTC) == []
    assert set(done_per_day([], TODAY).values()) == {0}
    assert board.count_queries == []


def test_collect_keeps_the_old_state_of_a_failing_project(
    settings: Settings, board: FakeBoard
) -> None:
    repository = repo(settings)
    leads = LeadRepository(Database(settings.database_path))
    board.state_counts = {"= 'Neu'": 3}
    notes: list[str] = []
    known = {"Microsoft.VSTS.Common.StateChangeDate"}
    yesterday = TODAY - timedelta(days=1)
    assert (
        collect(
            board,
            repository,
            leads,
            ["Projekt A", "Projekt B"],
            SETTINGS,
            known,
            yesterday,
            UTC,
            notes.append,
        )
        == 2
    )
    board.broken_projects = {"Projekt B"}
    board.state_counts = {"= 'Neu'": 5}
    assert (
        collect(
            board,
            repository,
            leads,
            ["Projekt A", "Projekt B"],
            SETTINGS,
            known,
            TODAY,
            UTC,
            notes.append,
        )
        == 1
    )
    assert notes == ["Status von Projekt B nicht lesbar (Azure DevOps antwortete mit HTTP 404)"]
    today = {(c.project, c.state): c.count for c in repository.on(TODAY)}
    assert today[("Projekt A", "Neu")] == 5
    assert not [key for key in today if key[0] == "Projekt B"]
    assert {c.project for c in repository.on(yesterday)} == {"Projekt A", "Projekt B"}
    # Ein zweiter Lauf am selben Tag überschreibt.
    board.state_counts = {"= 'Neu'": 6}
    collect(board, repository, leads, ["Projekt A"], SETTINGS, known, TODAY, UTC, notes.append)
    assert {(c.project, c.state): c.count for c in repository.on(TODAY)}[("Projekt A", "Neu")] == 6
    # Ohne das Feld für den Zustandswechsel zählt das Änderungsdatum, und das steht dabei.
    board.count_queries.clear()
    board.state_counts = {"IN ('Erledigt')": 0}
    collect(board, repository, leads, ["Projekt A"], SETTINGS, set(), TODAY, UTC, notes.append)
    assert any("[System.ChangedDate] >= @Today - 7" in query for query in board.count_queries)
    assert repository.done(TODAY, TODAY)["Projekt A"] == (0, False)


# --- Auswertung ---------------------------------------------------------------------------------


def filled(settings: Settings) -> StateRepository:
    repository = repo(settings)
    for back, new, active, done in (
        (30, 9, 5, 100),
        (7, 6, 8, 120),
        (1, 5, 9, 126),
        (0, 4, 9, 130),
    ):
        day = TODAY - timedelta(days=back)
        repository.record(
            day,
            [
                StateCount("Projekt A", "Neu", "Proposed", new),
                StateCount("Projekt A", "Aktiv", "InProgress", active),
                StateCount("Projekt A", "Erledigt", "Completed", done),
                StateCount("Projekt B", "Neu", "Proposed", 2),
                StateCount("Projekt B", "Entfernt", "Removed", 1),
            ],
            ["Projekt A", "Projekt B"],
        )
    repository.record_done(
        "Projekt A", {TODAY: 4, TODAY - timedelta(days=1): 6, TODAY - timedelta(days=20): 9}, True
    )
    return repository


def test_rows_of_a_project_show_now_and_before(settings: Settings) -> None:
    rows = project_rows(filled(settings), "Projekt A", TODAY)
    assert [
        (r.now.state, r.now.count, r.week_ago, r.month_ago, r.low, r.high, r.days) for r in rows
    ] == [
        ("Neu", 4, 6, 9, 4, 9, 4),
        ("Aktiv", 9, 8, 5, 5, 9, 4),
        ("Erledigt", 130, 120, 100, 100, 130, 4),
    ]
    assert rows[0].category_title == "vorgeschlagen"
    assert rows[0].is_open
    assert not rows[2].is_open
    assert len(rows[0].points.split(" ")) == 4
    assert spark_points([5]) == ""
    assert spark_points([]) == ""


def test_matrix_sums_categories_per_project(settings: Settings) -> None:
    rows, categories = matrix(filled(settings).on(TODAY))
    assert [key for key, _ in categories] == ["Proposed", "InProgress", "Completed", "Removed"]
    assert [(r.project, r.open, r.total) for r in rows] == [
        ("Projekt A", 13, 143),
        ("Projekt B", 2, 3),
    ]


def test_a_period_compares_first_and_last_day(settings: Settings) -> None:
    repository = filled(settings)
    projects, start, end = period_projects(repository, date(2026, 11, 1), TODAY)
    assert (start, end) == (TODAY - timedelta(days=7), TODAY)
    project_a = projects[0]
    assert project_a.project == "Projekt A"
    assert [(s.state, s.start, s.end, s.change) for s in project_a.states] == [
        ("Neu", 6, 4, -2),
        ("Aktiv", 8, 9, 1),
        ("Erledigt", 120, 130, 10),
    ]
    assert (project_a.open_start, project_a.open_end, project_a.open_change) == (14, 13, -1)
    assert (project_a.done, project_a.done_exact) == (19, True)
    assert projects[1].done is None
    # Eine Woche: nur die Tage der Woche zählen.
    week, start, _ = period_projects(repository, TODAY - timedelta(days=5), TODAY)
    assert start == TODAY - timedelta(days=1)
    assert week[0].done == 10
    assert period_projects(repository, date(2026, 1, 1), date(2026, 1, 31)) == ([], None, None)


# --- Seiten -------------------------------------------------------------------------------------


def test_the_fetch_records_the_states_and_the_page_shows_them(
    client: TestClient,
    board: FakeBoard,
    settings: Settings,
) -> None:
    board.state_counts = {"= 'Neu'": 3, "= 'Aktiv'": 8, "= 'Erledigt'": 40}
    fetched(client)
    assert "<h2>Tickets je Status" not in client.get("/ticketboard/").text
    page = client.get("/ticketboard/", params={"tab": "status"}).text
    assert "<h2>Tickets je Status</h2>" in page
    assert '<th scope="col">vorgeschlagen</th><th scope="col">in Arbeit</th>' in page
    assert 'href="/ticketboard/?project=Projekt+A&amp;tab=status">Projekt A</a>' in page
    assert '<td data-label="offen"><strong>11</strong></td>' in page
    one = client.get("/ticketboard/", params={"project": "Projekt A", "tab": "status"}).text
    assert "<h2>Tickets je Status in Projekt A</h2>" in one
    for state in ("Neu", "Aktiv", "Gelöst", "Erledigt"):
        assert f'<th scope="row">{state}</th>' in one
    assert '<td data-label="heute"><strong>40</strong></td>' in one
    assert "noch kein Verlauf" in one
    assert 'href="/reports/tickets"' in one
    # Gezählt werden nur die Projekte der Einstellung, nicht „Einkauf“.
    assert all("Einkauf" not in query for query in board.count_queries)
    # Nur Zahlen in der Datenbank.
    with Database(settings.database_path).connect() as conn:
        stored = repr([tuple(r) for r in conn.execute("SELECT * FROM board_state_counts")])
    for word in ("Erika", "Beispiel", "FIRMA"):
        assert word not in stored


def test_the_ticket_report(client: TestClient, board: FakeBoard, settings: Settings) -> None:
    assert client.get("/reports/tickets", follow_redirects=False).status_code == 303
    board.state_counts = {"= 'Neu'": 3, "= 'Aktiv'": 8, "= 'Erledigt'": 40}
    fetched(client)
    page = client.get("/reports/tickets").text
    assert "<h1>Ticketbericht " in page
    assert 'aria-current="page">Tickets</a>' in page
    assert page.count('<section class="card report-section">') == 2
    assert (
        '<th scope="row">Aktiv</th><td class="muted">in Arbeit</td><td class="num">8</td>' in page
    )
    assert '<th scope="row" colspan="2">Offen</th><td class="num">11</td>' in page
    assert "Abgeschlossen <span" in page
    year, week, _ = utc_now().astimezone(settings.display_timezone).date().isocalendar()
    weekly = client.get("/reports/tickets", params={"week": f"{year:04d}-W{week:02d}"}).text
    assert f'Ticketbericht <span class="report-when">KW {week}/{year}</span></h1>' in weekly
    # Die Übersicht verweist darauf und nennt die Summe.
    overall = client.get("/reports/").text
    assert 'href="/reports/tickets?month=' in overall
    assert "2 Projekte</span></dt>" in overall
    assert '<dd class="report-value">22</dd>' in overall
    client.post(
        "/logout", data={"csrf_token": overall.split('name="csrf_token" value="')[1].split('"')[0]}
    )
    Repository(Database(settings.database_path)).create_user(
        "fremd", OTHER, ROLE_VIEWER, apps=["tickets"]
    )
    assert login(client, "fremd", OTHER).status_code == 303
    assert client.get("/reports/tickets").status_code == 403
    # Auch mit Zugriff auf Berichte nicht: Es fehlt die Ticket-Übersicht.
    Repository(Database(settings.database_path)).set_app_role("fremd", "reports", ROLE_VIEWER)
    assert client.get("/reports/").status_code == 200
    assert client.get("/reports/tickets").status_code == 403


def test_before_the_first_count_the_report_says_so(client: TestClient) -> None:
    login(client)
    page = client.get("/reports/tickets").text
    assert "Für diesen Zeitraum gibt es keinen Stand der Tickets je Status." in page
    assert "Noch kein Stand je Status." in client.get("/ticketboard/?tab=status").text


# --- Client gegen eine gefälschte REST-API ------------------------------------------------------


def test_the_client_reads_types_states_and_limited_queries(
    devops: tuple[str, type[FakeDevops]],
) -> None:
    url, handler = devops
    api = AzureDevOpsClient(AzureDevOpsConfig(url=url, pat="p" * 52))
    handler.body = json.dumps({"value": [{"name": "Aufgabe"}, {"name": "Fehler"}, {}]}).encode()
    assert api.work_item_types("Projekt A") == ["Aufgabe", "Fehler"]
    assert (
        handler.received[-1][0] == "/Sammlung/Projekt%20A/_apis/wit/workitemtypes?api-version=7.0"
    )
    handler.body = json.dumps(
        {"value": [{"name": "Aktiv", "category": "InProgress"}, {"name": "Alt"}]}
    ).encode()
    assert api.type_states("Projekt A", "User Story") == [("Aktiv", "InProgress"), ("Alt", "")]
    assert handler.received[-1][0].startswith(
        "/Sammlung/Projekt%20A/_apis/wit/workitemtypes/User%20Story/states?"
    )
    handler.body = json.dumps({"workItems": [{"id": 1}, {"id": 2}]}).encode()
    assert api.query_ids("SELECT x", 20000) == [1, 2]
    assert "%24top=20000" in handler.received[-1][0]
    assert api.query_ids("SELECT x") == [1, 2]
    assert "top" not in handler.received[-1][0]
    handler.status = 404
    with pytest.raises(AzureDevOpsError, match="HTTP 404"):
        api.work_item_types("Gibt es nicht")


def test_now_is_not_needed_for_the_counts() -> None:
    assert datetime(2026, 11, 28, tzinfo=UTC).date() == TODAY

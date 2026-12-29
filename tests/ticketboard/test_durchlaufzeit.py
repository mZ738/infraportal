# ruff: noqa: F811 - die Fixtures board, client und settings kommen aus test_ticket_uebersicht
"""Durchlaufzeit je Projekt und Monat, Alter der offenen Tickets; ohne Personen."""

from __future__ import annotations

import re
from datetime import UTC, date, timedelta

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.integrations.azuredevops.client import AzureDevOpsError
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.ticketboard import collect as collect_module
from infraportal.ticketboard.collect import collect
from infraportal.ticketboard.config import BoardSettings
from infraportal.ticketboard.lead_view import export_rows, lead_view, summarize
from infraportal.ticketboard.leadtime import LeadRepository, first_month
from infraportal.ticketboard.states import (
    STATE_CHANGE_FIELD,
    ClosedTicket,
    StateRepository,
    closed_tickets,
    open_ages,
)

from ..conftest import login
from .test_ticket_uebersicht import (  # noqa: F401 - Fixtures
    OTHER,
    FakeBoard,
    board,
    client,
    fetched,
    settings,
)

SETTINGS = BoardSettings(excluded_types=("User Story", "Epic"))
TODAY = date(2026, 12, 29)
STATES = {"Neu": "Proposed", "Aktiv": "InProgress", "Erledigt": "Completed", "Weg": "Removed"}


class Closing(FakeBoard):
    """Beantwortet die Abfrage der Abschlüsse aus einer Liste (Nummer, angelegt, abgeschlossen);
    ``failing``: Textstück einer Abfrage, die scheitert."""

    def __init__(self, tickets: list[tuple[int, date, date]]) -> None:
        super().__init__()
        self.tickets = tickets
        self.today = TODAY
        self.failing = ""
        self.windows: list[tuple[str, int, int | None]] = []

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]:
        if self.failing and self.failing in wiql:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 500")
        if "IN ('Erledigt')" not in wiql:
            return super().query_ids(wiql, top)
        project = re.findall(r"TeamProject\] = '([^']*)'", wiql)[0]
        since = int(re.findall(r">= @Today - (\d+)", wiql)[0])
        until = next((int(n) for n in re.findall(r"< @Today - (\d+)", wiql)), None)
        self.windows.append((project, since, until))
        return [
            number
            for number, _, closed in self.tickets
            if (self.today - closed).days <= since
            and (until is None or (self.today - closed).days > until)
        ]

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]:
        assert not {"System.AssignedTo", "System.Title", "System.CreatedBy"} & set(fields)
        return [
            {
                "id": number,
                "fields": {
                    "System.CreatedDate": f"{created}T08:00:00Z",
                    STATE_CHANGE_FIELD: f"{closed}T20:00:00Z",
                },
            }
            for number, created, closed in self.tickets
            if number in ids
        ]


def database(settings: Settings) -> Database:
    found = Database(settings.database_path)
    found.migrate()
    return found


def run(
    found: Database,
    azure: FakeBoard,
    today: date = TODAY,
    projects: tuple[str, ...] = ("Projekt A",),
    known: frozenset[str] = frozenset({STATE_CHANGE_FIELD}),
    board_settings: BoardSettings = SETTINGS,
) -> list[str]:
    notes: list[str] = []
    collect(
        azure,
        StateRepository(found),
        LeadRepository(found),
        list(projects),
        board_settings,
        set(known),
        today,
        UTC,
        notes.append,
    )
    return notes


def closed_numbers(found: Database) -> list[int]:
    with found.connect() as conn:
        return [row[0] for row in conn.execute("SELECT id FROM board_closed ORDER BY id")]


# --- Rechnen ------------------------------------------------------------------------------------


def test_median_and_the_value_most_tickets_reach() -> None:
    lead = summarize([10, 1, 2, 3, 4, 5, 6, 7, 8, 9])
    assert (lead.count, lead.median, lead.most, lead.few) == (10, 5.5, 9, False)
    assert summarize([3.0, 1.0]).few
    assert summarize([4.0]).most == 4.0
    assert (summarize([]).count, summarize([]).few) == (0, False)


@pytest.mark.parametrize(
    ("today", "first"),
    [
        (date(2026, 12, 29), date(2025, 12, 1)),
        (date(2027, 1, 1), date(2026, 1, 1)),
        (date(2028, 2, 29), date(2027, 2, 1)),
    ],
)
def test_twelve_full_months_before_the_running_one(today: date, first: date) -> None:
    assert first_month(today) == first


# --- Lesen --------------------------------------------------------------------------------------


def test_created_and_closed_make_the_lead_time(board: FakeBoard) -> None:
    board.state_counts = {"IN ('Erledigt')": 4}
    created = "System.CreatedDate"
    board.items = [
        {
            "id": 1,
            "fields": {created: "2026-12-01T06:00:00Z", STATE_CHANGE_FIELD: "2026-12-03T18:00:00Z"},
        },
        # Abgeschlossen vor der Anlage (importiert) und ohne Anlagedatum: zählt je Tag, ohne Dauer.
        {
            "id": 2,
            "fields": {created: "2026-12-05T06:00:00Z", STATE_CHANGE_FIELD: "2026-12-03T18:00:00Z"},
        },
        {"id": 3, "fields": {STATE_CHANGE_FIELD: "2026-12-03T18:00:00Z"}},
        {"id": 4, "fields": {created: "2026-12-01T06:00:00Z", STATE_CHANGE_FIELD: "kein Datum"}},
    ]
    found = closed_tickets(board, "P", STATES, SETTINGS, STATE_CHANGE_FIELD, UTC, back=40, until=10)
    day = date(2026, 12, 3)
    assert found == [
        ClosedTicket(1, day, 2.5),
        ClosedTicket(2, day, None),
        ClosedTicket(3, day, None),
    ]
    query = board.count_queries[-1]
    assert (
        f"[{STATE_CHANGE_FIELD}] >= @Today - 40 AND [{STATE_CHANGE_FIELD}] < @Today - 10" in query
    )


def test_open_tickets_are_counted_by_age(board: FakeBoard) -> None:
    board.state_counts = {">= @Today - 30": 4, "< @Today - 365": 2}
    assert open_ages(board, "P", STATES, SETTINGS) == [
        (4, False),
        (0, False),
        (0, False),
        (0, False),
        (2, False),
    ]
    assert all("[System.State] IN ('Neu', 'Aktiv')" in query for query in board.count_queries)
    second = ">= @Today - 90 AND [System.CreatedDate] < @Today - 30"
    assert second in board.count_queries[1]
    # Ohne offenen Zustand keine Abfrage.
    board.count_queries.clear()
    assert open_ages(board, "P", {"Erledigt": "Completed"}, SETTINGS) == [(0, False)] * 5
    assert board.count_queries == []


# --- Sammeln ------------------------------------------------------------------------------------


def test_older_months_follow_step_by_step(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = database(settings)
    leads = LeadRepository(found)
    azure = Closing(
        [
            (1, date(2026, 12, 20), date(2026, 12, 28)),
            (2, date(2026, 11, 1), date(2026, 11, 30)),
            (3, date(2025, 11, 1), date(2025, 12, 1)),
            (4, date(2025, 11, 1), date(2025, 11, 30)),
        ]
    )
    monkeypatch.setattr(collect_module, "BACKFILL_QUERIES", 1)
    assert run(found, azure) == []
    # Zuerst die jüngste Woche, dann ein Schritt von 31 Tagen, der den Randtag noch einmal liest.
    assert azure.windows == [("Projekt A", 7, None), ("Projekt A", 38, 6)]
    assert closed_numbers(found) == [1, 2]
    view = lead_view(leads, "", TODAY)
    assert view.loading
    assert view.covered == TODAY - timedelta(days=38)
    assert [(row.month, row.lead.count, row.partial) for row in view.months] == [
        (date(2026, 12, 1), 1, False),
        (date(2026, 11, 1), 1, True),
    ]
    assert view.months[0].running
    assert view.months[0].notes == ["läuft noch", "wenig aussagekräftig"]
    # Mit genug Abfragen bis zum ersten der zwölf Monate; was davor liegt, bleibt ungelesen.
    monkeypatch.setattr(collect_module, "BACKFILL_QUERIES", 60)
    azure.windows.clear()
    run(found, azure)
    assert closed_numbers(found) == [1, 2, 3]
    view = lead_view(leads, "", TODAY)
    assert not view.loading
    assert len(view.months) == 13
    assert view.months[-1].lead.count == 1
    # Danach nur noch die jüngste Woche.
    azure.windows.clear()
    run(found, azure)
    assert azure.windows == [("Projekt A", 7, None)]


def test_the_backfill_stops_at_the_number_of_tickets(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collect_module, "BACKFILL_TICKETS", 1)
    azure = Closing([(2, date(2026, 11, 1), date(2026, 11, 30))])
    run(database(settings), azure)
    assert len(azure.windows) == 2


def test_the_project_read_least_goes_first(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collect_module, "BACKFILL_QUERIES", 4)
    azure = Closing([])
    run(database(settings), azure, projects=("Projekt A", "Projekt B"))
    assert [(name, back) for name, back, until in azure.windows if until is not None] == [
        ("Projekt B", 38),
        ("Projekt A", 38),
        ("Projekt B", 69),
        ("Projekt A", 69),
    ]


def test_reopened_tickets_leave_and_a_pause_is_closed(settings: Settings) -> None:
    found = database(settings)
    azure = Closing(
        [
            (1, date(2026, 12, 20), date(2026, 12, 27)),
            (2, date(2026, 12, 20), date(2026, 12, 28)),
        ]
    )
    run(found, azure)
    azure.tickets = azure.tickets[1:]
    run(found, azure)
    assert closed_numbers(found) == [2]
    # Nach drei Wochen ohne Abruf reicht das Fenster bis zum letzten Stand zurück.
    azure.today = TODAY + timedelta(days=21)
    azure.windows.clear()
    run(found, azure, azure.today)
    assert azure.windows[0] == ("Projekt A", 21, None)
    # Was älter ist als zwölf volle Monate, und Projekte außerhalb der Auswahl fallen weg.
    azure.tickets = []
    run(found, azure, date(2028, 1, 1), projects=("Projekt B",))
    assert closed_numbers(found) == []
    assert set(LeadRepository(found).spans()) == {"Projekt B"}
    assert set(LeadRepository(found).ages()) == {"Projekt B"}


def test_another_way_to_count_starts_over(settings: Settings) -> None:
    found = database(settings)
    leads = LeadRepository(found)
    azure = Closing([(1, date(2026, 6, 1), date(2026, 7, 1))])
    run(found, azure)
    assert closed_numbers(found) == [1]
    azure.tickets = []
    run(found, azure, board_settings=BoardSettings(excluded_types=("Epic",)))
    assert closed_numbers(found) == []
    assert lead_view(leads, "", TODAY).exact
    # Ohne das Feld für den Zustandswechsel ist der Abschluss nur geschätzt.
    run(found, azure, known=frozenset())
    assert not lead_view(leads, "", TODAY).exact


def test_a_failing_step_keeps_what_is_there(settings: Settings) -> None:
    found = database(settings)
    azure = Closing([(1, date(2026, 12, 20), date(2026, 12, 28))])
    azure.failing = "< @Today - 6"
    assert run(found, azure) == [
        "Ältere Abschlüsse von Projekt A nicht lesbar (Azure DevOps antwortete mit HTTP 500)"
    ]
    assert closed_numbers(found) == [1]
    azure.failing = "[System.CreatedDate] <"
    assert run(found, azure) == [
        "Alter der offenen Tickets von Projekt A nicht lesbar"
        " (Azure DevOps antwortete mit HTTP 500)"
    ]
    assert not lead_view(LeadRepository(found), "", TODAY).loading


def test_only_months_with_enough_tickets_reach_the_line(settings: Settings) -> None:
    found = database(settings)
    tickets = [
        (number, date(2026, month, 1), date(2026, month, 1 + number % 7))
        for month, first, count in ((9, 100, 5), (10, 200, 4), (11, 300, 6))
        for number in range(first, first + count)
    ]
    run(found, Closing(tickets))
    leads = LeadRepository(found)
    view = lead_view(leads, "Projekt A", TODAY)
    assert [point.day.month for point in view.chart.points] == [9, 11]
    assert view.projects == []
    rows = {row.month.month: row for row in export_rows(leads, "", TODAY) if row.month.year == 2026}
    assert rows[10].notes == ["wenig aussagekräftig"]
    assert (rows[11].lead.count, rows[11].project) == (6, "Projekt A")
    assert export_rows(leads, "Fremd", TODAY) == []


# --- Seite --------------------------------------------------------------------------------------


def test_page_and_export_show_numbers_without_people(
    client: TestClient, board: FakeBoard, settings: Settings
) -> None:
    login(client)
    empty = client.get("/ticketboard/?tab=durchlaufzeit").text
    assert "Noch keine Durchlaufzeit." in empty
    client.cookies.clear()
    now = utc_now().astimezone(UTC)
    board.fields.add(STATE_CHANGE_FIELD)
    board.state_counts = {"IN ('Erledigt')": 1, "[System.CreatedDate] < @Today - 365": 3}
    created = (now - timedelta(days=2, hours=12)).isoformat()
    fields = {"System.CreatedDate": created, STATE_CHANGE_FIELD: now.isoformat()}
    board.items = [{"id": 1, "fields": fields}, *board.items]
    fetched(client)
    page = client.get("/ticketboard/?tab=durchlaufzeit").text
    assert "<h2>Durchlaufzeit</h2>" in page
    assert "<strong>2,5</strong>" in page
    assert "wenig aussagekräftig" in page
    assert "Alter der offenen Tickets" in page
    assert '<td data-label="über 365 Tage">3</td>' in page
    assert "Erika" not in page
    one = client.get("/ticketboard/?tab=durchlaufzeit&project=Projekt+A").text
    assert "<h2>Durchlaufzeit in Projekt A</h2>" in one
    assert "<h2>Je Projekt</h2>" not in one
    assert "Für Fremd gibt es keine Durchlaufzeit." in client.get(
        "/ticketboard/?tab=durchlaufzeit&project=Fremd"
    ).text  # fmt: skip
    export = client.get("/ticketboard/durchlaufzeit.csv?project=Projekt+B")
    lines = export.text.splitlines()
    assert lines[0].endswith("Projekt;Monat;Abgeschlossen;Median (Tage);85-%-Wert (Tage);Hinweis")
    assert all(line.startswith("Projekt B;") for line in lines[1:])
    with Database(settings.database_path).connect() as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(board_closed)")]
    assert columns == ["id", "project", "closed_on", "lead_days"]


def test_reading_is_enough_and_access_is_needed(client: TestClient, settings: Settings) -> None:
    users = Repository(Database(settings.database_path))
    users.create_user("liest", OTHER, ROLE_VIEWER, apps=["ticketboard"])
    users.create_user("fremd", OTHER, ROLE_VIEWER, apps=["tickets"])
    for name, status in (("liest", 200), ("fremd", 403)):
        client.cookies.clear()
        assert login(client, name, OTHER).status_code == 303
        for path in ("?tab=durchlaufzeit", "durchlaufzeit.csv"):
            assert client.get("/ticketboard/" + path).status_code == status

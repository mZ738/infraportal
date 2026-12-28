"""Seit 3.23.0: Anwendung „Ticket-Übersicht“.

Übersicht über liegengebliebene Tickets, ohne Erinnerungen zu versenden. Klickbare Nummern,
Filter je Projekt und je Person. Zahlen und Tickets kommen aus einem Abruf im Hintergrund und werden
ohne Personen gespeichert; Name, Konto und Mailadresse liest nur die Rolle „Benutzer“ auf
Knopfdruck, ungespeichert und mit Eintrag im Änderungsprotokoll.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.integrations.azuredevops.client import AzureDevOpsClient, AzureDevOpsError
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.ticketboard.config import BoardSettings, load_board_settings
from infraportal.ticketboard.people import Person, lookup
from infraportal.ticketboard.repository import BoardRepository, DayCount
from infraportal.ticketboard.sync import BoardSync
from infraportal.ticketboard.tickets import build_wiql, parse_ticket, rate, wiql_string
from infraportal.ticketboard.view import Filter, history
from infraportal.web import create_app

from ..conftest import FakeDevops, background_done, base_env, csrf_from, login

OTHER = "Ein-anderes-Passwort-2026!"
DASH = chr(0x2013)
"""Halbgeviertstrich, wie ihn die Seitenangabe schreibt (1 bis 100 von 230)."""
BASE = "https://devops.example.test/Sammlung"
DUE = "Custom.Faellig"
PRIO = "Custom.Prioritaet"


def ago(days: int) -> str:
    return (utc_now() - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def calendar_days(days: int) -> int:
    """Tage ohne Änderung, wie das Portal sie zählt: Kalendertage in Ortszeit (Europe/Berlin).

    Liegt zwischen damals und heute ein Wechsel der Sommerzeit, ergibt ``ago(60)`` zwischen 23 und
    24 Uhr Ortszeit 59 statt 60 Tage; der Test rechnet deshalb genauso wie das Portal.
    """
    zone = ZoneInfo("Europe/Berlin")
    now = utc_now()
    return (now.astimezone(zone).date() - (now - timedelta(days=days)).astimezone(zone).date()).days


def item(
    number: int,
    title: str,
    *,
    project: str = "Projekt A",
    changed: int = 40,
    priority: str = "Normal",
    due: int | None = None,
    person: str | None = "erika",
    tags: str = "",
) -> dict:
    """Ein Eintrag, wie „Get Work Items Batch“ ihn liefert. ``due``: Tage bis zum Termin."""
    fields: dict[str, object] = {
        "System.Id": number,
        "System.Title": title,
        "System.TeamProject": project,
        "System.WorkItemType": "Aufgabe",
        "System.State": "Aktiv",
        "System.CreatedDate": ago(100),
        "System.ChangedDate": ago(changed),
        "System.Tags": tags,
        PRIO: priority,
    }
    if due is not None:
        fields[DUE] = ago(-due)
    if person:
        fields["System.AssignedTo"] = {
            "displayName": {"erika": "Beispiel, Erika", "max": "Muster, Max"}[person],
            "uniqueName": f"FIRMA\\{person}1",
            "id": {"erika": "AAAA-1", "max": "BBBB-2"}[person],
        }
    return {"id": number, "fields": fields}


ITEMS = [
    item(101, "Transport klemmt", changed=40, due=-5),
    item(102, "Kernel-Patch einspielen", changed=20, priority="Hoch", person="max", due=30),
    item(103, "Niemand zuständig", changed=60, person=None),
    item(104, "Frist noch nicht erreicht", changed=5, priority="Niedrig"),
    item(105, "Neu, aber Termin vorbei", changed=1, priority="Niedrig", due=-2, person="max"),
    item(201, "Anderes Projekt <b>fett</b>", project="Projekt B", changed=15, due=10),
    item(301, "Gehört zu einem Vorhaben", changed=90, tags="Vorhaben 2027; Rest"),
]


@dataclass
class FakeBoard:
    items: list[dict] = field(default_factory=lambda: list(ITEMS))
    queries: list[str] = field(default_factory=list)
    batches: list[tuple[list[int], list[str]]] = field(default_factory=list)
    asked_identities: list[list[str]] = field(default_factory=list)
    fail: str = ""
    no_identity_scope: bool = False
    count_queries: list[str] = field(default_factory=list)
    state_counts: dict[str, int] = field(default_factory=dict)
    """Antwort einer Zählabfrage: Textstück der Abfrage → Zahl der Treffer."""
    broken_projects: set[str] = field(default_factory=set)
    fields: set[str] = field(
        default_factory=lambda: {"System.Id", "System.Title", DUE, PRIO, "System.Tags"}
    )

    def project_names(self) -> list[str]:
        return ["Projekt A", "Projekt B", "Einkauf"]

    def field_names(self) -> set[str]:
        return set(self.fields)

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]:
        if self.fail:
            raise AzureDevOpsError(self.fail)
        if top is not None:
            # Zählabfragen je Status (seit 3.28.0): eigene Aufzeichnung, eigene Antworten.
            self.count_queries.append(wiql)
            for marker, count in self.state_counts.items():
                if marker in wiql:
                    return list(range(1, min(count, top) + 1))
            return []
        self.queries.append(wiql)
        return [entry["id"] for entry in self.items]

    def work_item_types(self, project: str) -> list[str]:
        if project in self.broken_projects:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 404")
        return ["Aufgabe", "Fehler", "User Story", "Epic"]

    def type_states(self, project: str, work_item_type: str) -> list[tuple[str, str]]:
        states = [("Neu", "Proposed"), ("Aktiv", "InProgress"), ("Erledigt", "Completed")]
        if work_item_type == "Fehler":
            states.insert(2, ("Gelöst", "Resolved"))
        if project == "Projekt B":
            states.append(("Entfernt", "Removed"))
        return states

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]:
        self.batches.append((list(ids), list(fields)))
        return [
            {"id": e["id"], "fields": {k: v for k, v in e["fields"].items() if k in fields}}
            for e in self.items
            if e["id"] in ids
        ]

    def identities(self, identity_ids: list[str]) -> dict[str, dict[str, object]]:
        self.asked_identities.append(list(identity_ids))
        if self.no_identity_scope:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 401")
        mails = {"aaaa-1": "erika.beispiel@example.test", "bbbb-2": ""}
        return {
            key: {"id": key, "properties": {"Mail": {"$type": "System.String", "$value": mail}}}
            for key, mail in mails.items()
            if key in identity_ids
        }


@pytest.fixture
def board() -> FakeBoard:
    return FakeBoard()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            **base_env(tmp_path),
            "AZDO_URL": BASE,
            "AZDO_PAT": "p" * 52,
            "AZDO_FIELD_DUE_DATE": DUE,
            "TICKETBOARD_PROJECTS": "Projekt",
            "TICKETBOARD_EXCLUDED_TAG": "Vorhaben",
            "TICKETBOARD_FIELD_PRIORITY": PRIO,
            "TICKETBOARD_DAYS_BY_PRIORITY": "Kritisch=3\nHoch=7\nNormal=14\nNiedrig=30",
        }
    )


@pytest.fixture
def client(settings: Settings, board: FakeBoard):
    app = create_app(settings, start_scheduler=False, work_items=board)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def as_admin(client: TestClient) -> str:
    assert login(client).status_code == 303
    return csrf_from(client.get("/account").text)


def as_user(client: TestClient, settings: Settings, name: str, role: str) -> str:
    Repository(Database(settings.database_path)).create_user(
        name, OTHER, role, apps=["ticketboard"]
    )
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def fetched(client: TestClient) -> str:
    token = as_admin(client)
    answer = client.post("/ticketboard/abrufen", data={"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/ticketboard/?msg=started"
    background_done(client, "ticketboard")
    return token


# --- Einstellungen und Abfrage -----------------------------------------------------------------


def test_settings_defaults_and_own_values() -> None:
    plain = load_board_settings({})
    assert plain.projects == ()
    assert plain.threshold("1") == 3
    assert plain.threshold("") == plain.threshold("unbekannt") == 30
    assert plain.min_days == 3
    assert plain.interval_minutes == 360
    own = load_board_settings(
        {
            "TICKETBOARD_PROJECTS": "Projekt, projekt ,Einkauf",
            "TICKETBOARD_DAYS_BY_PRIORITY": "Kritisch=3\nSehr hoch = 5",
            "TICKETBOARD_DAYS_DEFAULT": "21",
            "TICKETBOARD_EXCLUDED_TYPES": "Epic\nFunktion",
        }
    )
    assert own.projects == ("Projekt", "Einkauf")
    assert own.threshold("KRITISCH") == 3
    assert own.threshold("sehr hoch") == 5
    assert own.threshold("Normal") == 21
    assert own.excluded_types == ("Epic", "Funktion")
    assert own.wants_project("Team projekt A")
    assert not own.wants_project("Finanzen")
    assert plain.wants_project("Finanzen")


@pytest.mark.parametrize(
    "env",
    [
        {"TICKETBOARD_DAYS_BY_PRIORITY": "Hoch"},
        {"TICKETBOARD_DAYS_BY_PRIORITY": "Hoch=viele"},
        {"TICKETBOARD_DAYS_BY_PRIORITY": "Hoch=7\nhoch=8"},
        {"TICKETBOARD_DAYS_BY_PRIORITY": "Hoch=99999"},
        {"TICKETBOARD_DAYS_DEFAULT": "-1"},
        {"TICKETBOARD_FIELD_PRIORITY": "kein feld"},
        {"TICKETBOARD_EXCLUDED_TAG": "x" * 101},
        {"TICKETBOARD_PROJECTS": "a/b"},
    ],
)
def test_settings_refuse_nonsense(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        load_board_settings(env)


def test_the_query_follows_the_settings() -> None:
    settings = load_board_settings(
        {"TICKETBOARD_DAYS_BY_PRIORITY": "Hoch=7", "TICKETBOARD_EXCLUDED_STATES": "Erledigt"}
    )
    wiql = build_wiql(["Projekt A", "O'Neil"], settings, DUE)
    assert "([System.ChangedDate] <= @Today - 7 OR [Custom.Faellig] < @Today)" in wiql
    assert "([System.TeamProject] = 'Projekt A' OR [System.TeamProject] = 'O''Neil')" in wiql
    assert "[System.State] NOT IN ('Erledigt')" in wiql
    assert "[System.WorkItemType] NOT IN ('User Story', 'Epic', 'Feature')" in wiql
    # Ohne Projekte und ohne Terminfeld: alle Projekte, nur das Alter.
    plain = build_wiql([], settings, "")
    assert "TeamProject" not in plain
    assert "WHERE [System.ChangedDate] <= @Today - 7\n" in plain
    assert wiql_string("a'b") == "'a''b'"
    with pytest.raises(ValueError, match="eckiger Klammer"):
        build_wiql([], settings, "Feld] OR 1=1 OR [x")


def test_a_ticket_is_read_without_its_person() -> None:
    settings = BoardSettings(priority_field=PRIO, excluded_tag="vorhaben")
    ticket = parse_ticket(item(7, "  Ein   Titel ", due=-3, priority="Hoch"), settings, DUE, UTC)
    assert ticket is not None
    assert (ticket.id, ticket.title, ticket.priority, ticket.assigned) == (
        7,
        "Ein Titel",
        "Hoch",
        True,
    )
    assert not hasattr(ticket, "person")
    assert ticket.due == (utc_now() - timedelta(days=3)).date()
    # Das mitgelieferte Feld „Priority“ ist eine Zahl.
    number = item(8, "x")
    number["fields"][PRIO] = 2
    assert parse_ticket(number, settings, DUE, UTC).priority == "2"  # type: ignore[union-attr]
    assert parse_ticket(ITEMS[-1], settings, DUE, UTC) is None
    assert parse_ticket({"id": 9, "fields": {}}, settings, DUE, UTC) is None
    assert parse_ticket({"id": True, "fields": {}}, settings, DUE, UTC) is None


def test_rating_uses_the_deadline_of_the_priority() -> None:
    settings = BoardSettings(priority_field=PRIO, days_by_priority=(("Hoch", 7), ("Niedrig", 30)))
    today = utc_now().date()

    def rated(**kwargs: object):
        ticket = parse_ticket(item(1, "x", **kwargs), settings, DUE, UTC)  # type: ignore[arg-type]
        assert ticket is not None
        return rate(ticket, settings, True, today, UTC)

    high = rated(changed=8, priority="Hoch", due=5)
    assert (high.days_inactive, high.threshold, high.stale, high.due_passed) == (8, 7, True, False)
    low = rated(changed=8, priority="Niedrig")
    assert (low.stale, low.due_missing, low.relevant) == (False, True, False)
    late = rated(changed=1, priority="Niedrig", due=-2)
    assert (late.stale, late.due_passed, late.days_overdue, late.relevant) == (False, True, 2, True)


# --- Abruf --------------------------------------------------------------------------------------


def test_the_fetch_stores_tickets_and_counts_but_no_people(
    settings: Settings, board: FakeBoard
) -> None:
    database = Database(settings.database_path)
    database.migrate()
    repository = BoardRepository(database)
    sync = BoardSync(
        board,
        repository,
        settings.ticketboard,
        database,
        due_field=DUE,
        zone=settings.display_timezone,
    )
    assert sync.due()
    ok, text = sync.run()
    assert (ok, text) == (True, "5 Tickets in 2 Projekten")
    assert not sync.due()
    # Nur Projekte, deren Name passt; das Tag „Vorhaben“ fällt weg.
    (wiql,) = board.queries
    assert "'Projekt A'" in wiql
    assert "'Projekt B'" in wiql
    assert "Einkauf" not in wiql
    assert [t.id for t in repository.tickets()] == [103, 101, 102, 201, 104, 105]
    (batch,) = board.batches
    assert DUE in batch[1]
    assert PRIO in batch[1]
    with database.connect() as conn:
        stored = [tuple(row) for row in conn.execute("SELECT * FROM board_tickets")]
        counts = [tuple(row) for row in conn.execute("SELECT * FROM board_counts ORDER BY project")]
    text = repr(stored) + repr(counts)
    for word in ("Beispiel", "Erika", "erika", "Muster", "FIRMA", "@"):
        assert word not in text
    today = utc_now().astimezone(settings.display_timezone).date().isoformat()
    assert counts == [(today, "Projekt A", 3, 2, 1), (today, "Projekt B", 1, 0, 0)]
    # Ein zweiter Lauf am selben Tag überschreibt den Zählerstand.
    board.items = [ITEMS[0]]
    assert sync.run() == (True, "1 Tickets in 1 Projekten")
    assert len(repository.counts(date(2020, 1, 1))) == 1
    assert [t.id for t in repository.tickets()] == [101]


def test_a_failed_fetch_keeps_the_old_state_and_says_why(
    settings: Settings, board: FakeBoard
) -> None:
    database = Database(settings.database_path)
    database.migrate()
    repository = BoardRepository(database)
    sync = BoardSync(board, repository, settings.ticketboard, database, due_field=DUE, zone=UTC)
    assert sync.run()[0]
    board.fail = "Azure DevOps antwortete mit HTTP 401"
    assert sync.run() == (False, "Azure DevOps antwortete mit HTTP 401")
    assert len(repository.tickets()) == 6


def test_missing_fields_are_left_out_and_named(settings: Settings, board: FakeBoard) -> None:
    database = Database(settings.database_path)
    database.migrate()
    board.fields = {"System.Id"}
    sync = BoardSync(
        board,
        BoardRepository(database),
        settings.ticketboard,
        database,
        due_field=DUE,
        zone=UTC,
    )
    ok, text = sync.run()
    assert ok
    assert "Terminfeld Custom.Faellig gibt es in der Sammlung nicht" in text
    assert "Prioritätsfeld Custom.Prioritaet gibt es in der Sammlung nicht" in text
    assert "Custom.Faellig" not in board.queries[0]
    assert DUE not in board.batches[0][1]
    assert not sync.due_known


def test_no_project_matches(settings: Settings, board: FakeBoard, tmp_path: Path) -> None:
    database = Database(settings.database_path)
    database.migrate()
    wanted = load_board_settings({"TICKETBOARD_PROJECTS": "Gibt es nicht"})
    sync = BoardSync(board, BoardRepository(database), wanted, database, due_field="", zone=UTC)
    ok, text = sync.run()
    assert not ok
    assert "Kein Projekt passt" in text
    assert board.queries == []


def test_the_interval_decides_when_the_next_fetch_is_due(
    settings: Settings, board: FakeBoard
) -> None:
    database = Database(settings.database_path)
    database.migrate()
    clock = [datetime(2026, 11, 28, 8, 0, tzinfo=UTC)]
    sync = BoardSync(
        board,
        BoardRepository(database),
        settings.ticketboard,
        database,
        due_field=DUE,
        zone=UTC,
        now=lambda: clock[0],
    )
    assert sync.due()
    sync.run()
    clock[0] = utc_now() + timedelta(minutes=359)
    assert not sync.due()
    clock[0] = utc_now() + timedelta(minutes=361)
    assert sync.due()
    off = BoardSync(
        board,
        BoardRepository(database),
        load_board_settings({"TICKETBOARD_INTERVAL_MINUTES": "0"}),
        database,
        due_field=DUE,
        zone=UTC,
    )
    assert not off.due()


def test_two_objects_for_one_database_share_the_lock(
    settings: Settings, board: FakeBoard, tmp_path: Path
) -> None:
    """Der neu gebaute Abruf startet keinen zweiten Lauf neben dem des alten."""

    def make(path: Path) -> BoardSync:
        database = Database(path)
        database.migrate()
        return BoardSync(
            board,
            BoardRepository(database),
            settings.ticketboard,
            database,
            due_field=DUE,
            zone=UTC,
        )

    old = make(settings.database_path)
    new = make(settings.database_path)
    assert old._lock is new._lock
    with old._lock:
        assert new.run() == (False, "Ein Abruf läuft bereits.")
    assert board.queries == []
    assert new.run()[0]

    (tmp_path / "anders").mkdir()
    assert make(tmp_path / "anders" / "portal.sqlite3")._lock is not old._lock


# --- Personen -----------------------------------------------------------------------------------


def test_people_are_read_live_with_their_mail(board: FakeBoard) -> None:
    people, note = lookup(board, [101, 102, 103])
    assert note == ""
    assert people[101] == Person("Beispiel, Erika", "erika1", "erika.beispiel@example.test")
    assert people[102] == Person("Muster, Max", "max1", "")
    assert 103 not in people
    assert board.batches == [([101, 102, 103], ["System.Id", "System.AssignedTo"])]
    assert board.asked_identities == [["aaaa-1", "bbbb-2"]]
    assert people[101].matches("EXAMPLE.test")
    assert people[101].matches("erika1")
    assert not people[102].matches("erika")


def test_without_the_identity_scope_names_still_come(board: FakeBoard) -> None:
    board.no_identity_scope = True
    people, note = lookup(board, [101])
    assert people[101] == Person("Beispiel, Erika", "erika1", "")
    assert "Identity (Read)" in note
    assert "HTTP 401" in note


def test_cloud_accounts_carry_the_mail_in_the_unique_name(board: FakeBoard) -> None:
    cloud = item(1, "x")
    cloud["fields"]["System.AssignedTo"] = {
        "displayName": "Erika Beispiel",
        "uniqueName": "erika@example.test",
        "id": "CCCC-3",
    }
    old = item(2, "y")
    old["fields"]["System.AssignedTo"] = "Muster, Max <FIRMA\\max1>"
    board.items = [cloud, old]
    people, _ = lookup(board, [1, 2])
    assert people[1] == Person("Erika Beispiel", "", "erika@example.test")
    assert people[2].name == "Muster, Max <FIRMA\\max1>"


# --- Seiten -------------------------------------------------------------------------------------


def test_the_page_shows_the_fetched_state(client: TestClient) -> None:
    fetched(client)
    page = client.get("/ticketboard/").text
    assert "Liegengebliebene Tickets" in page
    assert "5 Tickets in 2 Projekten" in page
    # Klickbare Nummer, die das Ticket in einem neuen Tab öffnet.
    assert (
        f'<a class="mono" href="{BASE}/Projekt%20A/_workitems/edit/101/" target="_blank"'
        ' rel="noopener noreferrer"'
    ) in page
    assert f'href="{BASE}/Projekt%20B/_workitems/edit/201/"' in page
    # Was seine Frist nicht erreicht hat und keinen überschrittenen Termin hat, fehlt.
    assert "Frist noch nicht erreicht" not in page
    assert "Neu, aber Termin vorbei" in page
    assert "Gehört zu einem Vorhaben" not in page
    # Titel aus Azure DevOps sind Text.
    assert "<b>fett</b>" not in page
    assert "&lt;b&gt;fett&lt;/b&gt;" in page
    for value, label in ((5, "Tickets"), (4, "liegengeblieben"), (2, "Termin überschritten")):
        assert (
            f'<span class="tb-stat-value">{value}</span><span class="tb-stat-label">{label}' in page
        )
    assert f'<span class="tb-stat-value">{calendar_days(60)}</span>' in page
    # Die längsten zuerst.
    order = [page.index(f"edit/{number}/") for number in (103, 101, 102, 201, 105)]
    assert order == sorted(order)
    # Ohne Abruf der Personen steht keine da.
    for word in ("Beispiel, Erika", "Muster, Max", "erika1", "erika.beispiel@"):
        assert word not in page


def test_filters_by_project_view_priority_and_text(client: TestClient) -> None:
    fetched(client)

    def numbers(**params: str) -> list[int]:
        page = client.get("/ticketboard/", params=params).text
        return sorted(n for n in (101, 102, 103, 105, 201) if f"edit/{n}/" in page)

    assert numbers(project="Projekt B") == [201]
    assert numbers(show="termin") == [101, 105]
    assert numbers(show="liegengeblieben") == [101, 102, 103, 201]
    assert numbers(show="nicht-zugewiesen") == [103]
    assert numbers(show="ohne-termin") == [103]
    assert numbers(priority="hoch") == [102]
    assert numbers(q="kernel") == [102]
    assert numbers(q="#105") == [105]
    assert numbers(project="Projekt A", show="termin", q="transport") == [101]
    assert numbers(show="unsinn") == [101, 102, 103, 105, 201]
    page = client.get("/ticketboard/", params={"project": "Projekt B"}).text
    assert '<option value="Projekt B" selected>Projekt B</option>' in page
    assert 'href="/ticketboard/export.csv?project=Projekt+B"' in page
    # Die Tabelle der Projekte steht auf ihrem Reiter, zeigt weiter beide und markiert das
    # gewählte; ein Klick führt zu den Tickets des Projekts.
    assert "<h2>Je Projekt</h2>" not in page
    projects = client.get("/ticketboard/", params={"project": "Projekt B", "tab": "projekte"}).text
    assert "<h2>Je Projekt</h2>" in projects
    assert '<tr class="tb-current">' in projects
    assert 'href="/ticketboard/?project=Projekt+A"' in projects
    assert "/_workitems/edit/" not in projects
    empty = client.get("/ticketboard/", params={"q": "gibt es nicht"}).text
    assert "Kein Ticket passt auf den Filter." in empty


def test_people_only_on_request_for_the_higher_role(
    client: TestClient, settings: Settings, board: FakeBoard
) -> None:
    fetched(client)
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})
    token = as_user(client, settings, "leitung", ROLE_USER)
    page = client.get("/ticketboard/").text
    assert "Personen anzeigen" not in page
    assert '<a href="/ticketboard/?tab=personen">Personen</a>' in page
    tab = client.get("/ticketboard/", params={"tab": "personen"}).text
    assert "Personen anzeigen" in tab
    # Ohne Abruf zeigt der Reiter keine Tickets.
    assert "/_workitems/edit/" not in tab
    board.batches.clear()
    answer = client.post(
        "/ticketboard/personen", data={"csrf_token": token, "project": "Projekt A"}
    )
    assert answer.status_code == 200
    shown = answer.text
    assert "Beispiel, Erika" in shown
    assert '<a class="small" href="mailto:erika.beispiel@example.test">' in shown
    assert '<span class="muted mono small">max1</span>' in shown
    assert "Personen neu abrufen" in shown
    assert 'href="/ticketboard/?project=Projekt+A&amp;tab=personen" aria-current="page">' in shown
    assert "<h2>Tickets mit Personen</h2>" in shown
    assert "CSV mit Personen exportieren" in shown
    # Gelesen wurden nur die Tickets des Filters, und nur Nummer und Person.
    assert board.batches == [([103, 101, 102, 105], ["System.Id", "System.AssignedTo"])]
    # Je Person eine Zeile mit Kennzahlen.
    assert '<th scope="row">Muster, Max</th>' in shown
    assert '<th scope="row">(nicht zugewiesen)</th>' in shown
    # Filter nach Mailadresse, Konto oder Name.
    only = client.post(
        "/ticketboard/personen", data={"csrf_token": token, "person": "EXAMPLE.test"}
    ).text
    assert "edit/101/" in only
    assert "edit/102/" not in only
    assert "edit/103/" not in only
    # Nichts davon steht danach in der Datenbank oder auf der Seite ohne Abruf.
    with Database(settings.database_path).connect() as conn:
        stored = repr([tuple(row) for row in conn.execute("SELECT * FROM board_tickets")])
    assert "Erika" not in stored
    assert "Beispiel, Erika" not in client.get("/ticketboard/").text
    # Der Abruf steht im Änderungsprotokoll, mit Filter, ohne Namen.
    client.post("/logout", data={"csrf_token": token})
    as_admin_token = csrf_from(client.get("/login").text)
    assert as_admin_token
    assert login(client).status_code == 303
    log = client.get("/admin/audit").text
    assert "Personen zu Tickets abrufen" in log
    assert "4 Tickets (Projekt Projekt A)" in log
    assert "Beispiel, Erika" not in log


def test_read_only_users_see_numbers_but_never_people(
    client: TestClient, settings: Settings, board: FakeBoard
) -> None:
    fetched(client)
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})
    token = as_user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/ticketboard/").text
    assert "edit/101/" in page
    assert "Personen anzeigen" not in page
    assert "Jetzt abrufen" not in page
    # Der Reiter Personen fehlt; seine Adresse zeigt die Tickets.
    assert "tab=personen" not in page
    forced = client.get("/ticketboard/", params={"tab": "personen"}).text
    assert "Personen anzeigen" not in forced
    assert "edit/101/" in forced
    board.batches.clear()
    for path in ("personen", "export.csv", "abrufen"):
        answer = client.post(f"/ticketboard/{path}", data={"csrf_token": token})
        assert answer.status_code == 403
    assert board.batches == []
    assert client.get("/ticketboard/export.csv").status_code == 200


def test_people_need_a_valid_token_and_the_app_right(
    client: TestClient, settings: Settings
) -> None:
    fetched(client)
    assert client.post("/ticketboard/personen", data={"csrf_token": "falsch"}).status_code == 403
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})
    Repository(Database(settings.database_path)).create_user(
        "fremd", OTHER, ROLE_USER, apps=["tickets"]
    )
    assert login(client, "fremd", OTHER).status_code == 303
    assert client.get("/ticketboard/").status_code == 403


def test_a_missing_identity_scope_is_said_on_the_page(client: TestClient, board: FakeBoard) -> None:
    token = fetched(client)
    board.no_identity_scope = True
    page = client.post("/ticketboard/personen", data={"csrf_token": token}).text
    assert "Mailadressen nicht lesbar" in page
    assert "Identity (Read)" in page
    assert "Beispiel, Erika" in page


def _csv(response) -> list[list[str]]:
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8")
    assert text.startswith(chr(0xFEFF))
    return [line.split(";") for line in text[1:].strip().split("\r\n")]


def test_export_without_and_with_people(client: TestClient) -> None:
    token = fetched(client)
    rows = _csv(client.get("/ticketboard/export.csv", params={"project": "Projekt A"}))
    assert rows[0][:3] == ["Nummer", "Titel", "Projekt"]
    assert rows[0][-1] == "Adresse"
    assert "Person" not in rows[0]
    assert [row[0] for row in rows[1:]] == ["103", "101", "102", "105"]
    first = dict(zip(rows[0], rows[1], strict=True))
    assert first["Tage ohne Änderung"] == str(calendar_days(60))
    assert first["Frist (Tage)"] == "14"
    assert first["Zugewiesen"] == "nein"
    assert first["Adresse"] == f"{BASE}/Projekt%20A/_workitems/edit/103/"
    assert "Erika" not in repr(rows)
    people = _csv(client.post("/ticketboard/export.csv", data={"csrf_token": token}))
    assert people[0][-3:] == ["Person", "Konto", "Mailadresse"]
    by_number = {row[0]: row for row in people[1:]}
    assert by_number["101"][-3:] == ["Beispiel, Erika", "erika1", "erika.beispiel@example.test"]
    assert by_number["103"][-3:] == ["", "", ""]
    assert "Personen zu Tickets exportieren" in client.get("/admin/audit").text


def test_history_as_line_and_table(client: TestClient, settings: Settings) -> None:
    fetched(client)
    repository = BoardRepository(Database(settings.database_path))
    today = utc_now().astimezone(settings.display_timezone).date()
    for back, stale in ((3, 9), (2, 6), (1, 7)):
        day = today - timedelta(days=back)
        repository.record_counts(day, [DayCount(day, "Projekt A", stale, 1, 0)])
    assert "Verlauf: liegengebliebene Tickets" not in client.get("/ticketboard/").text
    page = client.get("/ticketboard/", params={"tab": "verlauf"}).text
    assert "Verlauf: liegengebliebene Tickets" in page
    # Der Verlauf kennt nur das Projekt als Filter.
    assert 'id="f-project"' in page
    assert 'id="f-priority"' not in page
    assert "CSV exportieren" not in page
    assert '<polyline class="tb-line" points="' in page
    assert page.count('<g class="tb-point">') == 4
    assert f"<title>{(today - timedelta(days=3)).strftime('%d.%m.%Y')}: 9</title>" in page
    assert "Werte als Tabelle" in page
    one = client.get("/ticketboard/", params={"project": "Projekt B", "tab": "verlauf"}).text
    assert "Verlauf: liegengebliebene Tickets in Projekt B" in one
    assert "Für eine Linie braucht es Werte von mindestens zwei Tagen." in one
    found = history(repository.counts(today - timedelta(days=90)), "")
    assert [point.value for point in found.points] == [9, 6, 7, 4]
    assert found.top == 9
    assert found.points[0].x < found.points[-1].x
    assert min(point.y for point in found.points) == pytest.approx(found.TOP)
    assert history([], "").rows == ()


def test_before_the_first_fetch_and_without_azure_devops(
    client: TestClient, tmp_path: Path
) -> None:
    as_admin(client)
    page = client.get("/ticketboard/").text
    assert "Noch kein Abruf." in page
    assert "Noch kein Stand." in page
    home = client.get("/").text
    assert '<a class="tile" href="/ticketboard/">' in home
    (tmp_path / "x").mkdir()
    plain = create_app(load_settings(base_env(tmp_path / "x")), start_scheduler=False)
    with TestClient(plain, base_url="https://portal.example.test") as other:
        login(other)
        text = other.get("/ticketboard/").text
        assert "Azure DevOps ist nicht eingerichtet." in text
        assert "Jetzt abrufen" not in text
        token = csrf_from(other.get("/account").text)
        assert other.post("/ticketboard/abrufen", data={"csrf_token": token}).status_code == 409


def test_a_failed_fetch_is_shown(client: TestClient, board: FakeBoard) -> None:
    token = as_admin(client)
    board.fail = "Azure DevOps nicht erreichbar (ConnectionResetError)"
    answer = client.post(
        "/ticketboard/abrufen",
        data={"csrf_token": token, "project": "Projekt B"},
        follow_redirects=False,
    )
    assert answer.headers["location"] == "/ticketboard/?project=Projekt+B&msg=started"
    background_done(client, "ticketboard")
    page = client.get(answer.headers["location"]).text
    assert "Letzter Abruf gescheitert: Azure DevOps nicht erreichbar (ConnectionResetError)" in page
    # Der Abruf führt auf den Reiter zurück, von dem er kam.
    answer = client.post(
        "/ticketboard/abrufen",
        data={"csrf_token": token, "tab": "status"},
        follow_redirects=False,
    )
    assert answer.headers["location"] == "/ticketboard/?msg=started&tab=status"
    background_done(client, "ticketboard")


def test_filter_describes_itself_for_the_log() -> None:
    assert Filter.read({}).describe() == "alle Projekte"
    chosen = Filter.read(
        {"project": " Projekt  B ", "show": "termin", "q": "x" * 300, "priority": "Hoch"}
    )
    assert chosen.project == "Projekt B"
    assert len(chosen.term) == 100
    assert chosen.describe().startswith(
        "Projekt Projekt B, Termin überschritten, Priorität Hoch, Suche"
    )
    assert chosen.query() == {
        "project": "Projekt B",
        "show": "termin",
        "priority": "Hoch",
        "q": "x" * 100,
    }


# --- Client gegen eine gefälschte REST-API ------------------------------------------------------


def test_the_client_posts_queries_and_reads_lists(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    client = AzureDevOpsClient(AzureDevOpsConfig(url=url, pat="p" * 52))
    handler.body = json.dumps(
        {"workItems": [{"id": 5}, {"id": 6}, {"url": "ohne Nummer"}]}
    ).encode()
    assert client.query_ids("SELECT [System.Id] FROM WorkItems") == [5, 6]
    path, headers, body = handler.received[-1]
    assert path == "/Sammlung/_apis/wit/wiql?api-version=7.0"
    assert headers["Content-Type"].startswith("application/json")
    assert json.loads(body) == {"query": "SELECT [System.Id] FROM WorkItems"}
    handler.body = json.dumps({"value": [{"id": 5, "fields": {}}, None]}).encode()
    assert client.work_item_fields([5, 6], ["System.Id"]) == [{"id": 5, "fields": {}}]
    path, _, body = handler.received[-1]
    assert path == "/Sammlung/_apis/wit/workitemsbatch?api-version=7.0"
    assert json.loads(body) == {"ids": [5, 6], "fields": ["System.Id"], "errorPolicy": "Omit"}
    handler.body = json.dumps({"value": [{"id": "AB-1", "properties": {}}]}).encode()
    assert list(client.identities(["ab-1"])) == ["ab-1"]
    assert handler.received[-1][0].startswith("/Sammlung/_apis/identities?identityIds=ab-1&")
    handler.body = json.dumps(
        {"count": 2, "value": [{"id": "1", "name": "Alpha"}, {"id": "2", "name": "Beta"}]}
    ).encode()
    assert client.project_names() == ["Alpha", "Beta"]
    handler.body = json.dumps({"value": [{"referenceName": "System.Id"}, {}]}).encode()
    assert client.field_names() == {"System.Id"}
    handler.body = b'{"etwas": "anderes"}'
    with pytest.raises(AzureDevOpsError, match="kein Ergebnis der Abfrage"):
        client.query_ids("x")
    handler.status = 401
    with pytest.raises(AzureDevOpsError, match="HTTP 401"):
        client.identities(["ab-1"])


# --- Einstellungen in der Verwaltung -----------------------------------------------------------


def test_settings_are_saved_in_the_portal_and_take_effect(tmp_path: Path) -> None:
    from infraportal.host import PortalHost
    from infraportal.runtime_settings import resolve_settings

    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as admin:
        login(admin)
        page = admin.get("/admin/settings?app=ticketboard")
        assert page.status_code == 200
        for title in ("Welche Tickets", "Fristen je Priorität", "Abruf aus Azure DevOps"):
            assert title in page.text
        answer = admin.post(
            "/admin/settings",
            data={
                "csrf_token": csrf_from(page.text),
                "app": "ticketboard",
                "TICKETBOARD_PROJECTS": "Projekt\r\nEinkauf",
                "TICKETBOARD_DAYS_BY_PRIORITY": "Kritisch=3\r\nHoch=7",
                "TICKETBOARD_EXCLUDED_TAG": "Vorhaben",
                "TICKETBOARD_INTERVAL_MINUTES": "0",
            },
            follow_redirects=False,
        )
        assert answer.status_code == 303
        bad = admin.post(
            "/admin/settings",
            data={
                "csrf_token": csrf_from(page.text),
                "app": "ticketboard",
                "TICKETBOARD_DAYS_BY_PRIORITY": "Hoch",
            },
            follow_redirects=False,
        )
        assert bad.status_code != 303
        assert "Priorität=Tage" in bad.text
    settings, problem = resolve_settings(env)
    assert problem is None
    board = settings.ticketboard
    assert board.projects == ("Projekt", "Einkauf")
    assert board.days_by_priority == (("Kritisch", 3), ("Hoch", 7))
    assert board.excluded_tag == "Vorhaben"
    assert board.interval_minutes == 0


# --- Seiten zu je 100 (seit 3.23.1) -------------------------------------------------------------


def test_long_lists_come_in_pages_of_one_hundred(client: TestClient, board: FakeBoard) -> None:
    board.items = [item(1000 + n, f"Ticket {n}", changed=400 - n) for n in range(230)]
    token = fetched(client)
    first = client.get("/ticketboard/").text
    assert first.count("/_workitems/edit/") == 100
    assert f"1{DASH}100 von 230 Tickets" in first
    assert "edit/1000/" in first
    assert "edit/1100/" not in first
    # Der Anker hält die Liste im Blick (bis 3.31.0 stand man nach dem Blättern oben).
    assert '<a href="/ticketboard/?page=2#tickets" rel="next">Weiter »</a>' in first
    assert '<section class="card" id="tickets">' in first
    # Die Kennzahlen zählen alle Tickets, nicht nur die Seite.
    assert '<span class="tb-stat-value">230</span><span class="tb-stat-label">Tickets' in first
    last = client.get("/ticketboard/", params={"page": "3", "show": "liegengeblieben"}).text
    assert last.count("/_workitems/edit/") == 30
    assert f"201{DASH}230 von 230 Tickets" in last
    assert 'href="/ticketboard/?show=liegengeblieben&amp;page=2#tickets" rel="prev"' in last
    # Unsinn als Seite landet auf einer gültigen.
    assert client.get("/ticketboard/", params={"page": "999"}).text.count("edit/") == 30
    assert client.get("/ticketboard/", params={"page": "x"}).text.count("edit/") == 100
    # Mit Personen: die ersten 100 und ein Hinweis, keine Seiten.
    people = client.post("/ticketboard/personen", data={"csrf_token": token}).text
    assert people.count("/_workitems/edit/") == 100
    assert "130 weitere stehen im „CSV mit Personen“" in people
    assert 'class="pager"' not in people
    # Der Export enthält alle.
    assert len(client.get("/ticketboard/export.csv").text.strip().splitlines()) == 231


def test_the_page_is_split_into_tabs(client: TestClient) -> None:
    fetched(client)
    page = client.get("/ticketboard/", params={"project": "Projekt B", "show": "termin"}).text
    assert '<nav class="tabs" aria-label="Bereiche der Ticket-Übersicht">' in page
    # Der Filter wandert mit; „Tickets“ ist die Vorgabe und steht ohne tab in der Adresse.
    query = "project=Projekt+B&amp;show=termin"
    assert f'<a href="/ticketboard/?{query}" aria-current="page">Tickets</a>' in page
    for key, title in (("projekte", "Projekte"), ("status", "Status"), ("verlauf", "Verlauf")):
        assert f'<a href="/ticketboard/?{query}&amp;tab={key}">{title}</a>' in page
    # Jeder Reiter zeigt Kennzahlen und Filter, aber nur seinen Teil.
    for key, own in (("projekte", "<h2>Je Projekt</h2>"), ("verlauf", "<h2>Verlauf: ")):
        other = client.get("/ticketboard/", params={"tab": key}).text
        assert own in other
        assert '<span class="tb-stat-label">liegengeblieben</span>' in other
        assert '<section class="card" id="tickets">' not in other
        assert f'<input type="hidden" name="tab" value="{key}">' in other
    # Unbekanntes ist „Tickets“.
    assert '<section class="card" id="tickets">' in client.get("/ticketboard/?tab=unsinn").text


def test_short_lists_have_no_pager(client: TestClient) -> None:
    fetched(client)
    page = client.get("/ticketboard/").text
    assert "5 Tickets" in page
    assert 'class="pager"' not in page


def test_fetching_writes_exactly_one_audit_entry(client: TestClient, settings: Settings) -> None:
    """Der fachliche Eintrag ersetzt „POST Pfad“ der zentralen Prüfung, statt daneben zu stehen."""
    token = as_admin(client)
    with Database(settings.database_path).connect() as conn:
        (before,) = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()
    client.post("/ticketboard/abrufen", data={"csrf_token": token}, follow_redirects=False)
    background_done(client, "ticketboard")
    with Database(settings.database_path).connect() as conn:
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT actor, ip, action, outcome FROM audit_log WHERE id > ? ORDER BY id",
                (before,),
            )
        ]
    assert rows == [("admin", "testclient", "Ticket-Übersicht abrufen", "ok")]


# --- Personen ohne E-Mail-Adresse und „Alle Personen abfragen“ (seit 4.4.0) ----------------------


def people(client: TestClient, token: str, **changes: str) -> str:
    answer = client.post("/ticketboard/personen", data={"csrf_token": token, **changes})
    assert answer.status_code == 200
    return answer.text


def test_filter_people_without_a_mail_address(client: TestClient, board: FakeBoard) -> None:
    token = fetched(client)
    shown = people(client, token)
    assert "2 Personen, davon 1 ohne E-Mail-Adresse." in shown
    assert '<span class="pill tb-warn">keine E-Mail-Adresse</span>' in shown
    only = people(client, token, no_mail="1")
    assert "1 Person ohne E-Mail-Adresse." in only
    assert 'name="no_mail" value="1" checked' in only
    # Tickets von Max; nicht Erika (hat eine Adresse) und nicht das ohne Person.
    assert "edit/102/" in only
    assert "edit/105/" in only
    assert "edit/101/" not in only
    assert "edit/103/" not in only
    rows = _csv(client.post("/ticketboard/export.csv", data={"csrf_token": token, "no_mail": "1"}))
    assert {row[0] for row in rows[1:]} == {"102", "105"}
    assert "ohne E-Mail-Adresse" in client.get("/admin/audit").text


def test_unreadable_addresses_are_not_called_missing(client: TestClient, board: FakeBoard) -> None:
    token = fetched(client)
    board.no_identity_scope = True
    shown = people(client, token, no_mail="1")
    assert "Der Filter „Nur ohne E-Mail-Adresse“ wirkt deshalb nicht." in shown
    assert "edit/101/" in shown
    assert "keine E-Mail-Adresse</span>" not in shown
    assert '<span class="pill tb-warn">keine</span>' not in shown


def test_admins_ask_for_everyone_whatever_the_filter(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = fetched(client)
    monkeypatch.setattr("infraportal.ticketboard.web.board.MAX_TICKETS", 2)
    assert "Mehr als 2 Tickets" in people(client, token)
    shown = people(client, token, project="Projekt B", show="termin", q="nichts", all="1")
    assert "Alle Tickets der Übersicht: 2 Personen" in shown
    for number in (101, 102, 103, 105, 201):
        assert f"edit/{number}/" in shown
    # Der Export der Seite nimmt denselben Umfang.
    export = shown.split('action="/ticketboard/export.csv"')[1].split("</form>")[0]
    assert '<input type="hidden" name="all" value="1">' in export
    assert "Alle Personen zu Tickets abrufen" in client.get("/admin/audit").text


@pytest.mark.parametrize(
    ("role", "leads", "sees", "asks"),
    [
        (ROLE_USER, False, True, False),
        (ROLE_VIEWER, False, False, False),
        (ROLE_USER, True, True, True),
        (ROLE_VIEWER, True, True, True),
    ],
)
def test_who_may_ask_for_everyone(
    client: TestClient, settings: Settings, role: str, leads: bool, sees: bool, asks: bool
) -> None:
    fetched(client)
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})
    token = as_user(client, settings, "person", role)
    if leads:
        Repository(Database(settings.database_path)).set_teams(
            "person", ("Team A",), restricted=False, leads=("Team A",)
        )
    tab = client.get("/ticketboard/", params={"tab": "personen"}).text
    assert ("Personen anzeigen" in tab) is sees
    assert ("Alle Personen abfragen" in tab) is asks
    for path in ("personen", "export.csv"):
        plain = client.post(f"/ticketboard/{path}", data={"csrf_token": token})
        assert plain.status_code == (200 if sees else 403)
        everyone = client.post(f"/ticketboard/{path}", data={"csrf_token": token, "all": "1"})
        assert everyone.status_code == (200 if asks else 403)

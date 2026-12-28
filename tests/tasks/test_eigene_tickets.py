"""Eigene Tickets aus Azure DevOps auf „Meine Aufgaben“.

Oben wählt jeder, was die Seite zeigt: Aufgaben (Vorgabe), Tickets oder beides; je Benutzer in
der Datenbank gemerkt (Migration 126). Die Tickets folgen der Darstellung der Seite: als Liste
in den Gruppen nach Fälligkeit wie die Aufgaben, mit der Marke „liegengeblieben“, als Kanban je
Status eine Spalte; mit „Beides“ gemischt in einer Liste bzw. in den Spalten der Aufgaben
(``TASKS_TICKET_STATES``). Abruf nur, wenn die Wahl Tickets enthält, und nur mit dem eigenen
Zugriffstoken; Meldungen statt einer kaputten Seite, Begrenzung, Zwischenspeicher."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import (
    DEFAULT_TICKET_STATES,
    TICKET_LANE_DEFAULT,
    TICKET_LANES,
    Settings,
    load_settings,
    parse_ticket_states,
)
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.devopsaccounts import DevopsAccounts, OwnTokenRequired
from infraportal.env import ConfigError
from infraportal.integrations.azuredevops.client import AzureDevOpsError, WorkItemDraft
from infraportal.runtime_settings import DEFINITIONS, key_env
from infraportal.secretstore import SecretBox, key_file_path
from infraportal.tasklinks import (
    OWN_DUE_UNKNOWN,
    OWN_DUE_UNSET,
    OWN_FAILED,
    OWN_MISSING,
    OWN_REJECTED,
    OwnTicket,
    OwnTickets,
)
from infraportal.tasks.models import STATUS_DONE, STATUS_TITLES, STATUS_WORKING
from infraportal.tasks.options import (
    CONTENT_BOTH,
    CONTENT_TASKS,
    CONTENT_TICKETS,
    CONTENTS,
    OptionStore,
)
from infraportal.tasks.web.own_tickets import (
    mixed_groups,
    own_view,
    ticket_columns,
    ticket_lane,
)
from infraportal.web import create_app
from infraportal.web.own_tickets import (
    ERROR_KEEP_SECONDS,
    KEEP_SECONDS,
    READ_MAX,
    SHOWN,
    OwnTicketReader,
    build_wiql,
    can_read,
)

from ..conftest import base_env, make_client, undo_ticket_reference
from .helpers import World, add_task, as_user, build_world

BASE = "https://devops.example.test/Sammlung"
PRIO = "Custom.Priority"
DUE = "Custom.Faellig"
SHARED = "p" * 52
OWN = "a" * 52
OTHER_OWN = "c" * 52
SECRET_DETAIL = "TF401019: Rohmeldung der Gegenstelle"


def item(
    number: int,
    title: str,
    *,
    priority: object = "Normal",
    state: str = "Aktiv",
    changed: int = 1,
    project: str = "Projekt A",
    due: str = "",
    stamp: datetime | None = None,
) -> dict[str, object]:
    """``changed``: Tage vor dem 2026-12-01; ``stamp`` nennt die letzte Änderung stattdessen
    genau. ``due``: Wert des Fälligkeitsfelds, wie Azure DevOps ihn liefert."""
    stamp = stamp or datetime(2026, 12, 1, 8, 0, tzinfo=UTC) - timedelta(days=changed)
    fields: dict[str, object] = {
        "System.Id": number,
        "System.Title": title,
        "System.TeamProject": project,
        "System.WorkItemType": "Aufgabe",
        "System.State": state,
        "System.ChangedDate": stamp.isoformat().replace("+00:00", "Z"),
    }
    if priority is not None:
        fields[PRIO] = priority
    if due:
        fields[DUE] = due
    return {"id": number, "fields": fields}


ITEMS = [
    item(11, "Normal, alt", changed=30),
    item(12, "Kritisch <b>fett</b>", priority="Kritisch", changed=9),
    item(13, "Normal, neu", changed=2),
    item(14, "Ohne Priorität", priority=None, changed=1, project=""),
    item(15, "Hoch", priority="Hoch", state="Neu", changed=5),
]


@dataclass
class Record:
    items: list[dict[str, object]] = field(default_factory=lambda: list(ITEMS))
    fields: set[str] = field(default_factory=lambda: {"System.Id", "System.Title", PRIO})
    fail: str = ""
    queries: list[tuple[str, str, int | None]] = field(default_factory=list)
    """(Token, Abfrage, top) je Aufruf von ``query_ids``."""
    batches: list[tuple[str, list[int], list[str]]] = field(default_factory=list)
    field_calls: list[str] = field(default_factory=list)


@dataclass
class Devops:
    """Azure DevOps mit einem Token je Person wie ``AzureDevOpsClient.with_pat``."""

    record: Record = field(default_factory=Record)
    pat: str = SHARED
    personal: bool = False

    def with_pat(self, pat: str) -> Devops:
        return replace(self, pat=pat, personal=True)

    def create(self, draft: WorkItemDraft) -> int:
        raise AssertionError("Der Abschnitt legt nichts an")

    def validate(self, draft: WorkItemDraft) -> None:
        raise AssertionError("Der Abschnitt legt nichts an")

    def field_names(self) -> set[str]:
        self.record.field_calls.append(self.pat)
        return set(self.record.fields)

    def query_ids(self, wiql: str, top: int | None = None) -> list[int]:
        self.record.queries.append((self.pat, wiql, top))
        if self.record.fail:
            raise AzureDevOpsError(self.record.fail)
        ids = [entry["id"] for entry in self.record.items]
        return ids[:top] if top else ids  # type: ignore[return-value]

    def work_item_fields(self, ids: list[int], fields: list[str]) -> list[dict[str, object]]:
        self.record.batches.append((self.pat, list(ids), list(fields)))
        wanted = set(ids)
        return [entry for entry in self.record.items if entry["id"] in wanted]


def devops_env(tmp_path: Path) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "AZDO_URL": BASE,
        "AZDO_PAT": SHARED,
        "TICKETBOARD_FIELD_PRIORITY": PRIO,
        "TICKETBOARD_DAYS_BY_PRIORITY": "Normal=14\nKritisch=3\nHoch=7",
        "TICKETBOARD_EXCLUDED_STATES": "Geschlossen, Erledigt, O'Brien",
    }


def accounts(settings: Settings) -> DevopsAccounts:
    """Dieselbe Ablage wie im Portal (web/app.py), mit der Schlüsseldatei neben der Datenbank."""
    box = SecretBox(key_file_path(key_env(settings.database_path)))
    return DevopsAccounts(
        Database(settings.database_path), lambda: box, BASE, settings.display_timezone
    )


def give_token(world: World, user: str, value: str = OWN) -> None:
    accounts(world.settings).set(world.ids[user], value)


@dataclass
class Portal:
    client: TestClient
    world: World
    record: Record


def open_portal(env: dict[str, str], devops: Devops) -> Iterator[Portal]:
    settings = load_settings(env)
    app = create_app(settings, start_scheduler=False, work_items=devops)
    with TestClient(app, base_url="https://portal.example.test") as client:
        yield Portal(client, build_world(settings), devops.record)


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[Portal]:
    """Ohne Feld für die Fälligkeit in der Anbindung."""
    yield from open_portal(devops_env(tmp_path), Devops())


@pytest.fixture
def due_portal(tmp_path: Path) -> Iterator[Portal]:
    """Mit Feld für die Fälligkeit (``AZDO_FIELD_DUE_DATE``), das es in der Sammlung gibt."""
    devops = Devops()
    devops.record.fields.add(DUE)
    yield from open_portal({**devops_env(tmp_path), "AZDO_FIELD_DUE_DATE": DUE}, devops)


def choose(portal: Portal, token: str, content: str, *, back: str = "/tasks/") -> str:
    """Einer der drei Knöpfe „Aufgaben | Tickets | Beides“, wie der Browser ihn sendet; liefert
    das Ziel der Umleitung."""
    answer = portal.client.post(
        "/tasks/content",
        data={"csrf_token": token, "back": back, "content": content},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    return answer.headers["location"]


def pressed(page: str, content: str) -> bool:
    return f'name="content" value="{content}" aria-pressed="true"' in page


def lane(page: str, status: str) -> str:
    """Eine Spalte des Aufgaben-Boards."""
    start = page.index(f'aria-labelledby="lane-{status}"')
    return page[start : page.index("</section>", start)]


# --- Wahl: Aufgaben, Tickets, Beides ------------------------------------------------------------


def test_default_is_tasks_and_asks_nothing(portal: Portal) -> None:
    world = portal.world
    add_task(world, "Eigene Aufgabe", assignee_id=world.ids["anna"])
    give_token(world, "anna")
    as_user(portal.client, "anna")
    page = portal.client.get("/tasks/").text
    assert '<h1>Meine Aufgaben <span class="muted">(1)</span></h1>' in page
    # Zweite Gruppe der Toolbar, neben „Liste | Kanban“: drei Knöpfe eines Formulars.
    assert 'action="/tasks/content"' in page
    places = [
        page.index('role="group" aria-label="Darstellung"'),
        page.index('role="group" aria-label="Inhalt"'),
        page.index('value="aufgaben" aria-pressed="true">Aufgaben</button>'),
        page.index('value="tickets" aria-pressed="false">Tickets</button>'),
        page.index('value="beides" aria-pressed="false">Beides</button>'),
        page.index("</div>", page.index('aria-label="Inhalt"')),
    ]
    assert places == sorted(places)
    assert page.count('aria-pressed="true"') == 1
    # Nur Aufgaben: keine Anfrage an Azure DevOps, kein Wort von Tickets.
    assert portal.record.queries == []
    assert portal.record.field_calls == []
    for absent in ("own-tickets", "own-note", "own-foot", "meine-tickets", "Azure DevOps"):
        assert absent not in page
    assert "Eigene Aufgabe" in page
    # Die Wahl gibt es nur auf „Meine Aufgaben“.
    assert "content-switch" not in portal.client.get("/tasks/board").text


def test_choice_is_remembered_per_user_and_noted_when_tickets_come_or_go(portal: Portal) -> None:
    world = portal.world
    give_token(world, "anna")
    give_token(world, "carla")
    token = as_user(portal.client, "anna")
    assert choose(portal, token, "beides", back="/tasks/?view=kanban") == "/tasks/?view=kanban"
    options = OptionStore(world.database)
    assert options.content(world.ids["anna"]) == CONTENT_BOTH
    assert options.content(world.ids["carla"]) == CONTENT_TASKS
    # Neue Sitzung, kein Cookie von vorher: Die Wahl kommt aus der Datenbank.
    as_user(portal.client, "anna")
    assert pressed(portal.client.get("/tasks/").text, "beides")
    assert pressed(portal.client.get("/tasks/?view=kanban").text, "beides")
    as_user(portal.client, "carla")
    assert pressed(portal.client.get("/tasks/").text, "aufgaben")
    assert [pat for pat, _, _ in portal.record.queries] == [OWN]

    # Zwischen „Beides“ und „Tickets“: kein neuer Abruf, kein Eintrag im Protokoll.
    token = as_user(portal.client, "anna")
    assert choose(portal, token, "tickets") == "/tasks/"
    assert pressed(portal.client.get("/tasks/").text, "tickets")
    assert len(portal.record.queries) == 1
    # Zurück auf „Aufgaben“: Azure DevOps wird nicht mehr gefragt.
    choose(portal, token, "aufgaben")
    page = portal.client.get("/tasks/").text
    assert pressed(page, "aufgaben")
    assert "own-foot" not in page
    assert len(portal.record.queries) == 1
    # Wieder eingeschaltet: frisch gelesen, nicht aus dem Zwischenspeicher.
    choose(portal, token, "tickets")
    portal.client.get("/tasks/")
    assert len(portal.record.queries) == 2
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Aufgaben: eigene%' ORDER BY id"
        ).fetchall()
    assert rows == [
        ("Aufgaben: eigene Tickets anzeigen", "anna"),
        ("Aufgaben: eigene Tickets ausblenden", "anna"),
        ("Aufgaben: eigene Tickets anzeigen", "anna"),
    ]


def test_choice_needs_the_csrf_token_a_known_value_and_ignores_foreign_targets(
    portal: Portal,
) -> None:
    token = as_user(portal.client, "anna")
    for data, status in (
        ({"csrf_token": "", "content": "tickets"}, 403),
        ({"csrf_token": "falsch", "content": "tickets"}, 403),
        ({"csrf_token": token, "content": "tafel"}, 400),
        ({"csrf_token": token}, 400),
    ):
        answer = portal.client.post("/tasks/content", data=data, follow_redirects=False)
        assert answer.status_code == status, data
    assert OptionStore(portal.world.database).content(portal.world.ids["anna"]) == CONTENT_TASKS
    assert choose(portal, token, "tickets", back="https://example.test/x") == "/tasks/"
    # Die Wege des früheren Hakens und des früheren Umschalters gibt es nicht mehr.
    for old in ("/tasks/own-tickets", "/tasks/own-tickets/view"):
        answer = portal.client.post(
            old, data={"csrf_token": token, "show": "1", "view": "board"}, follow_redirects=False
        )
        assert answer.status_code in (404, 405), old


def test_read_only_role_may_choose_for_itself(portal: Portal) -> None:
    world = portal.world
    give_token(world, "bert")
    token = as_user(portal.client, "bert")
    assert 'class="content-switch keep-writable"' in portal.client.get("/tasks/").text
    choose(portal, token, "tickets")
    assert OptionStore(world.database).content(world.ids["bert"]) == CONTENT_TICKETS
    assert "Kritisch" in portal.client.get("/tasks/").text
    # Andere schreibende Wege bleiben für „Nur-Lesen“ zu.
    answer = portal.client.post("/tasks/new", data={"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 403


# --- Abruf --------------------------------------------------------------------------------------


def test_tickets_come_with_the_own_token_sorted_and_linked(portal: Portal) -> None:
    world = portal.world
    add_task(world, "Eigene Aufgabe", assignee_id=world.ids["anna"])
    give_token(world, "anna")
    token = as_user(portal.client, "anna")
    choose(portal, token, "tickets")
    page = portal.client.get("/tasks/").text
    # Nur Tickets: Die Aufgaben stehen nicht auf der Seite, die Überschrift zählt die Tickets.
    assert "Eigene Aufgabe" not in page
    assert '<h1>Meine Tickets <span class="muted">(5)</span></h1>' in page
    assert "meine-tickets" not in page  # kein eigener Abschnitt mehr
    # Ohne Fälligkeit: nach Priorität (kürzeste Frist der Ticket-Übersicht zuerst), dann zuletzt
    # geändert; ohne Priorität am Ende.
    order = [page.index(f">#{number}&nbsp;") for number in (12, 15, 13, 11, 14)]
    assert order == sorted(order)
    assert f'href="{BASE}/Projekt%20A/_workitems/edit/12/"' in page
    assert f'href="{BASE}/_workitems/edit/14/"' in page  # Projekt nicht geliefert
    assert 'rel="noopener noreferrer"' in page
    assert "Kritisch &lt;b&gt;fett&lt;/b&gt;" in page
    # Nummer und Titel öffnen das Ticket in Azure DevOps.
    assert page.count('title="In Azure DevOps öffnen">') == 2 * page.count('data-label="Nummer"')
    # Der neue Tab steht im Namen des Links, nicht nur im title; der Seitentitel folgt der h1.
    assert page.count('<span class="visually-hidden"> (öffnet in neuem Tab)</span></a>') == (
        2 * page.count('data-label="Nummer"')
    )
    assert "<title>Meine Tickets · " in page
    assert '<td data-label="Status">Neu</td>' in page
    assert '<td data-label="Priorität">Hoch</td>' in page
    assert '<td data-label="Priorität">—</td>' in page
    assert "<caption" in page
    assert "Tickets: Stand " in page
    assert "Angezeigt sind" not in page
    # Kein Feld für die Fälligkeit eingestellt: eine Gruppe, und eine Zeile oben sagt, warum.
    assert "kein Feld für die Fälligkeit eingestellt" in page
    assert page.index("kein Feld für die Fälligkeit") < page.index("<table")
    assert page.count('<section class="due-group') == 1
    assert '<h2 id="group-none">Ohne Datum <span class="muted">(5)</span></h2>' in page
    assert page.count('<td data-label="Fällig">—</td>') == 5
    # Eine Abfrage, mit dem eigenen Token, nach @Me, ohne die erledigten Zustände.
    assert [(pat, top) for pat, _, top in portal.record.queries] == [(OWN, READ_MAX + 1)]
    wiql = portal.record.queries[0][1]
    assert "[System.AssignedTo] = @Me" in wiql
    assert "[System.State] NOT IN ('Geschlossen', 'Erledigt', 'O''Brien')" in wiql
    assert wiql == build_wiql(world.settings.ticketboard.excluded_states)
    pat, ids, fields = portal.record.batches[0]
    assert pat == OWN
    assert ids == [11, 12, 13, 14, 15]
    assert PRIO in fields
    assert "System.AssignedTo" not in fields
    assert SHARED not in page
    assert OWN not in page


def test_without_own_token_there_is_a_message_and_no_call(portal: Portal) -> None:
    world = portal.world
    add_task(world, "Bleibt sichtbar", assignee_id=world.ids["anna"])
    token = as_user(portal.client, "anna")
    choose(portal, token, "beides")
    for view in ("", "?view=kanban"):
        answer = portal.client.get(f"/tasks/{view}")
        assert answer.status_code == 200
        page = answer.text
        assert "kein eigenes Zugriffstoken" in page
        assert 'href="/account#devops"' in page
        # Die Meldung steht oben unter der Toolbar; die Aufgaben bleiben.
        assert page.index("content-switch") < page.index("kein eigenes Zugriffstoken")
        assert page.index("kein eigenes Zugriffstoken") < page.index("Bleibt sichtbar")
        assert '<h1>Meine Aufgaben und Tickets <span class="muted">(1)</span></h1>' in page
        assert "ticket-card" not in page
        assert "kind-tickets" not in page
    record = portal.record
    assert record.queries == []
    assert record.batches == []
    assert record.field_calls == []
    # Nur Tickets: die Meldung, sonst nichts.
    choose(portal, token, "tickets")
    page = portal.client.get("/tasks/").text
    assert "kein eigenes Zugriffstoken" in page
    assert "Bleibt sichtbar" not in page
    assert "<table" not in page


def test_error_from_azure_devops_is_a_message_without_the_raw_text(
    portal: Portal, caplog: pytest.LogCaptureFixture
) -> None:
    world = portal.world
    add_task(world, "Bleibt sichtbar", assignee_id=world.ids["anna"])
    give_token(world, "anna")
    token = as_user(portal.client, "anna")
    choose(portal, token, "beides")
    portal.record.fail = f"Azure DevOps antwortete mit HTTP 500: {SECRET_DETAIL}"
    with caplog.at_level(logging.WARNING):
        page = portal.client.get("/tasks/")
    assert page.status_code == 200
    assert "Bleibt sichtbar" in page.text
    assert "ließen sich gerade nicht aus Azure DevOps lesen (HTTP 500)" in page.text
    assert "deine Aufgaben sind davon nicht betroffen" in page.text
    assert "Tickets: Stand " in page.text
    assert SECRET_DETAIL not in page.text
    assert "TF401019" not in caplog.text
    assert OWN not in caplog.text
    assert "AzureDevOpsError" in caplog.text


def test_rejected_token_points_to_the_account(portal: Portal) -> None:
    give_token(portal.world, "anna")
    token = as_user(portal.client, "anna")
    portal.record.fail = "Azure DevOps antwortete mit HTTP 401 (dein Zugriffstoken prüfen)"
    choose(portal, token, "tickets")
    page = portal.client.get("/tasks/").text
    assert "hat dein Zugriffstoken nicht angenommen (HTTP 401)" in page
    assert 'href="/account#devops"' in page
    assert '<h1>Meine Tickets <span class="muted">(0)</span></h1>' in page


def test_no_open_ticket_is_said_in_one_line(portal: Portal) -> None:
    portal.record.items = []
    give_token(portal.world, "anna")
    token = as_user(portal.client, "anna")
    choose(portal, token, "tickets")
    for view in ("", "?view=kanban"):
        page = portal.client.get(f"/tasks/{view}").text
        assert "Dir ist in Azure DevOps kein offenes Ticket zugewiesen." in page
        assert "<table" not in page
        assert "own-board" not in page


def test_more_than_the_limit_is_cut_with_a_note(portal: Portal) -> None:
    portal.record.items = [item(1000 + n, f"Ticket {n}", changed=n) for n in range(SHOWN + 7)]
    give_token(portal.world, "anna")
    token = as_user(portal.client, "anna")
    choose(portal, token, "tickets")
    page = portal.client.get("/tasks/").text
    assert page.count("<tr>") == SHOWN + 1  # mit der Kopfzeile
    # Die Überschrift zählt, was gezeigt wird; die Zeile unter der Liste nennt alle.
    assert f'<h1>Meine Tickets <span class="muted">({SHOWN})</span></h1>' in page
    note = f"Angezeigt sind die ersten {SHOWN} von {SHOWN + 7} offenen Tickets"
    assert page.index("</table>") < page.index(note) < page.index("Tickets: Stand ")
    assert ">#1000&nbsp;" in page
    assert f">#{1000 + SHOWN}&nbsp;" not in page
    # Dieselbe Zeile unter dem Board.
    board = portal.client.get("/tasks/?view=kanban").text
    assert board.index("own-board") < board.index(note)
    assert board.count('<article class="task-card') == SHOWN


def test_no_choice_without_azure_devops(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        world = build_world(settings)
        token = as_user(client, "anna")
        page = client.get("/tasks/").text
        assert '<h1>Meine Aufgaben <span class="muted">(0)</span></h1>' in page
        assert 'aria-label="Darstellung"' in page
        for absent in ('aria-label="Inhalt"', "content-switch", "/tasks/content", "own-"):
            assert absent not in page
        answer = client.post(
            "/tasks/content",
            data={"csrf_token": token, "content": "beides"},
            follow_redirects=False,
        )
        assert answer.status_code == 404
        assert OptionStore(world.database).content(world.ids["anna"]) == CONTENT_TASKS


def test_a_client_that_only_creates_cannot_read() -> None:
    class OnlyCreates:
        def create(self, draft: WorkItemDraft) -> int:
            return 1

        def validate(self, draft: WorkItemDraft) -> None:
            return None

    assert not can_read(OnlyCreates())
    assert not can_read(None)
    assert can_read(Devops())


# --- Zwischenspeicher ---------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Bench:
    reader: OwnTicketReader
    record: Record
    clock: Clock
    accounts: DevopsAccounts
    user: int


def make_bench(tmp_path: Path, **extra: str) -> Bench:
    settings = load_settings({**devops_env(tmp_path), **extra})
    database = Database(settings.database_path)
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', '2026-12-01T00:00:00Z')"
        )
        user = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    devops = Devops()
    clock = Clock()
    store = accounts(settings)
    assert settings.azure_devops is not None
    reader = OwnTicketReader(
        devops,
        store,
        database,
        settings.azure_devops,
        settings.ticketboard,
        clock=clock,
        zone=settings.display_timezone,
    )
    return Bench(reader, devops.record, clock, store, user)


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return make_bench(tmp_path)


@pytest.fixture
def due_bench(tmp_path: Path) -> Bench:
    found = make_bench(tmp_path, AZDO_FIELD_DUE_DATE=DUE)
    found.record.fields.add(DUE)
    return found


def test_cache_answers_for_a_few_minutes_then_reads_again(bench: Bench) -> None:
    bench.accounts.set(bench.user, OWN)
    first = bench.reader(bench.user)
    assert [ticket.id for ticket in first.tickets] == [12, 15, 13, 11, 14]
    bench.clock.now += KEEP_SECONDS - 1
    assert bench.reader(bench.user) is first
    assert len(bench.record.queries) == 1
    bench.clock.now += 2
    assert bench.reader(bench.user) is not first
    assert len(bench.record.queries) == 2
    # Ob es das Prioritätsfeld gibt, fragt das Portal seltener.
    assert len(bench.record.field_calls) == 1
    bench.reader.forget(bench.user)
    bench.reader(bench.user)
    assert len(bench.record.queries) == 3


def test_cache_does_not_outlive_the_token(bench: Bench) -> None:
    bench.accounts.set(bench.user, OWN)
    assert bench.reader(bench.user).total == 5
    # Token entfernt: nichts Gemerktes, kein Aufruf, auch nicht mit dem gemeinsamen Token.
    bench.accounts.remove(bench.user)
    gone = bench.reader(bench.user)
    assert gone.problem == OWN_MISSING
    assert gone.tickets == ()
    assert len(bench.record.queries) == 1
    # Neues Token, in derselben Sekunde eingetragen: sofort damit gelesen.
    bench.accounts.set(bench.user, OTHER_OWN)
    assert bench.reader(bench.user).total == 5
    assert [pat for pat, _, _ in bench.record.queries] == [OWN, OTHER_OWN]
    # Gewechselt, ohne es vorher zu entfernen.
    bench.accounts.set(bench.user, OWN)
    bench.reader(bench.user)
    assert [pat for pat, _, _ in bench.record.queries] == [OWN, OTHER_OWN, OWN]
    assert SHARED not in {pat for pat, _, _ in bench.record.queries}


def test_an_error_is_kept_shorter_and_a_new_token_reads_at_once(bench: Bench) -> None:
    bench.accounts.set(bench.user, OWN)
    bench.record.fail = "Azure DevOps antwortete mit HTTP 203 statt 200 (dein Zugriffstoken prüfen)"
    failed = bench.reader(bench.user)
    assert (failed.problem, failed.status) == (OWN_REJECTED, 203)
    bench.clock.now += ERROR_KEEP_SECONDS - 1
    assert bench.reader(bench.user) is failed
    assert len(bench.record.queries) == 1
    bench.record.fail = ""
    bench.accounts.set(bench.user, OTHER_OWN)
    assert bench.reader(bench.user).problem == ""
    bench.record.fail = "Azure DevOps nicht erreichbar (ConnectionResetError)"
    bench.clock.now += KEEP_SECONDS + 1
    down = bench.reader(bench.user)
    assert (down.problem, down.status) == (OWN_FAILED, 0)
    bench.record.fail = ""
    bench.clock.now += ERROR_KEEP_SECONDS + 1
    assert bench.reader(bench.user).problem == ""


def test_token_for_another_address_is_not_sent(bench: Bench) -> None:
    bench.accounts.set(bench.user, OWN)
    with bench.accounts._db.transaction() as conn:
        conn.execute("UPDATE user_devops_tokens SET url = 'https://alt.example.test'")
    result = bench.reader(bench.user)
    assert result.problem == OWN_REJECTED
    assert bench.record.queries == []
    assert bench.record.field_calls == []


def test_more_than_one_read_is_capped_and_missing_priority_field_is_left_out(
    bench: Bench,
) -> None:
    bench.accounts.set(bench.user, OWN)
    bench.record.fields = {"System.Id"}
    bench.record.items = [item(n, f"T{n}", changed=n) for n in range(1, READ_MAX + 30)]
    result = bench.reader(bench.user)
    assert result.capped
    assert result.more
    assert result.total == READ_MAX
    assert len(result.tickets) == SHOWN
    _, ids, fields = bench.record.batches[0]
    assert len(ids) == READ_MAX
    assert PRIO not in fields


def test_an_overdue_ticket_beyond_the_first_block_is_read_and_comes_first(
    due_bench: Bench,
) -> None:
    """Ein überfälliges Ticket jenseits des ersten Blocks der zuletzt geänderten muss trotzdem
    gelesen werden."""
    due_bench.accounts.set(due_bench.user, OWN)
    due_bench.record.items = [item(n, f"T{n}", changed=n) for n in range(1, 231)]
    due_bench.record.items.append(
        item(900, "Alt und überfällig", changed=400, due="2026-07-27T00:00:00Z")
    )
    result = due_bench.reader(due_bench.user)
    assert not result.capped
    assert result.total == 231
    assert result.tickets[0].id == 900
    _, ids, _ = due_bench.record.batches[0]
    assert len(ids) == 231


# --- Fälligkeit, „liegengeblieben“, Liste und Board ---------------------------------------------


def noon(day: date) -> str:
    return f"{day.isoformat()}T12:00:00Z"


def dated_items(today: date) -> list[dict[str, object]]:
    """Fünf Tickets relativ zu heute; in der Reihenfolge, in der Azure DevOps sie liefert."""
    now = datetime.now(UTC)
    return [
        item(25, "Ohne Termin", state="", stamp=now),
        item(
            24,
            "Später",
            state="Wartet",
            stamp=now - timedelta(days=20),
            due=noon(today + timedelta(days=40)),
        ),
        item(23, "Heute", priority="Hoch", stamp=now, due=noon(today)),
        item(
            21,
            "Seit gestern",
            state="Neu",
            stamp=now - timedelta(days=1),
            due=noon(today - timedelta(days=1)),
        ),
        item(
            26,
            "Seit fünf Tagen",
            state="Neu",
            stamp=now - timedelta(days=1),
            due=noon(today - timedelta(days=5)),
        ),
        item(
            22,
            "Seit gestern, kritisch",
            priority="Kritisch",
            stamp=now - timedelta(days=4),
            due=noon(today - timedelta(days=1)),
        ),
    ]


def add_dated_tasks(world: World, today: date) -> dict[str, int]:
    """Vier Aufgaben für anna, passend zu ``dated_items``: überfällig, heute (hoch, in Arbeit),
    ohne Datum, wartend."""
    anna = world.ids["anna"]
    return {
        "late": add_task(
            world, "Aufgabe überfällig", assignee_id=anna, due_on=today - timedelta(days=2)
        ),
        "today": add_task(
            world,
            "Aufgabe heute",
            assignee_id=anna,
            due_on=today,
            priority="hoch",
            status="in_arbeit",
        ),
        "none": add_task(world, "Aufgabe ohne Datum", assignee_id=anna, tenants="FIRMA"),
        "waits": add_task(
            world,
            "Aufgabe wartet",
            assignee_id=anna,
            due_on=today + timedelta(days=50),
            status="wartet",
            waiting_for="Freigabe",
        ),
    }


def test_list_groups_by_due_like_the_tasks_and_marks_stale_tickets(due_portal: Portal) -> None:
    world = due_portal.world
    today = datetime.now(world.settings.display_timezone).date()
    due_portal.record.items = dated_items(today)
    add_dated_tasks(world, today)
    give_token(world, "anna")
    token = as_user(due_portal.client, "anna")
    choose(due_portal, token, "tickets")
    page = due_portal.client.get("/tasks/").text
    assert '<h1>Meine Tickets <span class="muted">(6)</span></h1>' in page
    assert "Aufgabe überfällig" not in page
    # Gruppen wie bei den Aufgaben, leere fehlen („Diese Woche“).
    heads = [
        page.index(f'<h2 id="group-{key}">{title} <span class="muted">({count})</span>')
        for key, title, count in (
            ("overdue", "Überfällig", 3),
            ("today", "Heute", 1),
            ("later", "Später", 1),
            ("none", "Ohne Datum", 1),
        )
    ]
    assert heads == sorted(heads)
    assert "group-week" not in page
    assert '<section class="due-group group-overdue"' in page
    assert page.count('<table class="data own-tickets">') == 4
    # In der Gruppe: Datum, dann Priorität, dann letzte Änderung.
    order = [page.index(f">#{number}&nbsp;") for number in (26, 22, 21, 23, 24, 25)]
    assert order == sorted(order)
    assert "<strong>überfällig</strong> seit 5 Tagen (" in page
    assert page.count("<strong>überfällig</strong> seit 1 Tag (") == 2
    assert (today - timedelta(days=5)).strftime("%d.%m.%Y") in page
    assert page.count("<strong>heute fällig</strong>") == 1
    assert f"fällig {(today + timedelta(days=40)).strftime('%d.%m.%Y')}" in page
    # Marke mit Text; die Frist kommt je Priorität aus der Ticket-Übersicht (Kritisch=3, Normal=14).
    assert page.count('class="pill stale"') == 2
    assert "liegengeblieben, 4 Tage ohne Änderung" in page
    assert "liegengeblieben, 20 Tage ohne Änderung" in page
    assert "own-no-due" not in page
    assert DUE in due_portal.record.batches[0][2]
    assert "own-board" not in page
    assert "board.js" not in page


def test_missing_due_field_puts_everything_without_date_and_says_why(due_portal: Portal) -> None:
    world = due_portal.world
    today = datetime.now(world.settings.display_timezone).date()
    due_portal.record.items = dated_items(today)
    due_portal.record.fields.discard(DUE)
    give_token(world, "anna")
    token = as_user(due_portal.client, "anna")
    choose(due_portal, token, "tickets")
    page = due_portal.client.get("/tasks/").text
    assert "gibt es in Azure DevOps nicht" in page
    assert "alle Tickets stehen unter „Ohne Datum“" in page
    assert page.count('<section class="due-group') == 1
    assert '<h2 id="group-none">Ohne Datum <span class="muted">(6)</span></h2>' in page
    assert "überfällig" not in page
    assert DUE not in due_portal.record.batches[0][2]
    # Die Marke hängt nicht am Datum.
    assert "liegengeblieben, 20 Tage ohne Änderung" in page
    # Auf dem Board fehlt der Halbsatz über die Gruppe.
    board = due_portal.client.get("/tasks/?view=kanban").text
    assert "gibt es in Azure DevOps nicht" in board
    assert "Ohne Datum“" not in board


def test_ticket_board_shows_a_lane_per_state_and_is_read_only(due_portal: Portal) -> None:
    world = due_portal.world
    today = datetime.now(world.settings.display_timezone).date()
    due_portal.record.items = dated_items(today)
    add_dated_tasks(world, today)
    give_token(world, "anna")
    token = as_user(due_portal.client, "anna")
    choose(due_portal, token, "tickets", back="/tasks/?view=kanban")
    page = due_portal.client.get("/tasks/?view=kanban").text
    assert '<h1>Meine Tickets <span class="muted">(6)</span></h1>' in page
    assert pressed(page, "tickets")
    assert 'href="/tasks/?view=kanban" aria-current="page"' in page
    assert 'class="kanban own-board"' in page
    assert "<table" not in page
    assert "Aufgabe überfällig" not in page
    # Spalten in der Reihenfolge, in der die Status in den sortierten Tickets zuerst vorkommen.
    lanes = [
        page.index(f'>{title} <span class="muted">({count})</span></h2>')
        for title, count in (("Neu", 2), ("Aktiv", 2), ("Wartet", 1), ("Ohne Status", 1))
    ]
    assert lanes == sorted(lanes)
    assert page.count('<section class="lane"') == 4
    cards = [
        page.index(f'<span class="task-no">#{number}</span>') for number in (26, 21, 22, 23, 24, 25)
    ]
    assert cards == sorted(cards)
    assert page.count('<article class="task-card') == 6
    assert page.count('<article class="task-card ticket-card late"') == 3
    # Der Titel öffnet das Ticket in Azure DevOps, in einem neuen Tab.
    assert (
        f'<a href="{BASE}/Projekt%20A/_workitems/edit/22/" target="_blank"'
        ' rel="noopener noreferrer" title="In Azure DevOps öffnen">'
        'Seit gestern, kritisch&nbsp;<span aria-hidden="true">↗</span>'
        '<span class="visually-hidden"> (öffnet in neuem Tab)</span></a>'
    ) in page
    assert "<span>Priorität: Kritisch</span>" in page
    assert "<span>Priorität: Normal</span>" in page
    assert "<strong>überfällig</strong> seit 5 Tagen (" in page
    assert "<strong>heute fällig</strong>" in page
    assert "<span>ohne Datum</span>" in page
    assert page.count('class="pill stale"') == 2
    assert "liegengeblieben, 4 Tage ohne Änderung" in page
    # Nur lesend: nichts zum Ziehen, kein Formular an der Karte, kein Skript des Boards.
    for absent in (
        "data-board",
        "data-task",
        "data-status",
        "data-movable",
        "draggable",
        "card-change",
        "board.js",
        "<dialog",
    ):
        assert absent not in page
    assert len(due_portal.record.queries) == 1


def test_both_as_list_mixes_tasks_and_tickets_by_due(due_portal: Portal) -> None:
    world = due_portal.world
    today = datetime.now(world.settings.display_timezone).date()
    due_portal.record.items = dated_items(today)
    tasks = add_dated_tasks(world, today)
    give_token(world, "anna")
    token = as_user(due_portal.client, "anna")
    choose(due_portal, token, "beides")
    page = due_portal.client.get("/tasks/").text
    assert '<h1>Meine Aufgaben und Tickets <span class="muted">(10)</span></h1>' in page
    assert "<title>Meine Aufgaben und Tickets · " in page
    assert pressed(page, "beides")
    # Eine Liste: je Gruppe eine Tabelle mit beiden Arten.
    heads = [
        page.index(f'<h2 id="group-{key}">{title} <span class="muted">({count})</span>')
        for key, title, count in (
            ("overdue", "Überfällig", 4),
            ("today", "Heute", 2),
            ("later", "Später", 2),
            ("none", "Ohne Datum", 2),
        )
    ]
    assert heads == sorted(heads)
    assert page.count('<table class="data mine mixed">') == 4
    assert 'class="data own-tickets"' not in page
    assert (
        "<thead><tr><th>Art</th><th>Titel</th><th>Fällig</th><th>Status</th><th>Priorität</th>"
        "<th>Sachgebiet</th><th>Mandant</th><th>Fortschritt</th></tr></thead>"
    ) in page
    # Nach Datum; am selben Tag die Aufgabe vor dem Ticket.
    order = [
        page.index(text)
        for text in (
            ">Seit fünf Tagen&nbsp;",
            ">Aufgabe überfällig</a>",
            ">Seit gestern, kritisch&nbsp;",
            ">Seit gestern&nbsp;",
            ">Aufgabe heute</a>",
            ">Heute&nbsp;",
            ">Später&nbsp;",
            ">Aufgabe wartet</a>",
            ">Aufgabe ohne Datum</a>",
            ">Ohne Termin&nbsp;",
        )
    ]
    assert order == sorted(order)
    # Art mit Symbol und Wort.
    assert page.count('<span class="kind kind-tasks"><svg') == 4
    assert page.count('<span class="kind kind-tickets"><svg') == 6
    assert page.count("</svg>Aufgabe</span>") == 4
    assert page.count("</svg>Ticket</span>") == 6
    # Aufgaben: Link zur Aufgabe und das Formular für den Status wie in der Aufgabenliste.
    for number in tasks.values():
        assert f'<a href="/tasks/{number}">' in page
        assert f'<form method="post" action="/tasks/{number}/status" class="mini-form">' in page
    assert page.count('class="mini-form"') == 4
    assert '<td data-label="Priorität"><span class="pill prio">hoch</span></td>' in page
    assert '<td data-label="Mandant">FIRMA</td>' in page
    assert "wartet auf: Freigabe" in page
    assert "<strong>überfällig</strong> seit " in page
    # Tickets: Link nach Azure DevOps im neuen Tab, echter Status, Marken; der Rest ist „—“.
    assert (
        f'<a href="{BASE}/Projekt%20A/_workitems/edit/22/" target="_blank"'
        ' rel="noopener noreferrer" title="In Azure DevOps öffnen">'
        'Seit gestern, kritisch&nbsp;<span aria-hidden="true">↗</span>'
        '<span class="visually-hidden"> (öffnet in neuem Tab)</span></a>'
    ) in page
    assert '<td data-label="Status">Aktiv</td>' in page
    assert '<td data-label="Priorität">Kritisch</td>' in page
    assert page.count('<td data-label="Fortschritt">—</td>') == 6
    assert page.count("<strong>überfällig</strong> seit 1 Tag (") == 2
    assert page.count('class="pill stale"') == 2
    assert page.index("</table>") < page.index("Tickets: Stand ")
    assert len(due_portal.record.queries) == 1


def test_both_as_board_puts_tickets_into_the_task_lanes(due_portal: Portal) -> None:
    world = due_portal.world
    today = datetime.now(world.settings.display_timezone).date()
    due_portal.record.items = dated_items(today)
    tasks = add_dated_tasks(world, today)
    give_token(world, "anna")
    token = as_user(due_portal.client, "anna")
    choose(due_portal, token, "beides", back="/tasks/?view=kanban")
    page = due_portal.client.get("/tasks/?view=kanban").text
    assert '<h1>Meine Aufgaben und Tickets <span class="muted">(10)</span></h1>' in page
    assert "own-board" not in page
    assert page.count('<section class="lane"') == 4
    # „Neu“ steht in „Offen“, alles andere Offene in „In Arbeit“ (Vorgabe); nie in „Erledigt“.
    expected = {
        "offen": ([tasks["late"], tasks["none"]], [26, 21]),
        "in_arbeit": ([tasks["today"]], [22, 23, 24, 25]),
        "wartet": ([tasks["waits"]], []),
        "erledigt": ([], []),
    }
    for status, (own_tasks, own_tickets) in expected.items():
        part = lane(page, status)
        # Der Zähler der Spalte zählt beide Arten.
        assert f"<span data-count>{len(own_tasks) + len(own_tickets)}</span>" in part, status
        assert part.count('<article class="task-card') == len(own_tasks) + len(own_tickets)
        for number in own_tasks:
            assert f'data-task="{number}"' in part, status
        places = [part.index(f'<span class="task-no">#{number}</span>') for number in own_tickets]
        assert places == sorted(places)
        assert part.count('data-kind="ticket"') == len(own_tickets)
        assert ("empty-lane" in part) == (status == "erledigt")
    # Karten von Tickets: Wort und Symbol, echter Status, Link nach Azure DevOps; nicht ziehbar.
    start = page.index('<article class="task-card ticket-card')
    card = page[start : page.index("</article>", start)]
    assert 'data-kind="ticket"' in card
    for absent in ("data-task", "data-movable", "data-status", "card-change", "<form"):
        assert absent not in card
    assert '<span class="kind kind-tickets"><svg' in card
    assert "</svg>Ticket</span><span>Status: Neu</span>" in card
    assert 'target="_blank" rel="noopener noreferrer"' in card
    assert page.count("</svg>Ticket</span>") == 6
    assert "<span>Status: Aktiv</span>" in page
    assert "<span>Status: —</span>" in page
    assert page.count('class="pill stale"') == 2
    # Aufgaben lassen sich weiter ziehen (board.js), Tickets nennt der Hinweis ausdrücklich.
    assert page.count("data-movable") == 4
    assert "data-board" in page
    assert "board.js" in page
    assert "Tickets lassen sich hier nicht verschieben." in page
    assert "Karten von Aufgaben lassen sich mit der Maus" in page
    assert len(due_portal.record.queries) == 1


def test_ticket_lanes_follow_the_setting(tmp_path: Path) -> None:
    devops = Devops()
    devops.record.fields.add(DUE)
    env = {
        **devops_env(tmp_path),
        "AZDO_FIELD_DUE_DATE": DUE,
        "TASKS_TICKET_STATES": "wartet=Wartet\nAKTIV=offen",
    }
    for portal in open_portal(env, devops):
        world = portal.world
        today = datetime.now(world.settings.display_timezone).date()
        portal.record.items = dated_items(today)
        give_token(world, "anna")
        token = as_user(portal.client, "anna")
        choose(portal, token, "beides")
        page = portal.client.get("/tasks/?view=kanban").text
        # Die eigene Liste ersetzt die Vorgabe: „Neu“ steht nicht mehr darin.
        for status, numbers in (
            ("offen", [22, 23]),
            ("in_arbeit", [26, 21, 25]),
            ("wartet", [24]),
            ("erledigt", []),
        ):
            part = lane(page, status)
            assert f"<span data-count>{len(numbers)}</span>" in part, status
            for number in numbers:
                assert f'<span class="task-no">#{number}</span>' in part, status


def test_ticket_states_setting_is_checked_and_never_reaches_done() -> None:
    assert parse_ticket_states(None) == DEFAULT_TICKET_STATES
    assert parse_ticket_states("  ") == DEFAULT_TICKET_STATES
    assert parse_ticket_states("Neu=Offen, In Prüfung = in arbeit\nOn Hold=WARTET,x=in_arbeit") == (
        ("Neu", "offen"),
        ("In Prüfung", "in_arbeit"),
        ("On Hold", "wartet"),
        ("x", "in_arbeit"),
    )
    for bad in ("Neu", "=Offen", "Neu=Fertig", "Neu=Erledigt", "Neu=Offen,neu=Wartet"):
        with pytest.raises(ConfigError, match="TASKS_TICKET_STATES"):
            parse_ticket_states(bad)
    with pytest.raises(ConfigError, match="nie in die Spalte „Erledigt“"):
        parse_ticket_states("Closed=erledigt")
    # Die Spalten sind die Status der Aufgaben ohne „Erledigt“.
    assert {key: STATUS_TITLES[key] for key in STATUS_TITLES if key != STATUS_DONE} == TICKET_LANES
    assert TICKET_LANE_DEFAULT == STATUS_WORKING
    # Die Vorgabe der Verwaltung ist dieselbe wie die des Programms.
    definition = next(d for d in DEFINITIONS if d.key == "TASKS_TICKET_STATES")
    assert parse_ticket_states(definition.default) == DEFAULT_TICKET_STATES
    assert (definition.app, definition.kind, definition.gui_only) == ("tasks", "list", True)
    # Zuordnung: Groß- und Kleinschreibung egal, Unbekanntes nach „In Arbeit“, nie „Erledigt“.
    states = (*DEFAULT_TICKET_STATES, ("Fertig", STATUS_DONE))
    assert ticket_lane("neu", states) == "offen"
    assert ticket_lane(" To  Do ", states) == "offen"
    assert ticket_lane("Aktiv", states) == "in_arbeit"
    assert ticket_lane("", states) == "in_arbeit"
    assert ticket_lane("Fertig", states) == "in_arbeit"


def test_reader_sorts_by_due_then_priority_then_last_change(due_bench: Bench) -> None:
    due_bench.accounts.set(due_bench.user, OWN)
    due_bench.record.items = [
        item(31, "a", changed=1, due="2026-12-10T08:00:00Z"),
        item(32, "b", priority="Kritisch", changed=9, due="2026-12-10T08:00:00Z"),
        item(33, "c", changed=2, due="2026-12-05T08:00:00Z"),
        item(34, "d", priority="Kritisch", changed=1),
        item(35, "e", changed=0, due="2026-12-10T08:00:00Z"),
        item(36, "f", priority=None, changed=3, due="2026-12-10T23:30:00Z"),
    ]
    result = due_bench.reader(due_bench.user)
    assert [ticket.id for ticket in result.tickets] == [33, 32, 35, 31, 36, 34]
    assert result.no_due == ""
    found = {ticket.id: ticket for ticket in result.tickets}
    assert found[33].due == date(2026, 12, 5)
    assert found[34].due is None
    # Der Tag gilt in der Zeitzone der Anzeige (Europe/Berlin): 23:30 UTC ist der nächste Tag.
    assert found[36].due == date(2026, 12, 11)
    assert found[33].changed_on == date(2026, 11, 29)
    # Fristen der Ticket-Übersicht: Kritisch=3, Normal=14, sonst die Standardfrist.
    assert (found[34].stale_after, found[33].stale_after, found[36].stale_after) == (3, 14, 30)
    assert found[34].stale(date(2026, 12, 3))
    assert not found[34].stale(date(2026, 12, 2))
    assert found[34].days_inactive(date(2026, 12, 3)) == 3
    assert DUE in due_bench.record.batches[0][2]
    assert len(due_bench.record.field_calls) == 1


def test_reader_says_when_no_due_field_is_set(bench: Bench) -> None:
    bench.accounts.set(bench.user, OWN)
    plain = bench.reader(bench.user)
    assert plain.no_due == OWN_DUE_UNSET
    assert all(ticket.due is None for ticket in plain.tickets)


def test_reader_says_when_the_due_field_does_not_exist(due_bench: Bench) -> None:
    due_bench.accounts.set(due_bench.user, OWN)
    due_bench.record.fields.discard(DUE)
    due_bench.record.items = [item(41, "a", due="2026-12-10T08:00:00Z")]
    unknown = due_bench.reader(due_bench.user)
    assert unknown.no_due == OWN_DUE_UNKNOWN
    assert unknown.tickets[0].due is None
    assert DUE not in due_bench.record.batches[0][2]


def test_the_shown_ones_are_the_first_after_the_new_order(due_bench: Bench) -> None:
    due_bench.accounts.set(due_bench.user, OWN)
    items = [item(1000 + n, f"T{n}", changed=n) for n in range(SHOWN + 5)]
    # Das am längsten unveränderte Ticket stünde ohne Datum am Ende; fällig ist es zuerst.
    items[-1] = item(1000 + SHOWN + 4, "fällig", changed=SHOWN + 4, due="2026-12-02T08:00:00Z")
    due_bench.record.items = items
    result = due_bench.reader(due_bench.user)
    assert len(result.tickets) == SHOWN
    assert result.total == SHOWN + 5
    assert result.tickets[0].id == 1000 + SHOWN + 4
    assert [ticket.id for ticket in result.tickets[1:4]] == [1000, 1001, 1002]


def test_own_view_uses_the_bounds_of_the_task_groups() -> None:
    today = date(2026, 12, 16)  # Mittwoch

    def ticket(number: int, due: date | None, state: str = "Aktiv", **more: object) -> OwnTicket:
        return OwnTicket(  # type: ignore[arg-type]
            number, f"T{number}", state, "", "https://devops.example.test/x", due, **more
        )

    tickets = (
        ticket(1, date(2026, 12, 15), changed_on=date(2026, 12, 13), stale_after=3),
        ticket(2, today, "Neu", changed_on=date(2026, 12, 13), stale_after=4),
        ticket(3, date(2026, 12, 20)),  # Sonntag: noch diese Woche
        ticket(4, date(2026, 12, 21), "Neu"),  # Montag: später
        ticket(5, None, ""),
    )
    view = own_view(OwnTickets(tickets=tickets, total=5), today)
    assert [row.ticket.id for row in view.rows] == [1, 2, 3, 4, 5]
    assert [
        (group.key, group.title, [row.ticket.id for row in group.rows]) for group in view.groups
    ] == [
        ("overdue", "Überfällig", [1]),
        ("today", "Heute", [2]),
        ("week", "Diese Woche", [3]),
        ("later", "Später", [4]),
        ("none", "Ohne Datum", [5]),
    ]
    first, second = view.groups[0].rows[0], view.groups[1].rows[0]
    assert (first.days_overdue, first.stale, first.days_inactive) == (1, True, 3)
    assert (second.days_overdue, second.stale, second.days_inactive) == (0, False, 3)
    # Ohne bekannte letzte Änderung gilt nichts als liegengeblieben.
    assert not view.groups[2].rows[0].stale
    assert [(lane.title, [row.ticket.id for row in lane.rows]) for lane in view.lanes] == [
        ("Aktiv", [1, 3]),
        ("Neu", [2, 4]),
        ("Ohne Status", [5]),
    ]
    # Leere Gruppen fehlen; ohne Tickets (nicht gefragt oder Fehler) ist alles leer.
    only = own_view(OwnTickets(tickets=tickets[4:], total=1), today)
    assert [group.key for group in only.groups] == ["none"]
    for nothing in (None, OwnTickets(problem=OWN_FAILED)):
        empty = own_view(nothing, today)
        assert (empty.rows, empty.groups, empty.lanes) == ([], [], [])
    # Auf dem Board der Aufgaben: nach der Zuordnung, in der Reihenfolge des Lesers.
    columns = ticket_columns(view.rows, DEFAULT_TICKET_STATES)
    assert {status: [row.ticket.id for row in rows] for status, rows in columns.items()} == {
        "offen": [2, 4],
        "in_arbeit": [1, 3, 5],
        "wartet": [],
        "erledigt": [],
    }
    # Gemischte Liste nur aus Tickets: dieselben Gruppen.
    assert [
        (group.key, [entry.row.ticket.id for entry in group.entries if entry.row])
        for group in mixed_groups([], view.rows, today)
    ] == [("overdue", [1]), ("today", [2]), ("week", [3]), ("later", [4]), ("none", [5])]


# --- Migration ----------------------------------------------------------------------------------


def test_migration_126_turns_the_switch_into_the_choice(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:125]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 125")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', '2026-12-01T00:00:00Z'),"
            " ('bert', 'x', 'viewer', '2026-12-01T00:00:00Z'),"
            " ('carla', 'x', 'user', '2026-12-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO task_notify_prefs (user_id, daily, assign, updated_at)"
            " VALUES (1, 0, 1, '2026-12-01T00:00:00Z')"
        )
        # Stand 125: der Haken, bei anna gesetzt, bei bert wieder entfernt, carla ohne Zeile.
        conn.execute(
            "INSERT INTO task_user_options (user_id, own_tickets, updated_at)"
            " VALUES (1, 1, '2026-12-01T00:00:00Z'), (2, 0, '2026-12-02T00:00:00Z')"
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == latest_schema_version() >= 126
    options = OptionStore(database)
    # Wer den Haken hatte, sieht beides; alle anderen die Aufgaben.
    assert options.content(1) == CONTENT_BOTH
    assert options.content(2) == CONTENT_TASKS
    assert options.content(3) == CONTENT_TASKS
    with closing(sqlite3.connect(path)) as conn, conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(task_user_options)")]
        assert columns == ["user_id", "updated_at", "mine_content"]
        assert conn.execute(
            "SELECT user_id, updated_at FROM task_user_options ORDER BY user_id"
        ).fetchall() == [(1, "2026-12-01T00:00:00Z"), (2, "2026-12-02T00:00:00Z")]
        assert conn.execute("SELECT username FROM users ORDER BY id").fetchall() == [
            ("anna",),
            ("bert",),
            ("carla",),
        ]
        assert conn.execute("SELECT user_id, daily FROM task_notify_prefs").fetchall() == [(1, 0)]
    # Setzen liefert die bisherige Wahl; eine Zeile entsteht bei Bedarf.
    assert options.set_content(3, CONTENT_TICKETS) == CONTENT_TASKS
    assert options.set_content(3, CONTENT_BOTH) == CONTENT_TICKETS
    assert options.set_content(1, CONTENT_TASKS) == CONTENT_BOTH
    assert (options.content(1), options.content(3)) == (CONTENT_TASKS, CONTENT_BOTH)
    assert list(CONTENTS) == [CONTENT_TASKS, CONTENT_TICKETS, CONTENT_BOTH]
    with pytest.raises(ValueError, match="Wahl"):
        options.set_content(1, "tafel")
    with closing(sqlite3.connect(path)) as conn, conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE task_user_options SET mine_content = 'tafel'")
    # Mit dem Benutzer verschwindet seine Einstellung.
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM users WHERE id = 3")
        assert conn.execute("SELECT user_id FROM task_user_options ORDER BY 1").fetchall() == [
            (1,),
            (2,),
        ]
        # Ein zweiter Lauf von 125 und 126 (Tests anderer Migrationen spielen sie erneut ab)
        # braucht die Tabelle im Stand davor: Sie muss dafür weg.
        conn.execute("DROP TABLE task_user_options")
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 124")
    Database(path).migrate()
    assert options.content(1) == CONTENT_TASKS


def test_writing_never_falls_back_when_the_token_goes_between_two_looks(
    portal: Portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seit 4.10.0: „Token entfernen“ in einem zweiten Fenster, während ein Ticket entsteht. Der
    Client zum Schreiben liest die Ablage einmal und verlangt das eigene Token, statt nach einem
    ersten Blick („vorhanden“) beim zweiten den gemeinsamen Client zu liefern."""
    world = portal.world
    store = accounts(world.settings)
    shared = object()
    # Der erste Blick sah noch ein Token; in der Tabelle steht keines mehr.
    monkeypatch.setattr(DevopsAccounts, "has", lambda self, user_id: True)
    with pytest.raises(OwnTokenRequired):
        store.own_client(world.ids["anna"], shared)
    # Zum Lesen bleibt es beim gemeinsamen Client.
    assert store.client_for(world.ids["anna"], shared) is shared
    give_token(world, "anna")
    # Ein nachgebauter Client ohne ``with_pat`` gilt weiter, sobald ein Token hinterlegt ist.
    assert store.own_client(world.ids["anna"], shared) is shared

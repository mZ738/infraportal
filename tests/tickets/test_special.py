"""Seit 4.2.0: eigenes Zugriffstoken je Benutzer und die Spezialfunktionen der Tickets."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.integrations.azuredevops.client import (
    AzureDevOpsClient,
    AzureDevOpsError,
    WorkItemDraft,
)
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.suggestions import SuggestionStore
from infraportal.tickets.importfields import suggest_type, unknown_types
from infraportal.tickets.importfile import MAX_ITEMS, ImportFileError, read_import, type_counts
from infraportal.tickets.imports import ACTION_CREATED, INTERRUPTED, ImportRepository
from infraportal.web import create_app

from ..conftest import OWN_ACCOUNT, FakeDevops, base_env, csrf_from, login
from .test_tickets import BASE, ITEMS, OTHER, as_user, item, task

OWN = "a1" * 26
TASK_FIELDS = (
    "System.Title",
    "System.Description",
    "System.AssignedTo",
    "Custom.Faellig",
    "Custom.Mandant",
    "Microsoft.VSTS.Common.Priority",
)
STORY = "Microsoft.VSTS.Scheduling.StoryPoints"


def story_item() -> dict:
    story = item(111, "User Story", "Zertifikate tauschen", tags="Mandant A; intern")
    story["fields"] |= {
        "System.Description": "<div>Alle <b>Server</b></div>",
        "Custom.Faellig": "2027-01-31T00:00:00Z",
        "Custom.Mandant": "Mandant A",
        STORY: 5.0,
        "Microsoft.VSTS.Common.Priority": 2,
    }
    return story


@dataclass
class World:
    """Azure DevOps mit Gedächtnis: Angelegtes hängt danach unter seinem Elternteil."""

    items: dict[int, dict] = field(default_factory=lambda: {**ITEMS, 111: story_item()})
    drafts: list[WorkItemDraft] = field(default_factory=list)
    used: list[str] = field(default_factory=list)
    validated: list[WorkItemDraft] = field(default_factory=list)
    fields: tuple[str, ...] = TASK_FIELDS
    details: dict[str, list[dict]] = field(default_factory=dict)
    types: tuple[str, ...] = ("Epic", "Feature", "User Story", "Task")
    """Arbeitselementtypen des Projekts."""
    """Ausführliche Felder je Typ, zusätzlich zu ``fields``."""
    fail_at: int = 0
    """Beim wievielten Anlegen der Fehler kommt; 0 = nie."""
    fail_after_create: bool = False
    refuse: str = ""
    gate: threading.Event | None = None


@dataclass
class Azure:
    world: World = field(default_factory=World)
    pat: str = "shared"

    def with_pat(self, pat: str) -> Azure:
        return replace(self, pat=pat)

    def field_names(self) -> frozenset[str]:
        if self.pat == "b" * 52:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 401")
        return frozenset(self.world.fields)

    def current_account(self) -> str:
        return OWN_ACCOUNT if self.pat != "shared" else ""

    def work_items(self, ids: list[int]) -> list[dict[str, object]]:
        return [self.world.items[number] for number in ids if number in self.world.items]

    def work_item_types(self, project: str) -> list[str]:
        return list(self.world.types)

    def type_fields(self, project: str, work_item_type: str) -> list[dict[str, object]]:
        if work_item_type == "Unbekannt":
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 404")
        plain = [{"name": name, "referenceName": name} for name in self.world.fields]
        return plain + self.world.details.get(work_item_type, [])

    def validate(self, draft: WorkItemDraft) -> None:
        world = self.world
        if world.refuse and draft.work_item_type == world.refuse:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 400: Feld fehlt")
        world.validated.append(draft)

    def create(self, draft: WorkItemDraft) -> int:
        world = self.world
        if world.refuse and draft.work_item_type == world.refuse:
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 400: Feld fehlt")
        if world.gate is not None:
            assert world.gate.wait(10)
        failing = world.fail_at and len(world.drafts) + 1 == world.fail_at
        if failing and not world.fail_after_create:
            world.fail_at = 0
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 500")
        world.drafts.append(draft)
        world.used.append(self.pat)
        number = 5000 + len(world.drafts)
        world.items[number] = item(number, draft.work_item_type or "Aufgabe", draft.title)
        assert draft.parent_id is not None
        parent = json.loads(json.dumps(world.items[draft.parent_id]))
        parent["relations"].append(
            {
                "rel": "System.LinkTypes.Hierarchy-Forward",
                "url": f"{BASE}/_apis/wit/workItems/{number}",
            }
        )
        world.items[draft.parent_id] = parent
        if failing:
            world.fail_at = 0
            raise AzureDevOpsError("Verbindung abgebrochen")
        return number


@pytest.fixture
def azure() -> Azure:
    return Azure()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            **base_env(tmp_path),
            "AZDO_URL": BASE,
            "AZDO_PAT": "p" * 52,
            "AZDO_FIELD_DUE_DATE": "Custom.Faellig",
            "AZDO_FIELD_TENANT": "Custom.Mandant",
            "TICKETS_EPICS": "100",
        }
    )


@pytest.fixture
def client(settings: Settings, azure: Azure):
    database = Database(settings.database_path)
    database.migrate()
    SuggestionStore(database, settings.enabled_apps).add("tenants", ["Mandant A", "Mandant B"])
    app = create_app(settings, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def structure() -> dict:
    return {
        "formatVersion": 1,
        "parent": {"id": 100, "type": "Epic", "title": "Betrieb 2026"},
        "items": [
            {
                "type": "Feature",
                "title": "Feature 1",
                "description": "Zeile 1\n<b>roh</b>",
                "children": [
                    {
                        "type": "User Story",
                        "title": "Story 1",
                        "children": [
                            {"type": "Task", "title": "Aufgabe 1"},
                            {"type": "Task", "title": "Aufgabe 2"},
                        ],
                    }
                ],
            },
            {"type": "Feature", "title": "Feature 2"},
        ],
    }


def upload(client: TestClient, token: str, data: object, name: str = "plan.json"):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return client.post(
        "/tickets/special/import",
        data={"csrf_token": token},
        files={"file": (name, raw, "application/json")},
        follow_redirects=False,
    )


def finished(client: TestClient, url: str) -> str:
    for _ in range(200):
        page = client.get(url).text
        if 'http-equiv="refresh"' not in page:
            return page
        time.sleep(0.02)
    raise AssertionError("Import endet nicht")


# --- Eigenes Zugriffstoken ----------------------------------------------------------------------


def test_own_token_is_encrypted_and_required_for_tickets(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    page = client.get("/tickets/").text
    assert "Kein eigenes Zugriffstoken" in page
    assert 'href="/account#devops"' in page
    # Ohne eigenes Token entsteht nichts, auch nicht über das gemeinsame.
    refused = client.post("/tickets/create", data=task(token))
    assert refused.status_code == 403
    assert "Nichts angelegt. Dafür brauchst du ein eigenes Zugriffstoken" in refused.text
    assert azure.world.used == []
    # Wo man anlegt, sperrt ein Pop-up die Seite (static/gate.js); beim Lesen ist es ein Hinweis.
    for path in ("/tickets/", "/tickets/special"):
        blocked = client.get(path).text
        assert blocked.count("data-target-gate>") == 1, path
        assert "/-/static/gate.js" in blocked, path
        assert '<a class="button" href="/tickets/orders">Angelegte Tickets ansehen</a>' in blocked
    assert refused.text.count("data-target-gate>") == 1
    reading = client.get("/tickets/orders")
    assert reading.status_code == 200  # Lesen geht ohne Token
    assert "Kein eigenes Zugriffstoken" in reading.text
    assert "data-target-gate" not in reading.text

    answer = client.post("/account/devops", data={"csrf_token": token, "pat": f" {OWN} "})
    assert answer.status_code == 200
    assert OWN not in answer.text
    assert "Kein eigenes Zugriffstoken" not in client.get("/tickets/").text
    with Database(settings.database_path).connect() as conn:
        stored = conn.execute("SELECT secret FROM user_devops_tokens").fetchone()["secret"]
        log = [tuple(row) for row in conn.execute("SELECT * FROM audit_log")]
    assert OWN not in stored
    assert OWN not in str(log)

    assert client.post("/tickets/create", data=task(token, title="Zweite")).status_code == 200
    assert azure.world.used == [OWN]
    # Wer sein Token entfernt, legt nichts mehr an; es springt kein gemeinsames ein.
    client.post("/account/devops", data={"csrf_token": token, "remove": "1"})
    assert client.post("/tickets/create", data=task(token, title="Dritte")).status_code == 403
    assert azure.world.used == [OWN]


def test_without_an_own_token_the_script_gets_the_refusal_as_json(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    answer = client.post("/tickets/create", data=task(token), headers={"X-Portal-Fetch": "1"})
    assert answer.status_code == 403
    assert "eigenes Zugriffstoken" in answer.json()["error"]
    assert azure.world.drafts == []


def test_special_functions_read_without_an_own_token_but_create_nothing(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    assert "Kein eigenes Zugriffstoken" in client.get("/tickets/special").text
    # 403 wie im Formular (bis 4.11.0 hier und beim Import 400).
    story = client.post("/tickets/special/story", data={"csrf_token": token, "story": "111"})
    assert story.status_code == 403
    assert "Nichts angelegt. Dafür brauchst du ein eigenes Zugriffstoken" in story.text

    # Die Vorschau eines Imports liest; das geht mit dem gemeinsamen Token.
    url = upload(client, token, structure()).headers["location"].partition("?")[0]
    assert "Feature 1" in client.get(url).text
    start = client.post(
        f"{url}/start", data={"csrf_token": token, "tenants": ["Mandant B"], "due": "31.01.2027"}
    )
    assert start.status_code == 403
    assert "Nichts angelegt. Dafür brauchst du ein eigenes Zugriffstoken" in start.text
    assert azure.world.drafts == azure.world.validated == []
    assert azure.world.used == []


@pytest.mark.parametrize(
    ("pat", "message"), [("b" * 52, "devops_rejected"), ("mit-Strich", "devops_invalid")]
)
def test_refused_token_is_not_stored(
    client: TestClient, settings: Settings, pat: str, message: str
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER, pat=False)
    answer = client.post(
        "/account/devops", data={"csrf_token": token, "pat": pat}, follow_redirects=False
    )
    assert answer.headers["location"] == f"/account?msg={message}#devops"
    with Database(settings.database_path).connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_devops_tokens").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["secret = 'kaputt'", "url = 'https://alt.example.test'"])
def test_unusable_token_does_not_fall_back(
    client: TestClient, settings: Settings, azure: Azure, change: str
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    client.post("/account/devops", data={"csrf_token": token, "pat": OWN})
    with Database(settings.database_path).transaction() as conn:
        conn.execute(f"UPDATE user_devops_tokens SET {change}")  # noqa: S608
    answer = client.post("/tickets/create", data=task(token))
    assert "neu eintragen" in answer.text
    assert azure.world.drafts == []


def test_viewer_sees_neither_notice_nor_button(client: TestClient, settings: Settings) -> None:
    token = as_user(client, settings, "gast", ROLE_VIEWER, pat=False)
    page = client.get("/tickets/").text
    assert "Kein eigenes Zugriffstoken" not in page
    assert "Spezialfunktionen" not in page
    assert client.get("/tickets/special").status_code == 403
    answer = client.post("/tickets/special/story", data={"csrf_token": token, "story": "111"})
    assert answer.status_code == 403


def test_client_sends_the_own_token(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    shared = AzureDevOpsClient(AzureDevOpsConfig(url=url, pat="p" * 52))
    draft = WorkItemDraft(
        project="Alpha",
        title="Titel",
        description_html="",
        parent_id=1,
        extra_fields=(("Custom.Punkte", 5),),
        known_fields=frozenset({"system.title", "custom.punkte"}),
    )
    shared.create(draft)
    shared.with_pat(OWN).create(draft)
    first, second = (headers["Authorization"] for _, headers, _ in handler.received)
    assert first != second
    document = {entry["path"]: entry["value"] for entry in json.loads(handler.received[1][2])}
    assert document["/fields/Custom.Punkte"] == 5
    handler.status = 401
    with pytest.raises(AzureDevOpsError, match="Konto"):
        shared.with_pat(OWN).create(draft)


# --- Aufgaben zu einer User Story ---------------------------------------------------------------


def story_client(settings: Settings, azure: Azure, *names: str) -> TestClient:
    """Das Portal mit eigener Liste der Aufgaben zur User Story."""
    changed = replace(settings, tickets=replace(settings.tickets, story_tasks=names))
    database = Database(settings.database_path)
    database.migrate()
    SuggestionStore(database, settings.enabled_apps).add("tenants", ["Mandant A", "Mandant B"])
    app = create_app(changed, start_scheduler=False, work_items=azure)
    return TestClient(app, base_url="https://portal.example.test")


def test_story_gets_the_default_tasks(client: TestClient, settings: Settings, azure: Azure) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    page = client.get("/tickets/special").text
    assert "<h2>Aufgaben zur User Story anlegen</h2>" in page
    assert ">Aufgaben zur User Story anlegen</button>" in page
    assert "diese Aufgaben an: „Umsetzung: …“ und „Test: …“. Beschreibung" in page
    data = {"csrf_token": token, "story": "#111"}
    answer = client.post("/tickets/special/story", data=data)
    assert answer.status_code == 200
    drafts = azure.world.drafts
    assert [draft.title for draft in drafts] == [
        "Umsetzung: Zertifikate tauschen",
        "Test: Zertifikate tauschen",
    ]
    for draft in drafts:
        assert draft.parent_id == 111
        assert draft.description_html == "<div>Alle <b>Server</b></div>"
        assert draft.assigned_to == "FIRMA\\erika"
        assert draft.tags == ("Mandant A",)
        assert dict(draft.extra_fields) == {
            "Custom.Faellig": "2027-01-31T00:00:00Z",
            "Custom.Mandant": "Mandant A",
            "Microsoft.VSTS.Common.Priority": 2,
        }
        assert draft.iteration_path == "Alpha\\2026\\Sprint 24"
    assert "2 Aufgaben unter #111 angelegt" in answer.text
    assert "das Feld nicht kennt: Story Points." in answer.text

    again = client.post("/tickets/special/story", data=data)
    assert len(azure.world.drafts) == 2
    assert "2 der 2 Aufgaben gab es schon" in again.text


def test_story_gets_the_tasks_from_the_settings(settings: Settings, azure: Azure) -> None:
    names = ("Planung", "Bau <A>", "Abnahme/Übergabe", "Schulung")
    with story_client(settings, azure, *names) as client:
        token = as_user(client, settings, "erika", ROLE_USER)
        page = client.get("/tickets/special").text
        assert "„Planung: …“, „Bau &lt;A&gt;: …“, „Abnahme/Übergabe: …“ und „Schulung: …“." in page
        data = {"csrf_token": token, "story": "111"}
        azure.world.fail_at = 3
        broken = client.post("/tickets/special/story", data=data)
        assert "Angelegt: 2 von 4 Aufgaben, dann kam ein Fehler" in broken.text
        answer = client.post("/tickets/special/story", data=data)
        assert "der 4 Aufgaben gab es schon" in answer.text
    assert {draft.title for draft in azure.world.drafts} == {
        f"{name}: Zertifikate tauschen" for name in names
    }


def test_story_with_ten_tasks_lists_all_and_with_one_speaks_of_one(
    settings: Settings, azure: Azure
) -> None:
    data = {"story": "111"}
    with story_client(settings, azure, *(f"Schritt {n}" for n in range(10))) as client:
        data["csrf_token"] = as_user(client, settings, "erika", ROLE_USER)
        answer = client.post("/tickets/special/story", data=data)
        assert "10 Aufgaben unter #111 angelegt" in answer.text
        assert "Schritt 9: Zertifikate tauschen" in answer.text
    with story_client(settings, azure, "Schritt 1") as client:
        assert login(client, "erika", OTHER).status_code == 303
        data["csrf_token"] = csrf_from(client.get("/account").text)
        assert "diese Aufgabe an: „Schritt 1: …“." in client.get("/tickets/special").text
        again = client.post("/tickets/special/story", data=data)
        assert "Die Aufgabe gab es schon; daran" in again.text


def test_the_name_of_a_task_stays_whole_in_a_long_title(settings: Settings, azure: Azure) -> None:
    azure.world.items[111]["fields"]["System.Title"] = "x" * 255
    names = ("a" * 60, "b" * 60)
    with story_client(settings, azure, *names) as client:
        token = as_user(client, settings, "erika", ROLE_USER)
        client.post("/tickets/special/story", data={"csrf_token": token, "story": "111"})
    titles = [draft.title for draft in azure.world.drafts]
    assert [len(title) for title in titles] == [255, 255]
    assert [title.partition(": ")[0] for title in titles] == list(names)


def test_story_points_are_copied_where_the_type_knows_them(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    azure.world.fields = (*TASK_FIELDS, STORY)
    token = as_user(client, settings, "erika", ROLE_USER)
    answer = client.post("/tickets/special/story", data={"csrf_token": token, "story": "111"})
    assert dict(azure.world.drafts[0].extra_fields)[STORY] == 5.0
    assert "das Feld nicht kennt" not in answer.text


def test_story_resumes_after_an_error(client: TestClient, settings: Settings, azure: Azure) -> None:
    azure.world.fail_at = 2
    token = as_user(client, settings, "erika", ROLE_USER)
    data = {"csrf_token": token, "story": "111"}
    answer = client.post("/tickets/special/story", data=data)
    assert answer.status_code == 502
    assert "Angelegt: 1 von 2 Aufgaben, dann kam ein Fehler" in answer.text
    assert client.post("/tickets/special/story", data=data).status_code == 200
    assert len({draft.title for draft in azure.world.drafts}) == len(azure.world.drafts) == 2


@pytest.mark.parametrize(
    ("number", "message"),
    [("", "Nummer der User Story angeben"), ("99999", "gibt es nicht"), ("110", "erwartet ist")],
)
def test_story_is_checked(
    client: TestClient, settings: Settings, azure: Azure, number: str, message: str
) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    answer = client.post("/tickets/special/story", data={"csrf_token": token, "story": number})
    assert answer.status_code == 400
    assert message in answer.text
    assert azure.world.drafts == []


# --- Datei --------------------------------------------------------------------------------------


def test_file_is_read_in_order() -> None:
    source = read_import(json.dumps({**structure(), "note": "x"}).encode("utf-8-sig"))
    assert source.parent_id == 100
    assert [(entry.title, entry.parent, entry.depth) for entry in source.entries] == [
        ("Feature 1", None, 0),
        ("Story 1", 0, 1),
        ("Aufgabe 1", 1, 2),
        ("Aufgabe 2", 1, 2),
        ("Feature 2", None, 0),
    ]
    assert source.ignored == ("note",)
    assert type_counts([entry.type for entry in source.entries]) == [
        ("Feature", 2),
        ("User Story", 1),
        ("Task", 2),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        b"{",
        b"[]",
        b"\xff\xfe\x00",
        b'{"formatVersion": 2, "parent": {"id": 1}, "items": [{"type": "Task", "title": "a"}]}',
        b'{"parent": {}, "items": [{"type": "Task", "title": "a"}]}',
        b'{"parent": {"id": 0}, "items": [{"type": "Task", "title": "a"}]}',
        b'{"parent": {"id": 1}, "items": []}',
        b'{"parent": {"id": 1}, "items": [{"type": "Task"}]}',
        b'{"parent": {"id": 1}, "items": [{"title": "a"}]}',
        b'{"parent": {"id": 1}, "items": ["a"]}',
        b'{"parent": {"id": 1}, "items": [{"type": "T", "title": "a", "children": 5}]}',
        b"[" * 100_000,
    ],
)
def test_bad_files_are_refused(raw: bytes) -> None:
    with pytest.raises(ImportFileError):
        read_import(raw)


def test_file_limits() -> None:
    many = {"parent": {"id": 1}, "items": [{"type": "T", "title": "a"}] * (MAX_ITEMS + 1)}
    with pytest.raises(ImportFileError, match="Höchstens"):
        read_import(json.dumps(many).encode())
    deep: dict = {"type": "T", "title": "a"}
    for _ in range(9):
        deep = {"type": "T", "title": "a", "children": [deep]}
    with pytest.raises(ImportFileError, match="Ebenen"):
        read_import(json.dumps({"parent": {"id": 1}, "items": [deep]}).encode())


# --- Import -------------------------------------------------------------------------------------


def test_import_creates_the_structure(client: TestClient, settings: Settings, azure: Azure) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    client.post("/account/devops", data={"csrf_token": token, "pat": OWN})
    answer = upload(client, token, {**structure(), "note": "x"})
    assert answer.status_code == 303
    url = answer.headers["location"]
    preview = client.get(url).text
    assert "Vorschau: 5 Elemente" in preview
    assert "2 × Feature, 1 × User Story, 2 × Task" in preview  # noqa: RUF001
    assert "übernimmt sie nicht: note." in preview
    assert azure.world.drafts == azure.world.validated == []
    url = url.partition("?")[0]
    client.post(
        f"{url}/start",
        data={
            "csrf_token": token,
            "tenants": ["Mandant B"],
            "assigned_to": "FIRMA\\erika",
            "due": "31.01.2027",
        },
    )
    page = finished(client, url)
    assert "Alle 5 Elemente sind angelegt." in page
    drafts = azure.world.drafts
    assert [(draft.work_item_type, draft.title, draft.parent_id) for draft in drafts] == [
        ("Feature", "Feature 1", 100),
        ("User Story", "Story 1", 5001),
        ("Task", "Aufgabe 1", 5002),
        ("Task", "Aufgabe 2", 5002),
        ("Feature", "Feature 2", 100),
    ]
    assert len(azure.world.validated) == 3
    assert set(azure.world.used) == {OWN}
    assert "&lt;b&gt;roh&lt;/b&gt;" in drafts[0].description_html
    assert {draft.tags for draft in drafts} == {("Mandant B",)}
    assert {draft.due_date.isoformat() for draft in drafts if draft.due_date} == {"2027-01-31"}

    # Elemente eines Imports haben ihren eigenen Verlauf und stehen nicht unter „Angelegt“.
    orders = client.get("/tickets/orders").text
    assert "#5001" not in orders
    assert "#5003" not in orders

    second = client.get(upload(client, token, structure()).headers["location"]).text
    assert "2 Elemente der obersten Ebene gibt es unter #100 schon" in second


@pytest.mark.parametrize("lost_answer", [False, True])
def test_import_resumes_without_duplicates(
    client: TestClient, settings: Settings, azure: Azure, lost_answer: bool
) -> None:
    azure.world.fail_at = 3
    azure.world.fail_after_create = lost_answer
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    client.post(f"{url}/start", data={"csrf_token": token})
    page = finished(client, url)
    assert "Angehalten nach 2 von 5 Elementen." in page
    assert "Fortsetzen (3 offen)" in page
    client.post(f"{url}/start", data={"csrf_token": token})
    assert "Alle 5 Elemente sind angelegt." in finished(client, url)
    assert len({draft.title for draft in azure.world.drafts}) == len(azure.world.drafts) == 5


def test_import_can_be_stopped(client: TestClient, settings: Settings, azure: Azure) -> None:
    azure.world.gate = threading.Event()
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    client.post(f"{url}/start", data={"csrf_token": token})
    assert "Anhalten" in client.get(url).text
    client.post(f"{url}/stop", data={"csrf_token": token})
    assert "wird angehalten" in client.get(url).text
    azure.world.gate.set()
    page = finished(client, url)
    assert "Angehalten nach 1 von 5 Elementen. Auf Wunsch angehalten." in page
    assert len(azure.world.drafts) == 1


def test_refused_type_creates_nothing(client: TestClient, settings: Settings, azure: Azure) -> None:
    azure.world.refuse = "Task"
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    answer = client.post(f"{url}/start", data={"csrf_token": token})
    assert answer.status_code == 502
    assert "Typ „Task“ abgelehnt" in answer.text
    assert azure.world.drafts == []
    assert "Vorschau" in client.get(url).text


def tenant(*allowed: str, reference: str = "Custom.Kunde", **more: object) -> dict:
    return {
        "name": "Mandant",
        "referenceName": reference,
        "alwaysRequired": True,
        "allowedValues": list(allowed),
        **more,
    }


def field_keys(page: str) -> dict[str, str]:
    """Typen im Hinweis → Name des Feldes im Formular."""
    return {
        types: key
        for key, types in re.findall(
            r'<label for="field-(field-\w+)">.*?<span class="hint">für ([^<]+)</span>', page
        )
    }


@pytest.fixture
def by_name(settings: Settings, azure: Azure):
    """Ohne eingetragenes Mandantenfeld: Das Portal erkennt es am Namen."""
    changed = load_settings(
        {
            **base_env(settings.database_path.parent),
            "AZDO_URL": BASE,
            "AZDO_PAT": "p" * 52,
            "TICKETS_EPICS": "100",
        }
    )
    database = Database(changed.database_path)
    database.migrate()
    SuggestionStore(database, changed.enabled_apps).add("tenants", ["Mandant A", "Mandant B"])
    app = create_app(changed, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def test_required_field_is_asked_per_list(
    by_name: TestClient, settings: Settings, azure: Azure
) -> None:
    """Die Meldung TF401320: „Mandant“ ist Pflicht, je Typ mit eigener Liste."""
    client, world = by_name, azure.world
    world.details = {
        "Feature": [tenant("Kunde A", "Kunde B")],
        "User Story": [tenant("A (Story)", "B (Story)")],
        "Task": [tenant("Kunde A", "Kunde B", alwaysRequired=False)],
    }
    world.items[100] = json.loads(json.dumps(world.items[100]))
    world.items[100]["fields"]["Custom.Kunde"] = "kunde b"
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    page = client.get(url).text
    keys = field_keys(page)
    assert set(keys) == {"Feature, Task", "User Story"}
    assert '<option value="Kunde B" selected>' in page  # vom Epic, in der Schreibweise der Liste

    filled = {"csrf_token": token, keys["Feature, Task"]: "Kunde B"}
    missing = client.post(f"{url}/start", data=filled)
    assert missing.status_code == 400
    assert "Bitte „Mandant (User Story)“ angeben" in missing.text
    wrong = client.post(f"{url}/start", data={**filled, keys["User Story"]: "Kunde B"})
    assert wrong.status_code == 400
    assert "bitte einen Wert aus der Liste wählen" in wrong.text
    assert world.validated == []

    client.post(f"{url}/start", data={**filled, keys["User Story"]: "A (Story)"})
    page = finished(client, url)
    assert "Alle 5 Elemente sind angelegt." in page
    assert "Custom.Kunde: A (Story)" in page
    assert {(draft.work_item_type, draft.extra_fields) for draft in world.drafts} == {
        ("Feature", (("Custom.Kunde", "Kunde B"),)),
        ("User Story", (("Custom.Kunde", "A (Story)"),)),
        ("Task", (("Custom.Kunde", "Kunde B"),)),
    }


@pytest.mark.parametrize(
    ("picked", "status"), [(["Mandant A"], 303), (["Mandant A", "Mandant B"], 400), ([], 400)]
)
def test_single_tenant_fills_the_field(
    by_name: TestClient, settings: Settings, azure: Azure, picked: list[str], status: int
) -> None:
    azure.world.details = {"User Story": [tenant("MANDANT A", "MANDANT B")]}
    token = as_user(by_name, settings, "erika", ROLE_USER)
    url = upload(by_name, token, structure()).headers["location"]
    answer = by_name.post(
        f"{url}/start", data={"csrf_token": token, "tenants": picked}, follow_redirects=False
    )
    assert answer.status_code == status
    if status == 303:
        finished(by_name, url)
        story = azure.world.drafts[1]
        assert story.extra_fields == (("Custom.Kunde", "MANDANT A"),)
        assert story.tags == ("Mandant A",)


def test_other_required_fields(client: TestClient, settings: Settings, azure: Azure) -> None:
    """Systemfelder und Felder mit Vorgabe fragt die Vorschau nicht ab; die Fälligkeit hat schon
    ihr eigenes Feld."""
    azure.world.details = {
        "Task": [
            {"name": "Status", "referenceName": "System.State", "alwaysRequired": True},
            {
                "name": "Risiko",
                "referenceName": "Custom.Risiko",
                "alwaysRequired": True,
                "defaultValue": "mittel",
            },
            {"name": "Kostenstelle", "referenceName": "Custom.Kosten", "alwaysRequired": True},
            {"name": "Fällig", "referenceName": "Custom.Faellig", "alwaysRequired": True},
        ]
    }
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    page = client.get(url).text
    assert "Kostenstelle" in page
    assert "Status" not in page
    assert "Risiko" not in page
    key = field_keys(page)["Task"]
    late = client.post(f"{url}/start", data={"csrf_token": token, key: "4711"})
    assert "Azure DevOps verlangt sie an Task" in late.text
    client.post(f"{url}/start", data={"csrf_token": token, key: "4711", "due": "31.01.2027"})
    finished(client, url)
    assert azure.world.drafts[2].extra_fields == (("Custom.Kosten", "4711"),)


def test_import_input_errors(client: TestClient, settings: Settings, azure: Azure) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    assert upload(client, token, b"").status_code == 400
    assert upload(client, token, b"{").status_code == 400
    missing = upload(client, token, {**structure(), "parent": {"id": 77777}})
    assert missing.status_code == 400
    assert "#77777" in missing.text
    big = b'{"x": "' + b"a" * (2 * 1024 * 1024) + b'"}'
    assert "größer als 2 MB" in upload(client, token, big).text
    assert upload(client, "falsch", structure()).status_code == 403
    url = upload(client, token, structure()).headers["location"]
    for wrong in ({"due": "gestern"}, {"tenants": ["Fremd"]}):
        assert client.post(f"{url}/start", data={"csrf_token": token, **wrong}).status_code == 400
    assert azure.world.drafts == []
    assert client.get("/tickets/special/import/999").status_code == 404


def test_preview_belongs_to_its_owner(client: TestClient, settings: Settings, azure: Azure) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    client.post(f"{url}/start", data={"csrf_token": token})
    finished(client, url)
    draft = upload(client, token, structure()).headers["location"]
    client.cookies.clear()
    Repository(Database(settings.database_path)).create_user(
        "max", OTHER, ROLE_USER, apps=["tickets"]
    )
    assert login(client, "max", OTHER).status_code == 303
    other = csrf_from(client.get("/account").text)
    assert client.get(url).status_code == 200
    assert client.get(draft).status_code == 404
    for action in ("start", "stop", "discard"):
        assert client.post(f"{draft}/{action}", data={"csrf_token": other}).status_code == 404
    page = client.get("/tickets/special").text
    assert url in page
    assert draft not in page


def test_discard_removes_the_preview(client: TestClient, settings: Settings) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    answer = client.post(f"{url}/discard", data={"csrf_token": token}, follow_redirects=False)
    assert parse_qs(urlsplit(answer.headers["location"]).query) == {"msg": ["import_discarded"]}
    assert client.get(url).status_code == 404
    with Database(settings.database_path).connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ticket_import_items").fetchone()[0] == 0


def test_restart_stops_a_running_import(client: TestClient, settings: Settings) -> None:
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    match = re.search(r"\d+$", url)
    assert match
    number = int(match.group())
    repository = ImportRepository(Database(settings.database_path))
    assert repository.move(number, ("draft",), "running")
    repository.abandon_running()
    job = repository.get(number)
    assert job is not None
    assert (job.state, job.message) == ("stopped", INTERRUPTED)


def test_import_maps_types_the_project_does_not_know(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    """Seit 4.5.0: „Task“ aus der Datei gibt es im deutschen Projekt nicht; die Vorschau fragt,
    als was die Elemente entstehen, und schlägt den deutschen Namen vor."""
    azure.world.types = ("Epic", "Feature", "User Story", "Aufgabe", "Fehler")
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    preview = client.get(url).text
    assert "Typen in Azure DevOps" in preview
    assert '<option value="Aufgabe" selected>Aufgabe</option>' in preview
    assert "Elemente anlegen" not in preview
    refused = client.post(f"{url}/start", data={"csrf_token": token})
    assert refused.status_code == 400
    assert "Bitte zuerst die Typen zuordnen." in refused.text
    for data in ({"from": ["Bug"], "to": ["Fehler"]}, {"from": ["Task"], "to": []}):
        assert client.post(f"{url}/types", data={"csrf_token": token, **data}).status_code == 400
    wrong = client.post(f"{url}/types", data={"csrf_token": token, "from": "Task", "to": "X"})
    assert "Bitte für jeden Typ einen Typ aus dem Projekt wählen." in wrong.text
    done = client.post(
        f"{url}/types",
        data={"csrf_token": token, "from": "Task", "to": "fehler"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    preview = client.get(url).text
    assert "2 × Feature, 1 × User Story, 2 × Fehler" in preview  # noqa: RUF001
    assert "Typen in Azure DevOps" not in preview
    client.post(f"{url}/start", data={"csrf_token": token})
    assert "Alle 5 Elemente sind angelegt." in finished(client, url)
    kinds = [draft.work_item_type for draft in azure.world.drafts]
    assert kinds == ["Feature", "User Story", "Fehler", "Fehler", "Feature"]


def test_suggest_type() -> None:
    available = ["Epic", "User Story", "Aufgabe", "Fehler", "Arbeitspaket"]
    assert suggest_type("task", available, "") == "Aufgabe"
    assert suggest_type("Bug", available, "") == "Fehler"
    assert suggest_type("user story", available, "") == "User Story"
    assert suggest_type("Task", ["Arbeitspaket"], "Arbeitspaket") == "Arbeitspaket"
    assert suggest_type("Risk", available, "Aufgabe") == ""
    assert unknown_types(["Epic", "Task", "user story"], available) == ["Task", "user story"]


# --- Gemeinsamer Ablauf (devopstickets): Änderungsprotokoll mit Ticketnummer ---------------------

CREATE = "Aufgabe in Azure DevOps anlegen"


def audit_rows(settings: Settings, action: str, count: int = 0) -> list[tuple[str, str, str]]:
    """Einträge einer Aktion; ``count`` wartet auf so viele (der Import schreibt im Thread)."""
    rows: list[tuple[str, str, str]] = []
    for _ in range(200):
        with Database(settings.database_path).connect() as conn:
            rows = [
                tuple(row)
                for row in conn.execute(
                    "SELECT actor, target, outcome FROM audit_log WHERE action = ? ORDER BY id",
                    (action,),
                )
            ]
        if len(rows) >= count:
            break
        time.sleep(0.02)
    return rows


def test_story_tasks_are_logged_with_their_numbers(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    """Bis 4.11.0 stand nur die Zahl im Protokoll, nach einem Fehler mittendrin gar nichts."""
    azure.world.fail_at = 2
    token = as_user(client, settings, "erika", ROLE_USER)
    data = {"csrf_token": token, "story": "111"}
    assert client.post("/tickets/special/story", data=data).status_code == 502
    assert audit_rows(settings, CREATE) == [
        ("erika", "#5001 unter #111: Umsetzung: Zertifikate tauschen", "ok"),
        (
            "erika",
            "unter #111: Test: Zertifikate tauschen (Azure DevOps antwortete mit HTTP 500)",
            "fehlgeschlagen",
        ),
    ]
    assert client.post("/tickets/special/story", data=data).status_code == 200
    assert audit_rows(settings, CREATE)[2:] == [
        ("erika", "#5002 unter #111: Test: Zertifikate tauschen", "ok"),
    ]
    # Der Eintrag je Lauf bleibt, damit Filter auf diese Aktion weiter treffen.
    assert audit_rows(settings, "Aufgaben zu User Story anlegen") == [
        ("erika", "1 unter #111: Zertifikate tauschen", "ok")
    ]


def test_import_logs_one_entry_per_run_with_the_numbers(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    """Ein Eintrag je Lauf statt je Element; nach einem Fehlschlag mit dem Grund."""
    azure.world.fail_at = 3
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    client.post(f"{url}/start", data={"csrf_token": token})
    assert "Angehalten nach 2 von 5 Elementen." in finished(client, url)
    first = audit_rows(settings, ACTION_CREATED, 1)
    assert len(first) == 1
    actor, target, outcome = first[0]
    assert (actor, outcome) == ("erika", "fehlgeschlagen")
    assert target.startswith("2 unter #100: #5001 bis #5002 (dann: ")
    assert "Azure DevOps antwortete mit HTTP 500" in target

    client.post(f"{url}/start", data={"csrf_token": token})
    assert "Alle 5 Elemente sind angelegt." in finished(client, url)
    assert audit_rows(settings, ACTION_CREATED, 2)[1] == (
        "erika",
        "3 unter #100: #5003 bis #5005",
        "ok",
    )


def test_a_stopped_import_logs_what_it_created(
    client: TestClient, settings: Settings, azure: Azure
) -> None:
    azure.world.gate = threading.Event()
    token = as_user(client, settings, "erika", ROLE_USER)
    url = upload(client, token, structure()).headers["location"]
    client.post(f"{url}/start", data={"csrf_token": token})
    client.post(f"{url}/stop", data={"csrf_token": token})
    azure.world.gate.set()
    assert "Auf Wunsch angehalten." in finished(client, url)
    assert audit_rows(settings, ACTION_CREATED, 1) == [("erika", "1 unter #100: #5001", "ok")]

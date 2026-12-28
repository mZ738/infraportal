"""Seit 3.15.0: Anwendung „Tickets“ - Hierarchie aus Azure DevOps, Auswahl, Aufgabe anlegen."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.integrations.azuredevops.client import (
    AzureDevOpsClient,
    AzureDevOpsError,
    WorkItemDraft,
)
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.suggestions import SuggestionStore
from infraportal.tickets.config import TicketAppSettings, load_ticket_settings
from infraportal.tickets.form import description_html
from infraportal.tickets.tree import TreeCache, levels, load_tree, parse_item
from infraportal.web import create_app

from ..conftest import OWN_ACCOUNT, FakeDevops, base_env, csrf_from, give_pat, hold_pat, login

OTHER = "Ein-anderes-Passwort-2026!"
BASE = "https://devops.example.test/Sammlung"
CHAIN_ALPHA = {"l0": "100", "l1": "110", "l2": "111"}
# Seit 3.49.0 zeigt erst „Neues Ticket“ das Formular.
FORM_ALPHA = {**CHAIN_ALPHA, "new": "1"}


def due_required_field(page: str) -> bool:
    """Ist das Feld Fälligkeit Pflicht? Seit 3.41.1 ein Textfeld mit weiteren Attributen."""
    match = re.search(r'<input[^>]*name="due"[^>]*>', page)
    return bool(match) and " required" in match.group(0)


def item(
    number: int,
    kind: str,
    title: str,
    *children: int,
    project: str = "Alpha",
    state: str = "Active",
    tags: str = "",
) -> dict:
    """Ein Arbeitselement, wie „Work Items - List“ es mit ``$expand=relations`` liefert."""
    return {
        "id": number,
        "rev": 3,
        "fields": {
            "System.WorkItemType": kind,
            "System.Title": title,
            "System.State": state,
            "System.TeamProject": project,
            "System.AreaPath": f"{project}\\Team Betrieb",
            "System.IterationPath": f"{project}\\2026\\Sprint 24",
            "System.Tags": tags,
            "System.AssignedTo": {"displayName": "Erika Beispiel", "uniqueName": "FIRMA\\erika"},
        },
        "relations": [
            {
                "rel": "System.LinkTypes.Hierarchy-Forward",
                "url": f"{BASE}/_apis/wit/workItems/{child}",
                "attributes": {"isLocked": False},
            }
            for child in children
        ]
        + [{"rel": "System.LinkTypes.Hierarchy-Reverse", "url": f"{BASE}/_apis/wit/workItems/1"}],
    }


ITEMS = {
    entry["id"]: entry
    for entry in (
        item(100, "Epic", "Betrieb 2026", 110, 120),
        item(110, "Feature", "Zertifikate", 111, 112, 113),
        item(111, "User Story", "Zertifikate tauschen", 900),
        item(112, "User Story", "Alte Geschichte", state="Closed"),
        item(113, "Task", "Aufgabe direkt am Feature"),
        item(120, "Epic", "Unter-Epic", 121, 122),
        item(121, "Feature", "Noch ohne Story"),
        item(122, "User Story", "Story direkt am Epic"),
        item(200, "Epic", "Projekt Beta", 210, project="Beta"),
        item(210, "Funktion", "Datenbanken", 211, project="Beta"),
        item(211, "User Story", "HANA patchen", project="Beta"),
        item(900, "Aufgabe", "Schon vorhanden", tags="Mandant A; Mandant B"),
    )
}
FIELDS = [
    {"name": "Titel", "referenceName": "System.Title", "alwaysRequired": True},
    {"name": "Zustand", "referenceName": "System.State", "alwaysRequired": True,
     "defaultValue": "New", "allowedValues": ["New", "Active", "Closed"]},
    {"name": "Kostenstelle", "referenceName": "Custom.Kostenstelle", "alwaysRequired": True,
     "defaultValue": None, "allowedValues": ["K1", "K2"]},
    {"name": "Beschreibung", "referenceName": "System.Description", "alwaysRequired": False},
]  # fmt: skip


@dataclass
class FakeAzure:
    """Stellt Azure DevOps nach: liefert die Elemente oben und merkt sich jeden Aufruf."""

    items: dict[int, dict] = field(default_factory=lambda: dict(ITEMS))
    asked: list[list[int]] = field(default_factory=list)
    drafts: list[WorkItemDraft] = field(default_factory=list)
    validated: list[WorkItemDraft] = field(default_factory=list)
    fail: str = ""
    next_id: int = 5000
    fields: list[dict] = field(default_factory=lambda: list(FIELDS))
    asked_fields: int = 0
    pats: list[str] = field(default_factory=list)
    """Eigene Zugriffstoken, mit denen jemand einen Zugang verlangt hat."""

    def with_pat(self, pat: str) -> FakeAzure:
        # Der Zugang einer Person; dieses Azure DevOps führt ihn nicht getrennt.
        self.pats.append(pat)
        return self

    def field_names(self) -> frozenset[str]:
        return frozenset()

    def current_account(self) -> str:
        return OWN_ACCOUNT

    def work_items(self, ids: list[int]) -> list[dict[str, object]]:
        if self.fail == "read":
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 401")
        self.asked.append(list(ids))
        return [self.items[number] for number in ids if number in self.items]

    def work_item_types(self, project: str) -> list[str]:
        return ["Epic", "Feature", "User Story", "Aufgabe"]

    def type_fields(self, project: str, work_item_type: str) -> list[dict[str, object]]:
        self.asked_fields += 1
        if self.fail == "fields":
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 500.")
        return list(self.fields)

    def validate(self, draft: WorkItemDraft) -> None:
        if self.fail == "create":
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 400: Feld Kostenstelle fehlt")
        self.validated.append(draft)

    def create(self, draft: WorkItemDraft) -> int:
        if self.fail == "create":
            raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 400: Feld Kostenstelle fehlt")
        self.drafts.append(draft)
        self.next_id += 1
        return self.next_id


SETTINGS = TicketAppSettings(epics=(100, 200, 300))


@pytest.fixture
def azure() -> FakeAzure:
    return FakeAzure()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            **base_env(tmp_path),
            "AZDO_URL": BASE,
            "AZDO_PAT": "p" * 52,
            "AZDO_FIELD_DUE_DATE": "Custom.Faellig",
            "TICKETS_EPICS": "100\n200,300",
        }
    )


@pytest.fixture
def client(settings: Settings, azure: FakeAzure):
    database = Database(settings.database_path)
    database.migrate()
    SuggestionStore(database, settings.enabled_apps).add("tenants", ["Mandant A", "Mandant B"])
    app = create_app(settings, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def as_admin(client: TestClient, *, pat: bool = True) -> str:
    """Meldet den Admin an. ``pat``: mit eigenem Zugriffstoken, ohne das niemand ein Ticket
    anlegt."""
    assert login(client).status_code == 303
    if pat:
        hold_pat(client)
    return csrf_from(client.get("/account").text)


def as_user(
    client: TestClient, settings: Settings, name: str, role: str, *, pat: bool = True
) -> str:
    Repository(Database(settings.database_path)).create_user(name, OTHER, role, apps=["tickets"])
    assert login(client, name, OTHER).status_code == 303
    if pat:
        hold_pat(client)
    return csrf_from(client.get("/account").text)


def task(token: str, **changes: object) -> dict:
    return {
        "csrf_token": token,
        **CHAIN_ALPHA,
        "title": "  Zertifikat web01   tauschen ",
        "description": "Zeile 1\n<b>fett</b>\n\nZeile 4",
        "tenants": ["Mandant A", "Mandant B"],
        "assigned_to": "FIRMA\\erika",
        "due": "2026-12-31",
        **changes,
    }


# --- Einstellungen ------------------------------------------------------------------------------


def test_settings_are_read_and_checked() -> None:
    default = load_ticket_settings({})
    assert default.epics == ()
    assert default.parent_types == ("User Story",)
    assert default.is_parent("user story")
    assert default.is_hidden("closed")
    assert not default.is_hidden("Active")
    read = load_ticket_settings(
        {"TICKETS_EPICS": "#12, 34\n12", "TICKETS_PARENT_TYPES": "Product Backlog Item,Bug"}
    )
    assert read.epics == (12, 34)
    assert read.parent_types == ("Product Backlog Item", "Bug")
    for wrong in ({"TICKETS_EPICS": "zwölf"}, {"TICKETS_EPICS": "0"}, {"TICKETS_EPICS": "1.5"}):
        with pytest.raises(ConfigError, match="TICKETS_EPICS"):
            load_ticket_settings(wrong)
    with pytest.raises(ConfigError, match="höchstens 50"):
        load_ticket_settings({"TICKETS_EPICS": ",".join(str(n) for n in range(1, 60))})
    with pytest.raises(ConfigError, match="TICKETS_TASK_TYPE"):
        load_ticket_settings({"TICKETS_TASK_TYPE": "a/b"})


def test_the_tasks_of_a_user_story_are_read_and_checked() -> None:
    def names(raw: str) -> tuple[str, ...]:
        return load_ticket_settings({"TICKETS_STORY_TASKS": raw}).story_tasks

    assert load_ticket_settings({}).story_tasks == ("Umsetzung", "Test")
    assert names(" , ") == ("Umsetzung", "Test")
    assert names("Bau,Test\n bau ,Abnahme/Übergabe") == ("Bau", "Test", "Abnahme/Übergabe")
    assert len(names(",".join(f"Schritt {n}" for n in range(10)))) == 10
    assert names("a" * 60) == ("a" * 60,)
    with pytest.raises(ConfigError, match="TICKETS_STORY_TASKS: höchstens 10 Aufgaben"):
        names(",".join(f"Schritt {n}" for n in range(11)))
    for wrong in ("a" * 61, "Te" + chr(7) + "st"):
        with pytest.raises(ConfigError, match="TICKETS_STORY_TASKS: je Name höchstens 60"):
            names(wrong)


# --- Hierarchie ---------------------------------------------------------------------------------


def test_the_tree_is_read_level_by_level_and_stops_at_the_story(azure: FakeAzure) -> None:
    tree = load_tree(azure, SETTINGS)
    assert tree.roots == (100, 200)
    assert tree.missing == (300,)
    assert not tree.truncated
    # Eine Anfrage je Ebene; die Aufgabe unter der User Story wird nicht gelesen.
    assert azure.asked == [[100, 200, 300], [110, 120, 210], [111, 112, 113, 121, 122, 211]]
    assert 900 not in tree.nodes
    assert tree.nodes[111].child_ids == (900,)
    assert tree.nodes[111].project == "Alpha"
    assert tree.nodes[111].area == "Alpha\\Team Betrieb"
    assert tree.nodes[211].project == "Beta"


def test_closed_elements_and_plain_tasks_are_not_offered(azure: FakeAzure) -> None:
    tree = load_tree(azure, SETTINGS)
    found = levels(tree, SETTINGS, [100, 110, None])
    assert [level.label for level in found] == ["Epic", "Epic / Feature", "User Story"]
    assert [node.id for node in found[0].options] == [100, 200]
    # Das leere Feature steht da (Behälter), die geschlossene Story und die lose Aufgabe nicht.
    assert [node.id for node in found[2].options] == [111]
    under_epic = levels(tree, SETTINGS, [100, 120, None])
    assert [node.id for node in under_epic[2].options] == [121, 122]
    assert under_epic[2].label == "Feature / User Story"


def test_feature_may_be_called_funktion_and_a_wrong_choice_ends_the_chain(
    azure: FakeAzure,
) -> None:
    tree = load_tree(azure, SETTINGS)
    beta = levels(tree, SETTINGS, [200, 210, 211])
    assert [level.label for level in beta] == ["Epic", "Funktion", "User Story"]
    assert beta[-1].selected.id == 211
    # 111 hängt nicht unter 210: Die Kette endet an der Liste, in der die Wahl nicht vorkommt.
    mixed = levels(tree, SETTINGS, [200, 210, 111])
    assert mixed[-1].selected is None
    assert len(levels(tree, SETTINGS, [None])) == 1


def test_a_loop_in_the_links_does_not_hang(azure: FakeAzure) -> None:
    azure.items[110] = item(110, "Feature", "Zertifikate", 111, 100)
    tree = load_tree(azure, SETTINGS)
    assert 111 in tree.leads
    assert 100 in tree.leads


def test_broken_answers_are_skipped() -> None:
    assert parse_item({"id": "7", "fields": {}}) is None
    assert parse_item({"id": 7}) is None
    node = parse_item(
        {
            "id": 7,
            "fields": {"System.Title": "  viel   Platz ", "System.AssignedTo": "Erika"},
            "relations": [
                {"rel": "System.LinkTypes.Hierarchy-Forward", "url": f"{BASE}/x/abc"},
                {"rel": "System.LinkTypes.Hierarchy-Forward", "url": f"{BASE}/x/8/"},
                "kaputt",
            ],
        }
    )
    assert node is not None
    assert (node.title, node.assigned_to, node.child_ids) == ("viel Platz", "Erika", (8,))


def test_the_tree_is_kept_for_some_minutes(azure: FakeAzure) -> None:
    cache = TreeCache(azure, SETTINGS)
    cache.get()
    cache.get()
    assert len(azure.asked) == 3
    cache.get(fresh=True)
    assert len(azure.asked) == 6
    cache.drop()
    cache.get()
    assert len(azure.asked) == 9


# --- Client -------------------------------------------------------------------------------------


def test_tags_area_and_type_go_into_the_document() -> None:
    devops = AzureDevOpsClient(AzureDevOpsConfig(url=BASE, pat="p" * 52))
    draft = WorkItemDraft(
        project="Alpha",
        title="Titel",
        description_html="<div>x</div>",
        parent_id=111,
        tags=("Mandant A", "Mandant B"),
        area_path="Alpha\\Team Betrieb",
        iteration_path="Alpha\\2026",
    )
    fields = {
        op["path"]: op["value"] for op in devops.build_document(draft) if "/fields/" in op["path"]
    }
    assert fields["/fields/System.Tags"] == "Mandant A; Mandant B"
    assert fields["/fields/System.AreaPath"] == "Alpha\\Team Betrieb"
    assert fields["/fields/System.IterationPath"] == "Alpha\\2026"
    plain = devops.build_document(WorkItemDraft(project="Alpha", title="T", description_html="x"))
    paths = [op["path"] for op in plain]
    assert "/fields/System.Tags" not in paths
    assert {"op": "add", "path": "/fields/System.AreaPath", "value": "Alpha"} in plain


def test_reading_asks_the_collection_in_chunks(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    handler.body = json.dumps({"count": 2, "value": [ITEMS[100], None]}).encode()
    reader = AzureDevOpsClient(AzureDevOpsConfig(url=url, pat="p" * 52))
    found = reader.work_items(list(range(1, 251)))
    assert [entry["id"] for entry in found] == [100, 100]
    paths = [path for path, _, _ in handler.received]
    assert len(paths) == 2
    assert paths[0].startswith("/Sammlung/_apis/wit/workitems?ids=1%2C2%2C3")
    assert "%24expand=relations" in paths[0]
    assert "errorPolicy=omit" in paths[0]
    assert "ids=201%2C202" in paths[1]
    handler.body = json.dumps({"value": FIELDS}).encode()
    assert len(reader.type_fields("Alpha Projekt", "Aufgabe")) == 4
    last = handler.received[-1][0]
    assert last.startswith("/Sammlung/Alpha%20Projekt/_apis/wit/workitemtypes/Aufgabe/fields?")
    assert "%24expand=all" in last
    handler.body = b"<html>Anmeldung</html>"
    with pytest.raises(AzureDevOpsError, match="keine lesbare Antwort"):
        reader.work_items([1])
    handler.body = b'{"value": "nichts"}'
    with pytest.raises(AzureDevOpsError, match="keine Liste"):
        reader.work_items([1])


def test_description_is_escaped() -> None:
    text = description_html("a <b>\r\n\r\nc\n\n")
    assert text == "<div>a &lt;b&gt;</div><div><br></div><div>c</div>"
    assert description_html("") == ""


# --- Seiten -------------------------------------------------------------------------------------


def test_pages_need_a_session(client: TestClient) -> None:
    for path in ("/tickets/", "/tickets/orders", "/tickets/check"):
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code in (303, 307), path
        assert "/login" in answer.headers["location"], path


def test_selection_goes_down_to_the_story(client: TestClient, azure: FakeAzure) -> None:
    as_admin(client)
    first = client.get("/tickets/").text
    assert "#100 Betrieb 2026" in first
    assert "#200 Projekt Beta" in first
    assert "Nicht gefunden oder für das Zugriffstoken nicht sichtbar: #300" in first
    assert 'name="l1"' not in first
    assert 'id="task"' not in first
    second = client.get("/tickets/", params={"l0": "200"}).text
    assert ">Funktion" in second
    assert "#210 Datenbanken" in second
    # Seit 3.49.0: erst die Tickets unter der Story, das Formular erst auf „Neues Ticket“.
    listed = client.get("/tickets/", params=CHAIN_ALPHA).text
    assert "Tickets unter #111 (1)" in listed
    assert "Schon vorhanden" in listed
    assert 'name="new" value="1"' in listed
    assert 'id="task"' not in listed
    assert 'name="title"' not in listed
    story = client.get("/tickets/", params=FORM_ALPHA).text
    assert "Neues Ticket unter #111" in story
    assert 'id="task"' in story
    assert 'name="new" value="1"' not in story
    assert 'href="/tickets/?l0=100&amp;l1=110&amp;l2=111">Abbrechen</a>' in story
    assert "Tickets unter #111 (1)" in story
    assert "Schon vorhanden" in story
    assert "Mandant A, Mandant B" in story
    assert 'name="due"' in story
    assert f'{BASE}/Alpha/_workitems/edit/900/" target="_blank"' in story
    empty = client.get("/tickets/", params={"l0": "100", "l1": "120", "l2": "121"}).text
    assert "Darunter gibt es kein offenes Element vom Typ User Story" in empty
    assert 'id="task"' not in empty


def test_a_task_is_created_under_the_story_with_tenants_as_tags(
    client: TestClient, azure: FakeAzure
) -> None:
    token = as_admin(client)
    answer = client.post("/tickets/create", data=task(token), follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/tickets/?l0=100&l1=110&l2=111&created=1"
    (draft,) = azure.drafts
    assert draft.project == "Alpha"
    assert draft.parent_id == 111
    assert draft.title == "Zertifikat web01 tauschen"
    assert draft.tags == ("Mandant A", "Mandant B")
    assert draft.area_path == "Alpha\\Team Betrieb"
    assert draft.iteration_path == "Alpha\\2026\\Sprint 24"
    assert draft.assigned_to == "FIRMA\\erika"
    assert draft.due_date.isoformat() == "2026-12-31"
    assert draft.work_item_type is None
    assert "&lt;b&gt;fett&lt;/b&gt;" in draft.description_html
    assert draft.description_html == (
        "<div>Zeile 1</div><div>&lt;b&gt;fett&lt;/b&gt;</div><div><br></div><div>Zeile 4</div>"
    )
    done = client.get(answer.headers["location"]).text
    assert f'<a href="{BASE}/Alpha/_workitems/edit/5001/" target="_blank"' in done
    assert "ist angelegt" in done
    orders = client.get("/tickets/orders").text
    assert "#5001</a> Zertifikat web01 tauschen" in orders
    assert "#100 Betrieb 2026 &gt; #110 Zertifikate &gt; #111 Zertifikate tauschen" in orders
    assert "Mandant A, Mandant B" in orders
    audit = client.get("/admin/audit").text
    assert "Aufgabe in Azure DevOps anlegen" in audit
    assert "#5001 unter #111: Zertifikat web01 tauschen" in audit


def test_the_script_gets_the_address_for_the_new_tab(client: TestClient, azure: FakeAzure) -> None:
    token = as_admin(client)
    answer = client.post("/tickets/create", data=task(token), headers={"X-Portal-Fetch": "1"})
    assert answer.status_code == 200
    assert answer.json() == {
        "id": 5001,
        "url": f"{BASE}/Alpha/_workitems/edit/5001/",
        "next": "/tickets/?l0=100&l1=110&l2=111&created=1",
    }
    wrong = client.post(
        "/tickets/create", data=task(token, title=" "), headers={"X-Portal-Fetch": "1"}
    )
    assert wrong.status_code == 400
    assert wrong.json() == {"error": "Bitte einen Titel angeben.", "field": "title"}
    azure.fail = "create"
    refused = client.post("/tickets/create", data=task(token), headers={"X-Portal-Fetch": "1"})
    assert refused.status_code == 502
    assert "Feld Kostenstelle fehlt" in refused.json()["error"]
    assert len(azure.drafts) == 1


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"title": ""}, "Bitte einen Titel angeben."),
        ({"title": "x" * 256}, "Der Titel hat höchstens 255 Zeichen."),
        ({"tenants": ["Mandant X"]}, "Unbekannter Mandant"),
        ({"due": "morgen"}, "Fälligkeit: Datum als TT.MM.JJJJ."),
        ({"l2": "112"}, "Bitte bis zu einem Element vom Typ User Story wählen."),
        ({"l2": "113"}, "Bitte bis zu einem Element vom Typ User Story wählen."),
        ({"l1": "210"}, "Bitte bis zu einem Element vom Typ User Story wählen."),
    ],
)
def test_wrong_input_creates_nothing(
    client: TestClient, azure: FakeAzure, changes: dict, message: str
) -> None:
    token = as_admin(client)
    answer = client.post("/tickets/create", data=task(token, **changes))
    assert answer.status_code == 400
    assert message in answer.text
    assert azure.drafts == []
    assert "Noch keine Aufgabe angelegt." in client.get("/tickets/orders").text


def test_a_task_needs_no_tenant_by_default(client: TestClient, azure: FakeAzure) -> None:
    token = as_admin(client)
    form = client.get("/tickets/", params=FORM_ALPHA).text
    assert "<legend>Mandant (wird zum Tag)</legend>" in form
    assert client.post("/tickets/create", data=task(token, tenants=[])).status_code == 200
    assert [draft.tags for draft in azure.drafts] == [()]


def test_a_tenant_can_be_made_mandatory(settings: Settings, azure: FakeAzure) -> None:
    strict = replace(settings, tickets=replace(settings.tickets, tenant_required=True))
    database = Database(settings.database_path)
    database.migrate()
    SuggestionStore(database, settings.enabled_apps).add("tenants", ["Mandant A", "Mandant B"])
    app = create_app(strict, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as client:
        token = as_admin(client)
        form = client.get("/tickets/", params=FORM_ALPHA).text
        assert '(wird zum Tag) <span class="hint">mindestens einer</span></legend>' in form
        refused = client.post("/tickets/create", data=task(token, tenants=[]))
        assert refused.status_code == 400
        assert "Bitte mindestens einen Mandanten wählen." in refused.text
        assert azure.drafts == []
        assert client.post("/tickets/create", data=task(token)).status_code == 200


def test_a_refusal_keeps_the_input(client: TestClient, azure: FakeAzure) -> None:
    token = as_admin(client)
    azure.fail = "create"
    answer = client.post("/tickets/create", data=task(token))
    assert answer.status_code == 502
    assert "Azure DevOps hat die Aufgabe abgelehnt" in answer.text
    assert "Feld Kostenstelle fehlt" in answer.text
    assert 'value="  Zertifikat web01   tauschen "' in answer.text
    assert "&lt;b&gt;fett&lt;/b&gt;" in answer.text
    assert 'value="Mandant A" checked' in answer.text
    assert "Noch keine Aufgabe angelegt." in client.get("/tickets/orders").text
    # Seit 3.47.1 steht der Grund auch im Änderungsprotokoll, nicht nur einmal im Formular.
    audit = client.get("/admin/audit").text
    assert "fehlgeschlagen" in audit
    assert "(Azure DevOps antwortete mit HTTP 400: Feld Kostenstelle fehlt)" in audit


def test_a_failing_read_is_shown(client: TestClient, azure: FakeAzure) -> None:
    token = as_admin(client)
    azure.fail = "read"
    page = client.get("/tickets/")
    assert page.status_code == 200
    assert "Die Hierarchie ließ sich nicht lesen: Azure DevOps antwortete mit HTTP 401" in page.text
    assert client.post("/tickets/create", data=task(token)).status_code == 400


def test_reload_reads_again_and_keeps_the_choice(client: TestClient, azure: FakeAzure) -> None:
    token = as_admin(client)
    client.get("/tickets/")
    client.get("/tickets/")
    assert len(azure.asked) == 3
    answer = client.post(
        "/tickets/reload",
        data={"csrf_token": token, "l0": "100", "l1": "x"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/tickets/?l0=100&msg=reloaded"
    assert "neu aus Azure DevOps gelesen" in client.get(answer.headers["location"]).text
    assert len(azure.asked) == 6


def test_read_only_users_see_but_create_nothing(
    client: TestClient, settings: Settings, azure: FakeAzure
) -> None:
    token = as_user(client, settings, "liest", ROLE_VIEWER)
    assert client.get("/tickets/", params=CHAIN_ALPHA).status_code == 200
    # Nur-Lesen sieht die Tickets, aber weder den Knopf noch das Formular.
    page = client.get("/tickets/", params=FORM_ALPHA).text
    assert "Tickets unter #111 (1)" in page
    assert 'name="new"' not in page
    assert 'id="task"' not in page
    assert client.post("/tickets/create", data=task(token)).status_code == 403
    assert client.get("/tickets/check").status_code == 403
    assert azure.drafts == []


def test_users_create_but_only_admins_check(
    client: TestClient, settings: Settings, azure: FakeAzure
) -> None:
    token = as_user(client, settings, "schreibt", ROLE_USER)
    assert (
        client.post("/tickets/create", data={**task(token), "csrf_token": "x"}).status_code == 403
    )
    assert (
        client.post(
            "/tickets/create", data={**task(token), "assigned_to": ""}, follow_redirects=False
        ).status_code
        == 303
    )
    # Wer anlegt, steht weder in der Beschreibung noch als Zuständiger in der Aufgabe.
    assert "schreibt" not in azure.drafts[0].description_html
    assert azure.drafts[0].assigned_to is None
    assert "Prüfung" not in client.get("/tickets/").text
    assert client.get("/tickets/check").status_code == 403
    assert (
        client.post("/tickets/check/probe", data={"csrf_token": token, "parent": "111"}).status_code
        == 403
    )


DUE = {"name": "Fertig bis", "referenceName": "custom.faellig", "alwaysRequired": True}
IDS = [
    {"name": "Bereichs-ID", "referenceName": "System.AreaId", "alwaysRequired": True},
    {"name": "Iterations-ID", "referenceName": "System.IterationId", "alwaysRequired": True},
]


def test_the_due_date_is_required_when_azure_devops_requires_it(
    client: TestClient, azure: FakeAzure
) -> None:
    token = as_admin(client)
    page = client.get("/tickets/", params=FORM_ALPHA).text
    assert 'name="due" value=""' in page
    assert not due_required_field(page)
    assert '<span class="hint">TT.MM.JJJJ, freiwillig</span>' in page
    azure.fields = [*FIELDS, DUE]
    # Gemerkt wie die Hierarchie: erst „Neu laden“ fragt Azure DevOps wieder.
    assert not due_required_field(client.get("/tickets/", params=FORM_ALPHA).text)
    asked = azure.asked_fields
    client.post("/tickets/reload", data={"csrf_token": token, **CHAIN_ALPHA})
    page = client.get("/tickets/", params=FORM_ALPHA).text
    assert azure.asked_fields == asked + 1
    assert due_required_field(page)
    assert '<span class="hint">TT.MM.JJJJ, freiwillig</span>' not in page
    refused = client.post("/tickets/create", data=task(token, due=""))
    assert refused.status_code == 400
    assert "Bitte die Fälligkeit angeben" in refused.text
    assert azure.drafts == []
    assert (
        client.post("/tickets/create", data=task(token), follow_redirects=False).status_code == 303
    )
    assert azure.drafts[0].due_date.isoformat() == "2026-12-31"
    # Seit 3.41.1 TT.MM.JJJJ im Textfeld; ISO bleibt gültig (oben).
    assert (
        client.post(
            "/tickets/create", data=task(token, due="15.01.2027"), follow_redirects=False
        ).status_code
        == 303
    )
    assert azure.drafts[1].due_date.isoformat() == "2027-01-15"


def test_an_unreadable_type_leaves_the_due_date_optional(
    client: TestClient, azure: FakeAzure
) -> None:
    token = as_admin(client)
    azure.fail = "fields"
    assert not due_required_field(client.get("/tickets/", params=FORM_ALPHA).text)
    answer = client.post("/tickets/create", data=task(token, due=""), follow_redirects=False)
    assert answer.status_code == 303
    assert azure.drafts[0].due_date is None


def test_the_check_knows_what_the_form_and_azure_devops_fill(
    client: TestClient, azure: FakeAzure
) -> None:
    token = as_admin(client)
    azure.fields = [*FIELDS, DUE, *IDS]
    page = client.get("/tickets/check").text
    assert page.count("im Formular (Fälligkeit, Pflicht)") == 2
    assert page.count('<span class="pill late">offen</span>') == 2
    assert page.count('<span class="pill">vom Portal</span>') == 6
    client.post("/tickets/check/probe", data={"csrf_token": token, "parent": "211"})
    assert azure.validated[0].due_date is not None


def test_the_check_names_open_required_fields_and_probes(
    client: TestClient, azure: FakeAzure
) -> None:
    token = as_admin(client)
    page = client.get("/tickets/check").text
    assert "Pflichtfelder von „Task“ im Projekt Alpha" in page
    assert "Pflichtfelder von „Task“ im Projekt Beta" in page
    assert "Custom.Kostenstelle" in page
    assert "K1, K2" in page
    assert page.count('<span class="pill late">offen</span>') == 2
    assert "nicht gefunden oder nicht sichtbar" in page
    assert "System.Description" not in page
    probe = client.post("/tickets/check/probe", data={"csrf_token": token, "parent": "211"})
    assert "Azure DevOps nimmt eine Aufgabe unter #211 an." in probe.text
    (draft,) = azure.validated
    assert (draft.project, draft.parent_id) == ("Beta", 211)
    assert azure.drafts == []
    azure.fail = "create"
    refused = client.post("/tickets/check/probe", data={"csrf_token": token, "parent": "211"})
    assert "Feld Kostenstelle fehlt" in refused.text
    nothing = client.post("/tickets/check/probe", data={"csrf_token": token, "parent": "110"})
    assert "Bitte ein Element wählen." in nothing.text


def test_without_azure_devops_the_app_says_so(tmp_path: Path) -> None:
    app = create_app(load_settings(base_env(tmp_path)), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as plain:
        token = as_admin(plain, pat=False)
        page = plain.get("/tickets/")
        assert page.status_code == 200
        assert "Azure DevOps ist nicht eingerichtet" in page.text
        answer = plain.post("/tickets/create", data=task(token))
        assert answer.status_code == 400


def test_tenant_rename_reaches_the_orders(client: TestClient, settings: Settings) -> None:
    token = as_admin(client)
    client.post("/tickets/create", data=task(token))
    store = SuggestionStore(Database(settings.database_path), settings.enabled_apps)
    assert store.rename("tenants", "Mandant A", "Mandant Eins", apply_to_records=True) == 1
    assert "Mandant Eins, Mandant B" in client.get("/tickets/orders").text


# --- Zugewiesen an: Benutzer mit Konto in Azure DevOps (seit 3.58.0) ---------------------------


def test_assignee_is_chosen_from_users_with_azdo_name(
    client: TestClient, settings: Settings, azure: FakeAzure
) -> None:
    # Das Token liegt hier direkt im Speicher: Über „Konto“ gespeichert trüge der Admin schon
    # ein Konto, und die Auswahl wäre nie leer.
    token = as_admin(client, pat=False)
    give_pat(settings, "admin")
    # Ohne Benutzer mit Konto bleibt es das Textfeld von früher.
    assert (
        '<input type="text" id="field-assigned_to"'
        in client.get("/tickets/", params=FORM_ALPHA).text
    )
    users = Repository(Database(settings.database_path))
    users.create_user("erika", OTHER, ROLE_USER)
    users.set_azdo_name("erika", r"  FIRMA\erika  ")
    users.create_user("max", OTHER, ROLE_USER)
    users.create_user("weg", OTHER, ROLE_USER)
    users.set_azdo_name("weg", r"FIRMA\weg")
    users.set_disabled("weg", True)
    assert users.azdo_people() == [("erika", r"FIRMA\erika")]
    page = client.get("/tickets/", params=FORM_ALPHA).text
    assert '<select id="field-assigned_to" name="assigned_to"' in page
    assert r'<option value="FIRMA\erika">erika (FIRMA\erika)</option>' in page
    assert r"FIRMA\weg" not in page
    assert ">max<" not in page
    # Anders geschrieben trifft es dasselbe Konto; in Azure DevOps steht die eingetragene Form.
    response = client.post(
        "/tickets/create", data=task(token, assigned_to=r"firma\ERIKA"), follow_redirects=False
    )
    assert response.status_code == 303
    assert azure.drafts[-1].assigned_to == r"FIRMA\erika"
    # Wer nicht in der Liste steht, wird abgelehnt, auch ein gesperrter Benutzer.
    for stranger in (r"FIRMA\fremd", r"FIRMA\weg"):
        refused = client.post("/tickets/create", data=task(token, assigned_to=stranger))
        assert refused.status_code == 400
        assert "bitte aus der Liste wählen" in refused.text
    assert len(azure.drafts) == 1
    # „niemand“ bleibt möglich.
    client.post("/tickets/create", data=task(token, assigned_to=""))
    assert azure.drafts[-1].assigned_to is None


def test_azdo_name_is_checked(settings: Settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    users.create_user("erika", OTHER, ROLE_USER)
    with pytest.raises(ValueError, match="höchstens 200"):
        users.set_azdo_name("erika", "x" * 201)
    with pytest.raises(ValueError, match="existiert nicht"):
        users.set_azdo_name("niemand", r"FIRMA\niemand")
    users.set_azdo_name("erika", r"FIRMA\erika")
    users.set_azdo_name("erika", "   ")
    assert users.azdo_people() == []

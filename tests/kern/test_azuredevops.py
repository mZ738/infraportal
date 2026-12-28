"""Zentrale Anbindung an Azure DevOps: Konfiguration, Anlage gegen eine gefälschte Gegenstelle."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from email.message import Message
from pathlib import Path

import pytest

from infraportal.config import load_settings
from infraportal.env import ConfigError
from infraportal.integrations.azuredevops import client as azuredevops
from infraportal.integrations.azuredevops.client import (
    AzureDevOpsClient,
    AzureDevOpsError,
    WorkItemDraft,
)
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig, parse_work_item_id

from ..conftest import FakeDevops

AZDO_ENV = {
    "AZDO_URL": "https://devops.example.test/Sammlung/",
    "CERT_TICKETS_PROJECT": "Projekt B",
    "AZDO_PAT": "pat-geheim",
}


def _load(tmp_path: Path, **extra: str):
    return load_settings({"DATABASE_PATH": str(tmp_path / "x.sqlite3"), **AZDO_ENV, **extra})


def test_disabled_without_configuration(tmp_path: Path) -> None:
    settings = load_settings({"DATABASE_PATH": str(tmp_path / "x.sqlite3")})
    assert settings.azure_devops is None


def test_defaults_and_ticket_link(tmp_path: Path) -> None:
    config = _load(tmp_path).azure_devops
    assert config is not None
    assert config.url == "https://devops.example.test/Sammlung"
    assert config.work_item_type == "Task"
    assert config.description_field == "System.Description"
    assert config.due_date_field == ""
    assert config.tenant_field == ""
    assert config.tenant is None
    assert config.work_item_url("Projekt B", 123456) == (
        "https://devops.example.test/Sammlung/Projekt%20B/_workitems/edit/123456/"
    )
    assert "pat-geheim" not in repr(config)


def test_custom_fields(tmp_path: Path) -> None:
    settings = _load(
        tmp_path,
        AZDO_WORK_ITEM_TYPE="Aufgabe",
        CERT_TICKETS_ASSIGNED_TO=r"FIRMA\jdoe",
        CERT_TICKETS_PARENT_ID="4711",
        FIREWALL_TICKETS_PROJECT="Firewall",
        AZDO_FIELD_DESCRIPTION="Custom.BeschreibungHtml",
        AZDO_FIELD_DUE_DATE="Custom.Fertigstellung",
        AZDO_FIXED_FIELDS='{"Custom.Mandant": "Mandant A (Nr. 1)", "Custom.Prio": 2}',
    )
    config = settings.azure_devops
    assert config is not None
    assert settings.certificates.tickets.assigned_to == r"FIRMA\jdoe"
    assert settings.certificates.tickets.parent_id == 4711
    assert settings.firewall_tickets.project == "Firewall"
    assert settings.firewall_tickets.assigned_to is None
    assert config.fixed_fields == (("Custom.Mandant", "Mandant A (Nr. 1)"), ("Custom.Prio", "2"))
    assert "pat-geheim" not in repr(settings)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"AZDO_PAT": ""}, "gemeinsam"),
        ({"AZDO_URL": "devops.example.test"}, "AZDO_URL"),
        ({"AZDO_URL": "https://devops.example.test/x?a=1"}, "AZDO_URL"),
        ({"CERT_TICKETS_PROJECT": "a/b"}, "CERT_TICKETS_PROJECT"),
        ({"AZDO_FIXED_FIELDS": "Custom.Mandant=A"}, "JSON-Objekt"),
        ({"AZDO_FIXED_FIELDS": '{"Custom.X": ["a"]}'}, "Text oder Zahlen"),
        ({"AZDO_FIXED_FIELDS": '{"mit leer": "a"}'}, "Referenznamen"),
        ({"AZDO_FIELD_DUE_DATE": "fields/Datum"}, "Referenzname"),
        ({"FIREWALL_TICKETS_PARENT_ID": "abc"}, "FIREWALL_TICKETS_PARENT_ID"),
        ({"AZDO_API_VERSION": "neu"}, "AZDO_API_VERSION"),
        ({"AZDO_CA_FILE": "gibt-es-nicht.pem"}, "AZDO_CA_FILE"),
    ],
)
def test_configuration_errors(tmp_path: Path, extra: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as error:
        _load(tmp_path, **extra)
    assert "pat-geheim" not in str(error.value)


@pytest.mark.parametrize(
    ("raw", "expected"), [("", None), ("  ", None), ("123456", 123456), (" #42 ", 42)]
)
def test_parse_work_item_id(raw: str, expected: int | None) -> None:
    assert parse_work_item_id(raw) == expected


@pytest.mark.parametrize("raw", ["abc", "12a", "0", "-5", "99999999999", "1.5", "٣"])
def test_parse_work_item_id_rejects(raw: str) -> None:
    with pytest.raises(ValueError, match="Ticket"):
        parse_work_item_id(raw)


DRAFT = WorkItemDraft(
    project="Projekt B",
    title="Zertifikatablauf am 2026-11-16: Jira",
    description_html="<div><b>Art:</b> Intern</div>",
    due_date=date(2026, 11, 15),
)


def _client(url: str, **changes: object) -> AzureDevOpsClient:
    return AzureDevOpsClient(
        AzureDevOpsConfig(url=url, pat="pat-geheim", work_item_type="Aufgabe", **changes)
    )


def test_create_request(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    client = _client(
        url,
        description_field="Custom.BeschreibungHtml",
        due_date_field="Custom.Fertigstellung",
        fixed_fields=(("Custom.Mandant", "Mandant A (Nr. 1)"),),
    )
    draft = replace(DRAFT, assigned_to=r"FIRMA\jdoe", parent_id=4711)
    assert client.create(draft) == 4712

    path, headers, body = handler.received[0]
    assert path == "/Sammlung/Projekt%20B/_apis/wit/workitems/$Aufgabe?api-version=7.0"
    assert headers["Content-Type"] == "application/json-patch+json"
    assert base64.b64decode(headers["Authorization"].removeprefix("Basic ")) == b":pat-geheim"
    document = json.loads(body)
    fields = {op["path"]: op["value"] for op in document if op["path"].startswith("/fields/")}
    assert fields == {
        "/fields/System.Title": "Zertifikatablauf am 2026-11-16: Jira",
        "/fields/Custom.BeschreibungHtml": "<div><b>Art:</b> Intern</div>",
        "/fields/Custom.Fertigstellung": "2026-11-15",
        "/fields/System.AssignedTo": r"FIRMA\jdoe",
        "/fields/System.AreaPath": "Projekt B",
        "/fields/System.IterationPath": "Projekt B",
        "/fields/Custom.Mandant": "Mandant A (Nr. 1)",
    }
    assert all(op["op"] == "add" for op in document)
    assert document[-1] == {
        "op": "add",
        "path": "/relations/-",
        "value": {
            "rel": "System.LinkTypes.Hierarchy-Reverse",
            "url": f"{url}/Projekt%20B/_apis/wit/workItems/4711",
        },
    }


def test_title_is_cut_and_due_date_optional(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    draft = WorkItemDraft(project="Anderes Projekt", title="T" * 300, description_html="x")
    _client(url).create(draft)
    path, _, body = handler.received[0]
    assert path.startswith("/Sammlung/Anderes%20Projekt/_apis/")
    values = {op["path"]: op["value"] for op in json.loads(body)}
    assert values["/fields/System.AreaPath"] == "Anderes Projekt"
    assert len(values["/fields/System.Title"]) == 255
    # Ohne Fälligkeit, Zuweisung und Parent werden die Felder nicht gesendet.
    assert not any("Fertigstellung" in key for key in values)
    assert "/fields/System.AssignedTo" not in values
    assert "/relations/-" not in values


def test_create_minimal_and_validate_only(devops: tuple[str, type[FakeDevops]]) -> None:
    url, handler = devops
    _client(url).validate(DRAFT)
    path, _, body = handler.received[0]
    assert path.endswith("?api-version=7.0&validateOnly=true")
    assert [op["path"] for op in json.loads(body)] == [
        "/fields/System.Title",
        "/fields/System.Description",
        "/fields/System.AreaPath",
        "/fields/System.IterationPath",
    ]


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, b"", "HTTP 401$"),
        (400, b'{"message": "TF401320: Rule Error\\n for field Mandant."}', "Rule Error for field"),
        (203, b"<html>Anmelden</html>", "HTTP 203 statt 200"),
        (302, b"", "HTTP 302"),
        (200, b"<html></html>", "keine Ticket-Nummer"),
        (200, b'{"id": "abc"}', "keine Ticket-Nummer"),
        (200, b'{"id": 0}', "keine Ticket-Nummer"),
    ],
)
def test_create_errors_never_contain_the_token(
    devops: tuple[str, type[FakeDevops]], status: int, body: bytes, message: str
) -> None:
    url, handler = devops
    handler.status, handler.body = status, body
    with pytest.raises(AzureDevOpsError, match=message) as error:
        _client(url).create(DRAFT)
    assert "pat-geheim" not in str(error.value)
    assert "cGF0LWdlaGVpbQ" not in str(error.value)


def test_unreachable_server() -> None:
    with pytest.raises(AzureDevOpsError, match="nicht erreichbar"):
        _client("http://127.0.0.1:9", timeout_seconds=2.0).create(DRAFT)


# --- Wiederholung und Gesamtfrist ---------------------------------------------------------------


class _Answer:
    """Antwort mit Status 200, die ``body`` in Blöcken liefert; ``each`` läuft je Block."""

    status = 200

    def __init__(self, body: bytes, each: Callable[[], None] = lambda: None) -> None:
        self._body = io.BytesIO(body)
        self._each = each

    def read(self, size: int = -1) -> bytes:
        self._each()
        return self._body.read(min(size, 4))

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _ScriptedOpener:
    """Spielt der Reihe nach Fehlercodes (int) oder Antworten ab und zählt die Methoden."""

    def __init__(self, *steps: int | _Answer, retry_after: str = "") -> None:
        self.steps = list(steps)
        self.methods: list[str] = []
        self.retry_after = retry_after

    def open(self, request: urllib.request.Request, timeout: float) -> _Answer:
        self.methods.append(request.get_method())
        step = self.steps.pop(0)
        if isinstance(step, _Answer):
            return step
        headers = Message()
        if self.retry_after:
            headers["Retry-After"] = self.retry_after
        raise urllib.error.HTTPError(request.full_url, step, "x", headers, io.BytesIO(b""))


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(azuredevops, "_sleep", waited.append)
    return waited


def _scripted(opener: _ScriptedOpener) -> AzureDevOpsClient:
    client = _client("https://devops.example.test/Sammlung")
    client._opener = opener  # type: ignore[assignment]
    return client


def test_get_is_repeated_after_throttling_as_the_server_asks(sleeps: list[float]) -> None:
    opener = _ScriptedOpener(429, _Answer(b'{"value": []}'), retry_after="2")
    assert _scripted(opener).field_names() == set()
    assert opener.methods == ["GET", "GET"]
    assert sleeps == [2.0]


def test_get_gives_up_after_the_last_attempt(sleeps: list[float]) -> None:
    opener = _ScriptedOpener(503, 503, 503, 503)
    with pytest.raises(AzureDevOpsError, match="HTTP 503"):
        _scripted(opener).check_connection()
    assert opener.methods == ["GET"] * azuredevops.MAX_ATTEMPTS
    assert sleeps == [1.0, 2.0]


def test_retry_after_beyond_the_total_deadline_is_not_awaited(sleeps: list[float]) -> None:
    opener = _ScriptedOpener(429, _Answer(b""), retry_after="3600")
    with pytest.raises(AzureDevOpsError, match="HTTP 429"):
        _scripted(opener).check_connection()
    assert opener.methods == ["GET"]
    assert sleeps == []


def test_patch_and_post_are_never_repeated(sleeps: list[float]) -> None:
    opener = _ScriptedOpener(503, 503)
    client = _scripted(opener)
    with pytest.raises(AzureDevOpsError, match="HTTP 503"):
        client.create(DRAFT)
    with pytest.raises(AzureDevOpsError, match="HTTP 503"):
        client.query_ids("SELECT [System.Id] FROM WorkItems")
    assert opener.methods == ["PATCH", "POST"]
    assert sleeps == []


def test_a_dribbling_answer_ends_at_the_total_deadline(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    now = [0.0]
    monkeypatch.setattr(azuredevops, "_clock", lambda: now[0])

    def tick() -> None:
        now[0] += 5.0  # je Block weniger als die Socket-Frist, zusammen viel mehr

    opener = _ScriptedOpener(_Answer(b'{"value": []}' * 100, tick))
    with pytest.raises(AzureDevOpsError, match="nicht rechtzeitig"):
        _scripted(opener).field_names()
    assert now[0] <= 20.0 * 3 + 5.0

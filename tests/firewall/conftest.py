from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import security
from infraportal.config import SYSTEMS_APP, Settings, load_settings
from infraportal.db import Database
from infraportal.firewall.repository import Repository
from infraportal.firewall.validation import RuleInput, ServerInput
from infraportal.web import create_app

TEST_PASSWORD = "korrekt-pferd-batterie"


@pytest.fixture(autouse=True)
def fast_scrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "_SCRYPT_N", 2**10)
    monkeypatch.setattr(security, "_DUMMY_HASH", None)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            "DATABASE_PATH": str(tmp_path / "test.sqlite3"),
            "COOKIE_SECURE": "false",
            "DISPLAY_TIMEZONE": "Europe/Berlin",
            "BASE_URL": "https://firewall.example.test",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
        }
    )


@pytest.fixture
def repository(settings: Settings) -> Repository:
    database = Database(settings.database_path)
    database.migrate()
    return Repository(database)


class PrefixedClient(TestClient):
    """Testclient für das ganze Portal: Relative Pfade laufen unter dem Pfad des Moduls.

    Jede Antwort wird geprüft: Weiterleitungen und Links im HTML müssen den Pfad enthalten,
    außer sie führen zum Portal selbst. Location-Header kommen ohne Pfad zurück.
    """

    def __init__(self, app, prefix: str) -> None:
        super().__init__(app, base_url=f"http://testserver{prefix}")
        self.url_prefix = prefix

    def request(self, method, url, **kwargs):
        response = super().request(method, url, **kwargs)
        # Seit 2.5.0 liegt das Serverformular in Server / Systeme; das Firewall-Management
        # leitet ein POST mit 307 dorthin weiter. Ein Browser sendet das Formular erneut.
        if response.status_code == 307 and "/systems/servers/" in response.headers["location"]:
            target = "http://testserver" + response.headers["location"]
            return self.request(method, target, **kwargs)
        location = response.headers.get("location")
        if location is not None and location.startswith(self.url_prefix + "/"):
            response.headers["location"] = location[len(self.url_prefix) :]
        on_module = response.url.path.startswith(self.url_prefix + "/")
        if on_module and "text/html" in response.headers.get("content-type", ""):
            apps = r"certmanager/|firewall/|adperm/|systems/|software/|monitoring/|"
            apps += r"vulnerabilities/|sap/|tickets/|adcompare/|ticketboard/|adwatch/|reports/|"
            apps += r"automic/|licenses/|tasks/|docs/|git/|sappackages/|"
            allowed = apps + r'logout"|suggestions|api"|info"|account"|account/notifications'
            allowed += r'|admin/|search"|news"|calendar"|"|-/'
            pattern = rf'(?:href|action|src)="/(?!{allowed})[^"]*"'
            unprefixed = re.findall(pattern, response.text)
            assert not unprefixed, f"Links ohne Pfad in {response.url}: {unprefixed}"
        return response


@pytest.fixture
def client(settings: Settings) -> Iterator[PrefixedClient]:
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/firewall") as test_client:
        yield test_client


def csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


def login(client: TestClient, username: str = "admin", password: str = TEST_PASSWORD):
    """Anmeldung im Portal; absolute Adressen, weil der Client unter dem Modulpfad läuft."""
    page = client.get("http://testserver/login")
    return client.post(
        "http://testserver/login",
        data={"username": username, "password": password, "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )


@pytest.fixture
def logged_in(client: PrefixedClient) -> PrefixedClient:
    response = login(client)
    assert response.status_code == 303
    return client


@pytest.fixture
def without_systems(settings: Settings) -> Iterator[PrefixedClient]:
    """Angemeldet im Portal ohne Server / Systeme: Das Firewall-Management verwaltet Server."""
    apps = tuple(app for app in settings.enabled_apps if app != SYSTEMS_APP)
    app = create_app(replace(settings, enabled_apps=apps), start_scheduler=False)
    with PrefixedClient(app, "/firewall") as test_client:
        assert login(test_client).status_code == 303
        yield test_client


def create_server(client: TestClient, **fields: str):
    """Legt einen Server über das Formular an; Standardwerte für nicht angegebene Felder."""
    page = client.get("/servers/new")
    data = {
        "name": "web01.example.org",
        "ip_address": "10.0.10.5",
        "network": "10.0.10.0/24",
        "vlan": "",
        "products": "",
        "team": "Betrieb",
        "description": "",
        "csrf_token": csrf_from(page.text),
    }
    data.update(fields)
    return client.post("/servers/new", data=data, follow_redirects=False)


def server_id_from(response) -> int:
    match = re.match(r"/servers/(\d+)\?", response.headers["location"])
    assert match, response.headers.get("location")
    return int(match.group(1))


def add_rule(client: TestClient, server_id: int, **fields: str):
    """Legt eine Regel über das Popup an; bestehende Regeln bleiben, weil sie nicht mitkommen."""
    page = client.get(f"/servers/{server_id}/rules/edit")
    values = {
        "server_role": "destination",
        "peer": "10.0.20.0/24",
        "protocol": "tcp",
        "ports": "443",
        "tenants": "",
        "ticket_reference": "",
        "form_url": "",
        "description": "",
    }
    values.update(fields)
    data = {f"rule-0-{name}": value for name, value in values.items()}
    data["csrf_token"] = csrf_from(page.text)
    return client.post(f"/servers/{server_id}/rules/edit", data=data, follow_redirects=False)


def valid_server(**fields: str) -> ServerInput:
    defaults = {"name": "db01", "ip_address": "10.0.10.6", "network": "10.0.10.0/24"}
    return ServerInput(**{**defaults, **fields}).validated()


def valid_rule(server_ip: str = "10.0.10.6", **fields: str):
    defaults = {"server_role": "destination", "peer": "10.0.20.0/24", "ports": "5432"}
    return RuleInput(**{**defaults, **fields}).validated(server_ip)


@pytest.fixture
def user(settings: Settings):
    from infraportal.repository import Repository as UserRepository

    return UserRepository(Database(settings.database_path)).create_user("ops", TEST_PASSWORD)

"""Gemeinsames für die Tests der Anwendung Systeme: Meldung, Tokens, Portal mit API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import RuleInput
from infraportal.repository import Repository as UserRepository
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import TEST_PASSWORD, base_env, load_settings_api

TOKEN = "t" * 40
READ_TOKEN = "r" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
READ_AUTH = {"Authorization": f"Bearer {READ_TOKEN}"}
REPORT = "/api/v1/systems/report"
OTHER = "ein-zweites-langes-passwort"


def report(**changes: object) -> dict:
    data: dict = {
        "name": "web01",
        "fqdn": "web01.firma.example",
        "os": {
            "family": "windows",
            "name": "Windows Server 2022 Standard",
            "version": "10.0.20348",
            "build": "20348",
            "last_boot": "2026-11-14T06:00:00Z",
            "last_update": "2026-11-12",
        },
        "addresses": [
            {"ip": "192.0.2.10", "prefix": "24"},
            {"ip": "2001:db8:1:2::5", "prefix": 64},
        ],
        "software": [
            {"name": "Editor", "version": "1.0", "publisher": "Firma A", "installed": "2026-10-01"},
            {"name": "Agent", "version": "7.2", "publisher": "", "installed": ""},
        ],
    }
    data.update(changes)
    return data


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ_TOKEN}
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


@pytest.fixture
def repository(settings: Settings) -> SystemRepository:
    database = Database(settings.database_path)
    database.migrate()
    return SystemRepository(database)


def add_firewall_rules(client: TestClient) -> None:
    """Je Server eine Regel: Nur damit steht er in der Übersicht des Firewall-Managements."""
    database = Database(client.app.state.systems.state.repository._db.path)
    user = UserRepository(database).authenticate("admin", TEST_PASSWORD)
    assert user is not None
    firewall = FirewallRepository(database)
    for server in firewall.list_servers():
        rule = RuleInput(server_role="destination", peer="198.51.100.0/24", ports="443")
        firewall.add_rule(server.id, rule.validated(server.ip_address), user)

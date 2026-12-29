"""Gemeinsamer CSV-Export (1.43.0): ein Format für alle Anwendungen, vier neue Exporte.

Export für „Verfügbare Updates“, Serverliste, Zertifikatsliste
und Software-Produkte; alle mit BOM.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import csvexport
from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.software.repository import SoftwareRepository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, login

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
BOM = chr(0xFEFF)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(base_env(tmp_path))


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        yield test_client


def table(response) -> list[list[str]]:
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.text.startswith(BOM)
    return list(csv.reader(io.StringIO(response.text.lstrip(BOM)), delimiter=";"))


def test_render_adds_bom_and_neutralizes_formulas() -> None:
    text = csvexport.render(("A", "B"), [("=1+1", 5), (None, "ä")])
    assert text.startswith(BOM)
    assert text.lstrip(BOM) == "A;B\r\n'=1+1;5\r\n;ä\r\n"
    assert 'filename="a_b.csv"' in csvexport.attachment("a b.csv")["Content-Disposition"]


def test_server_list_export(client: TestClient, settings: Settings) -> None:
    SystemRepository(Database(settings.database_path)).store_report(
        parse_report(
            {
                "name": "app01.firma.example",
                "fqdn": "app01.firma.example",
                "os": {"family": "windows", "name": "Windows Server 2025", "build": "26100"},
                "addresses": [{"ip": "192.0.2.10", "prefix": "24"}],
                "software": [{"name": "Editor", "version": "1.0"}],
            }
        ),
        now=NOW,
        history_days=365,
    )
    assert 'href="/systems/systems.csv"' in client.get("/systems/").text
    rows = table(client.get("/systems/systems.csv"))
    assert rows[0][:4] == ["Server", "Betriebssystem", "Build", "Adressen"]
    assert rows[1][0] == "app01.firma.example"
    assert rows[1][3] == "192.0.2.10/24"
    assert len(table(client.get("/systems/systems.csv", params={"q": "gibt-es-nicht"}))) == 1


def test_software_exports(client: TestClient, settings: Settings, tmp_path: Path) -> None:
    folder = tmp_path / "leer"
    folder.mkdir()
    SoftwareRepository(Database(settings.database_path)).add_product("Leer", str(folder), now=NOW)
    assert 'href="/software/products.csv"' in client.get("/software/").text
    products = table(client.get("/software/products.csv"))
    assert products[0][:3] == ["Produkt", "Ordner", "Verfügbar"]
    assert products[1][0] == "Leer"
    assert products[1][7] == "Zuordnung prüfen"
    updates = table(client.get("/software/updates.csv"))
    assert updates == [["Server", "Produkt", "Anwendung", "Installiert", "Verfügbar", "Datei"]]


def test_certificate_list_export_uses_the_filters(client: TestClient) -> None:
    page = client.get("/certmanager/")
    assert 'href="/certmanager/certificates.csv?' in page.text
    rows = table(client.get("/certmanager/certificates.csv", params={"q": "gibt-es-nicht"}))
    assert rows == [
        [
            "Zertifikat",
            "Gültig bis",
            "Aussteller",
            "DNS-Namen",
            "Server / System",
            "Anwendung",
            "Sachgebiet",
            "Mandant",
            "Art",
            "Status",
            "Erneuerung",
            "Archiviert",
            "SHA-256",
            "Sicherheit",
        ]
    ]

"""Seit 3.70.0: eine Seite je Produkt der Server in der Dokumentation.

Namen nur aus den Produkten der Server; Markdown im Ordner
``Produkte`` des Sachgebiets; Suche über Dokumentation und Portal; anlegen mit Schreibrecht.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import FIREWALL_APP, load_settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.docs.repository import STATUS_DRAFT, DocRepository
from infraportal.docs.store import Store
from infraportal.docs.web import app as docs_app

from ..conftest import base_env, make_client, only_apps
from .test_dokumente import World, as_user
from .test_dokumente import world as world


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def add_server(w: World, number: int, team: str, products: str) -> None:
    stamp = to_db_timestamp(utc_now())
    with w.database.connect() as conn:
        conn.execute(
            "INSERT INTO servers (id, name, products, team, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (number, f"srv{number}", products, team, stamp, stamp),
        )


@pytest.fixture
def servers(world: tuple[TestClient, World]) -> tuple[TestClient, World]:
    _, w = world
    add_server(w, 1, "Betrieb", "Datenbank, Webserver")
    add_server(w, 2, "betrieb", "datenbank")
    add_server(w, 3, "Netz", "Datenbank, Proxy")
    add_server(w, 4, "Fremd", "Geheimprodukt")
    add_server(w, 5, "Betrieb", "A/B")
    return world


def test_auswahl_zeigt_nur_produkte_der_eigenen_sachgebiete(servers) -> None:
    client, _ = servers
    as_user(client, "bert")
    page = client.get("/docs/produkte").text
    assert '<option value="Datenbank">' in page
    assert '<option value="Webserver">' in page
    assert "Proxy" not in page
    assert "Geheimprodukt" not in page
    assert 'href="/docs/produkte" aria-current="page"' in page
    unknown = client.get("/docs/produkte", params={"name": "Proxy"}).text
    assert "Kein Server hat das Produkt „Proxy“" in unknown


def test_seite_anlegen_im_ordner_produkte(servers) -> None:
    client, w = servers
    token = as_user(client, "anna")
    page = client.get("/docs/produkte", params={"name": "datenbank"}).text
    # Groß-/Kleinschreibung zählt nicht; zwei Sachgebiete, je eine Seite.
    assert "Betrieb · 2 Server" in page
    assert "Netz · 1 Server" in page
    assert page.count(">Seite anlegen</button>") == 2
    answer = client.post(
        "/docs/produkte",
        data={"csrf_token": token, "team": "Betrieb", "name": "Datenbank"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/docs/edit/Betrieb/Produkte/Datenbank.md?msg=added"
    text = (w.root / "Betrieb" / "Produkte" / "Datenbank.md").read_text(encoding="utf-8")
    assert text.startswith("# Datenbank\n")
    for heading in ("## Fehler", "## Behebung", "## Hinweise"):
        assert heading in text
    doc = DocRepository(w.database).by_path("Betrieb/Produkte/Datenbank.md")
    assert doc is not None
    assert doc.status == STATUS_DRAFT
    shown = client.get("/docs/produkte", params={"name": "Datenbank"}).text
    assert 'href="/docs/view/Betrieb/Produkte/Datenbank.md"' in shown
    assert 'href="/docs/edit/Betrieb/Produkte/Datenbank.md"' in shown
    assert "<h2" in shown
    assert "Behebung" in shown
    assert shown.count(">Seite anlegen</button>") == 1
    # Ein zweites Anlegen führt zur vorhandenen Seite.
    again = client.post(
        "/docs/produkte",
        data={"csrf_token": token, "team": "Betrieb", "name": "Datenbank"},
        follow_redirects=False,
    )
    assert again.headers["location"] == "/docs/view/Betrieb/Produkte/Datenbank.md"
    # Gefunden wird die Seite über die Suche der Dokumentation.
    assert "Datenbank" in client.get("/docs/search", params={"q": "Behebung"}).text


def test_anlegen_nur_mit_schreibrecht_und_eigenem_sachgebiet(servers) -> None:
    client, w = servers
    token = as_user(client, "bert")
    assert (
        ">Seite anlegen</button>"
        not in client.get("/docs/produkte", params={"name": "Datenbank"}).text
    )
    data = {"csrf_token": token, "team": "Betrieb", "name": "Datenbank"}
    assert client.post("/docs/produkte", data=data).status_code == 403
    token = as_user(client, "carla")
    for team, name in (
        ("Betrieb", "Datenbank"),
        ("Fremd", "Geheimprodukt"),
        ("Netz", "Gibtsnicht"),
    ):
        data = {"csrf_token": token, "team": team, "name": name}
        assert client.post("/docs/produkte", data=data).status_code == 404
    assert client.post("/docs/produkte", data={"team": "Netz", "name": "Proxy"}).status_code == 403
    assert not (w.root / "Netz" / "Produkte").exists()


def test_name_ohne_gueltigen_dateinamen(servers) -> None:
    client, _ = servers
    as_user(client, "anna")
    page = client.get("/docs/produkte", params={"name": "A/B"}).text
    assert "in Dateinamen nicht geht" in page
    assert ">Seite anlegen</button>" not in page


def test_produkte_auch_ohne_firewall_management(tmp_path: Path) -> None:
    """Die Tabelle der Server gibt es auch, wenn das Firewall-Management ausgeschaltet ist."""
    root = tmp_path / "doku"
    (root / "Betrieb").mkdir(parents=True)
    settings = load_settings(
        {**base_env(tmp_path), "DOCS_ROOT": str(root), **only_apps("docs", "tasks")}
    )
    assert not settings.is_enabled(FIREWALL_APP)
    database = Database(settings.database_path)
    database.migrate()
    add_server(World(root, Store(str(root)), database), 1, "Betrieb", "Datenbank")
    with make_client(settings) as client:
        as_user(client, "admin")
        assert '<option value="Datenbank">' in client.get("/docs/produkte").text

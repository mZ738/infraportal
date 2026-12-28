"""Gemeinsamer Unterbau der Anwendungen (1.42.0): Header, Größenbegrenzung, ein Stylesheet."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infraportal.config import KNOWN_APPS, load_settings
from infraportal.integrations.smb import errors as smb_errors
from infraportal.ui.kit import SECURITY_HEADERS, SessionDep
from infraportal.web import create_app

from ..conftest import base_env, login

APPS = [app.id for app in KNOWN_APPS]
# Je Anwendung eine Adresse, die ein Formular liest.
READ_ONLY_APPS = {"adcompare", "reports"}
WRITE_PATHS = {
    "certmanager": "/certmanager/certificates/preview",
    "firewall": "/systems/servers/new?back=firewall",
    "adperm": "/adperm/send",
    "systems": "/systems/inventory/run",
    "software": "/software/scan",
    "monitoring": "/monitoring/receivers/new",
    "vulnerabilities": "/vulnerabilities/runs/start",
    "sap": "/sap/systems/H01/edit",
    "tickets": "/tickets/create",
    "adcompare": "/adcompare/",
    "ticketboard": "/ticketboard/abrufen",
    "adwatch": "/adwatch/pruefen",
    "reports": "/reports/",
    "automic": "/automic/fetches/start",
    "licenses": "/licenses/fetches/start",
    "tasks": "/tasks/new",
    "docs": "/docs/new",
    "git": "/git/new",
    "sappackages": "/sappackages/new",
}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(load_settings(base_env(tmp_path)), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        yield test_client


@pytest.mark.parametrize("app_id", APPS)
def test_every_app_sends_the_same_security_headers(client: TestClient, app_id: str) -> None:
    response = client.get(f"/{app_id}/")
    assert response.status_code == 200
    for header, value in SECURITY_HEADERS.items():
        if header == "Content-Security-Policy" and app_id == "docs":
            # Die eine Abweichung: der Rahmen für das eigene PDF (tests/docs/test_pdf_ansicht.py).
            value += "; frame-src 'self'"
        assert response.headers[header] == value
    assert response.headers["cache-control"] == "no-store"
    static = client.get(f"/{app_id}/static/style.css")
    assert static.status_code == 200
    assert "no-store" not in static.headers.get("cache-control", "")


def test_write_paths_cover_every_app() -> None:
    assert set(WRITE_PATHS) == set(APPS)


@pytest.mark.parametrize("app_id", APPS)
def test_every_app_refuses_oversized_bodies_even_without_content_length(
    client: TestClient, app_id: str
) -> None:
    def chunks() -> Iterator[bytes]:
        # Ohne Content-Length (Chunked Encoding); bis 1.41 prüften drei Anwendungen nur den Header.
        for _ in range(64):
            yield b"x" * (1024 * 1024)

    response = client.post(
        WRITE_PATHS[app_id],
        content=chunks(),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    # AD-Vergleich liest nur (seit 3.20.0): Keine Route nimmt einen Rumpf an, die Anfrage
    # scheitert schon an der Methode und wird gar nicht erst gelesen.
    assert response.status_code == (405 if app_id in READ_ONLY_APPS else 413)


def test_shared_stylesheet_is_loaded_by_every_app(client: TestClient) -> None:
    assert client.get("/-/static/app.css").status_code == 200
    for app_id in APPS:
        assert "/-/static/app.css?v=" in client.get(f"/{app_id}/").text


def test_smb_reason_names_the_status_and_never_the_message() -> None:
    class DeniedError(Exception):
        ntstatus = 0xC0000022

    assert (
        smb_errors.reason(DeniedError("geheimes passwort")) == "DeniedError, STATUS_ACCESS_DENIED"
    )
    assert smb_errors.reason(ValueError("geheim")) == "ValueError"


def test_missing_session_is_401_not_500() -> None:
    """Seit 3.71.0 eine Sitzungsabhängigkeit für alle Anwendungen: Fehlt die
    Sitzung, weil eine Route außerhalb der Anmeldung hängt, ist das 401. Bis 3.70.x endeten 20
    der 26 Kopien mit ``KeyError`` und damit 500."""
    app = FastAPI()

    @app.get("/")
    def page(session: SessionDep) -> dict[str, str]:
        return {"user": session.user.username}

    assert TestClient(app).get("/").status_code == 401


def test_applications_share_one_session_dependency() -> None:
    """Keine Anwendung baut sich wieder eine eigene ``SessionDep``."""
    root = Path(__file__).resolve().parents[2] / "src" / "infraportal"
    own = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if path.name != "kit.py" and "SessionDep = Annotated" in path.read_text(encoding="utf-8")
    ]
    assert own == []

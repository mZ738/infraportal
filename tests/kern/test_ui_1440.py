"""Kritische Funde aus der Prüfung der Oberfläche (behoben in 1.44.0)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login

OTHER = "ein-zweites-langes-passwort"
SRC = Path(__file__).parent.parent.parent / "src" / "infraportal"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(base_env(tmp_path))


@pytest.fixture
def admin(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        Repository(Database(settings.database_path)).create_user("nutzer", OTHER, ROLE_USER)
        yield client


def users(settings: Settings) -> Repository:
    return Repository(Database(settings.database_path))


def test_user_list_forms_work_with_the_list_state_fields(
    admin: TestClient, settings: Settings
) -> None:
    """Jedes Formular der Benutzerliste schickt list_q und list_page mit; bis 1.43 waren das für
    „Rolle in Anwendung“ und „Passwort setzen“ mehr Felder als erlaubt (HTTP 400)."""
    token = csrf_from(admin.get("/admin/users").text)
    state = {"csrf_token": token, "username": "nutzer", "list_q": "", "list_page": "1"}
    role = admin.post(
        "/admin/users/app-role",
        data={**state, "app": "firewall", "role": ROLE_VIEWER},
        follow_redirects=False,
    )
    assert role.status_code == 303
    row = next(r for r in users(settings).user_rows() if r.username == "nutzer")
    assert dict(row.app_roles)["firewall"] == ROLE_VIEWER
    password = admin.post(
        "/admin/users/password",
        data={**state, "password": "noch-ein-langes-passwort-9", "must_change": "1"},
        follow_redirects=False,
    )
    assert password.status_code == 303


def test_deleting_a_user_needs_the_confirmation(admin: TestClient, settings: Settings) -> None:
    page = admin.get("/admin/users").text
    assert 'name="confirm" value="1" required' in page
    token = csrf_from(page)
    refused = admin.post("/admin/users/delete", data={"csrf_token": token, "username": "nutzer"})
    assert refused.status_code == 400
    assert "Bitte das Löschen bestätigen." in refused.text
    assert "nutzer" in users(settings).list_users()
    done = admin.post(
        "/admin/users/delete",
        data={"csrf_token": token, "username": "nutzer", "confirm": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert "nutzer" not in users(settings).list_users()


def test_session_is_looked_up_once_per_request(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gates, AccessGuard und Seite teilen die Sitzung; sonst fragt jede Stelle das AD erneut."""
    calls: list[str] = []
    original = Repository.get_session

    def counted(self: Repository, token: str, **kwargs: object):
        calls.append(token)
        return original(self, token, **kwargs)

    monkeypatch.setattr(Repository, "get_session", counted)
    assert admin.get("/systems/").status_code == 200
    assert len(calls) == 1
    calls.clear()
    assert admin.post("/systems/inventory/run", data={"csrf_token": "x"}).status_code == 403
    assert len(calls) == 1


def test_login_error_is_announced(settings: Settings) -> None:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        page = client.get("/login")
        assert "<title>Anmelden" in page.text
        failed = client.post(
            "/login",
            data={"username": "admin", "password": "falsch", "csrf_token": csrf_from(page.text)},
        )
        assert "<title>Fehler: Anmelden" in failed.text
        assert failed.text.count('aria-invalid="true" aria-describedby="login-error"') == 2


def test_live_filter_announces_only_the_count(admin: TestClient) -> None:
    for app_id in ("certmanager", "firewall"):
        page = admin.get(f"/{app_id}/").text
        assert '<p id="filter-status" class="visually-hidden" role="status"></p>' in page
        assert '<div id="results">' in page
        assert 'id="results" aria-live' not in page
    assert 'getElementById("filter-status")' in (SRC / "static" / "filters.js").read_text("utf-8")


def test_scripts_handle_errors_and_use_valid_aria() -> None:
    order = (SRC / "adperm" / "static" / "order.js").read_text("utf-8")
    assert "function clearCheck(text)" in order
    assert "/* abgebrochen oder offline" not in order
    combo = (SRC / "static" / "combobox.js").read_text("utf-8")
    assert 'empty.setAttribute("role", "option")' in combo
    assert 'event.key === "Home"' in combo

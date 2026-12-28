"""Oberflächen-Prüfung Teil 2 (1.24.0): Fehler am Feld im Portal."""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.repository import Repository

from ..conftest import TEST_PASSWORD, csrf_from, login, make_client


def test_account_password_errors_at_fields(logged_in: TestClient) -> None:
    token = csrf_from(logged_in.get("/account").text)
    mismatch = logged_in.post(
        "/account/password",
        data={"csrf_token": token, "current": TEST_PASSWORD, "new": "a" * 20, "repeat": "b" * 20},
    )
    assert mismatch.status_code == 400
    page = mismatch.text
    assert "<title>Fehler: Konto" in page
    assert '<a href="#field-repeat">Die neuen Passwörter stimmen nicht überein.</a>' in page
    assert 'id="field-repeat" aria-invalid="true" aria-describedby="field-repeat-error"' in page
    assert 'id="field-current" name="current"' in page

    wrong = logged_in.post(
        "/account/password",
        data={"csrf_token": token, "current": "falsch-" * 3, "new": "c" * 20, "repeat": "c" * 20},
    )
    assert '<a href="#field-current">Das aktuelle Passwort ist falsch.</a>' in wrong.text


def test_new_user_errors_keep_input(logged_in: TestClient) -> None:
    token = csrf_from(logged_in.get("/admin/users").text)
    response = logged_in.post(
        "/admin/users/new",
        data={"csrf_token": token, "username": "neu.nutzer", "password": "kurz", "role": "viewer"},
    )
    assert response.status_code == 400
    page = response.text
    assert '<a href="#field-password">' in page
    assert 'aria-describedby="field-password-error"' in page
    # Benutzername und Rolle bleiben stehen, das Passwort nicht.
    assert 'name="username" value="neu.nutzer"' in page
    assert '<option value="viewer" selected>' in page
    assert 'value="kurz"' not in page


def test_general_errors_stay_a_message(logged_in: TestClient) -> None:
    token = csrf_from(logged_in.get("/admin/users").text)
    own = logged_in.post(
        "/admin/users/delete", data={"csrf_token": token, "username": "admin", "confirm": "1"}
    )
    assert own.status_code == 400
    assert '<p class="flash error" role="alert">Das eigene Konto' in own.text
    assert "error-summary" not in own.text


# --- 1.26.0: API ausklappbar, Änderungsprotokoll mit festen Spalten -----------------------------


def test_api_endpoints_collapsible(logged_in: TestClient) -> None:
    # Ein Endpunkt ist eine Zeile in der Zeile seiner Anwendung, kein Kasten.
    closed = logged_in.get("/api").text
    assert '<details class="endpoint">' in closed
    assert '<details class="endpoint" open>' not in closed
    assert "card endpoint" not in closed
    assert 'href="/api?open=all">Alle aufklappen</a>' in closed
    opened = logged_in.get("/api?open=all").text
    assert '<details class="endpoint" open>' in opened
    assert '<details class="endpoint">' not in opened
    assert '<details class="api-app-fold" open>' in opened
    assert '<details class="api-app-fold">' not in opened


def test_audit_table_has_fixed_columns(logged_in: TestClient) -> None:
    page = logged_in.get("/admin/audit").text
    assert '<table class="api cards audit">' in page
    assert '<col class="target">' in page
    assert "table-scroll" in page


# --- Verwaltung → Sitzungen: alle offenen Sitzungen ---------------------------------------------


def test_admin_sees_all_sessions_newest_activity_first(
    logged_in: TestClient, settings: Settings, repository: Repository
) -> None:
    repository.create_user("erika", "ein-langes-passwort-123", "user")
    with make_client(settings) as erika:
        assert login(erika, "erika", "ein-langes-passwort-123").status_code == 303
        db = Database(settings.database_path)
        with db.transaction() as conn:
            # erika war zuletzt vor zwei Stunden aktiv, admin gerade eben.
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE user_id ="
                " (SELECT id FROM users WHERE username = 'erika')",
                (to_db_timestamp(utc_now() - timedelta(hours=2)),),
            )
        logged_in.get("/account")
        page = logged_in.get("/admin/sessions")
        assert page.status_code == 200
        text = page.text
        # Seit 3.18.0 mit Symbol vor dem Namen.
        assert re.search(r'aria-current="page"><svg .*?</svg>Sitzungen</a>', text)
        assert "2 Sitzungen von 2 Benutzern" in text
        assert text.index("?q=admin") < text.index("?q=erika")
        assert "diese Sitzung" in text
        session_id = next(s.id for s in repository.open_sessions() if s.username == "erika")
        ended = logged_in.post(
            "/admin/sessions/end",
            data={"csrf_token": csrf_from(text), "session": str(session_id)},
            follow_redirects=False,
        )
        assert ended.status_code == 303
        assert erika.get("/account", follow_redirects=False).status_code in (302, 303)
    assert [s.username for s in repository.open_sessions()] == ["admin"]
    # Die eigene Sitzung lässt sich hier nicht beenden.
    own = repository.open_sessions()[0].id
    refused = logged_in.post(
        "/admin/sessions/end", data={"csrf_token": csrf_from(text), "session": str(own)}
    )
    assert refused.status_code == 404
    assert "erika: 1" in logged_in.get("/admin/audit").text

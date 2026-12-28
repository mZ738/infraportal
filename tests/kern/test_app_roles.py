"""Rolle je Benutzer und Anwendung: Zugriff, Menü, Startseite, Verwaltung, Migration."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.__main__ import main
from infraportal.audit import AuditLog
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import TEST_PASSWORD, base_env, csrf_from, make_client

OTHER_PASSWORD = "ein-zweites-langes-passwort"


def sign_in(client: TestClient, username: str, password: str):
    page = client.get("/login")
    return client.post(
        "/login",
        data={"csrf_token": csrf_from(page.text), "username": username, "password": password},
        follow_redirects=False,
    )


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def repository(env: dict[str, str]) -> Repository:
    database = Database(load_settings(env).database_path)
    database.migrate()
    return Repository(database)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with make_client(load_settings(env)) as client:
        assert sign_in(client, "admin", TEST_PASSWORD).status_code == 303
        yield client


def second_client(admin: TestClient, username: str) -> TestClient:
    client = TestClient(admin.app, base_url=str(admin.base_url))
    client.__enter__()
    assert sign_in(client, username, OTHER_PASSWORD).status_code == 303
    return client


# --- Datenmodell ---


def test_new_user_gets_role_in_all_apps(repository: Repository) -> None:
    repository.create_user("admin", TEST_PASSWORD)
    user = repository.create_user("nutzer", OTHER_PASSWORD, ROLE_VIEWER)
    assert user.role_for("certmanager") == ROLE_VIEWER
    assert user.role_for("firewall") == ROLE_VIEWER
    limited = repository.create_user("eine", OTHER_PASSWORD, ROLE_USER, apps=["firewall"])
    assert limited.role_for("firewall") == ROLE_USER
    assert limited.role_for("certmanager") == "none"
    assert not limited.can_use("certmanager")


def test_set_app_role_and_admin_rules(repository: Repository) -> None:
    repository.create_user("admin", TEST_PASSWORD)
    repository.create_user("nutzer", OTHER_PASSWORD, ROLE_USER)
    repository.set_app_role("nutzer", "certmanager", "none")
    repository.set_app_role("nutzer", "firewall", ROLE_VIEWER)
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert row.role_for("certmanager") == "none"
    assert row.role_for("firewall") == ROLE_VIEWER
    with pytest.raises(ValueError, match="Admins"):
        repository.set_app_role("admin", "firewall", ROLE_VIEWER)
    with pytest.raises(ValueError, match="Unbekannte Anwendung"):
        repository.set_app_role("nutzer", "gibtsnicht", ROLE_USER)
    with pytest.raises(ValueError, match="Unbekannte Rolle"):
        repository.set_app_role("nutzer", "firewall", ROLE_ADMIN)


def test_global_role_change_keeps_app_selection(repository: Repository) -> None:
    repository.create_user("admin", TEST_PASSWORD)
    repository.create_user("nutzer", OTHER_PASSWORD, ROLE_USER, apps=["firewall"])
    repository.set_role("nutzer", ROLE_VIEWER)
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert (row.role_for("firewall"), row.role_for("certmanager")) == (ROLE_VIEWER, "none")
    # Ein früherer Admin behält alle Anwendungen.
    repository.create_user("chef", OTHER_PASSWORD, ROLE_ADMIN)
    repository.set_role("chef", ROLE_USER)
    chef = next(r for r in repository.user_rows() if r.username == "chef")
    assert chef.role_for("certmanager") == chef.role_for("firewall") == ROLE_USER


def test_migration_keeps_existing_roles(env: dict[str, str]) -> None:
    # Datenbank im Stand von Schema 9 direkt aus den ersten neun Migrationen, statt spätere
    # Änderungen einzeln zurückzunehmen (seit 1.27.0; brach bei jeder neuen Migration).
    from infraportal.db import _MIGRATIONS, _split_statements

    database = Database(load_settings(env).database_path)
    database.path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database.path)) as conn, conn:
        for script in _MIGRATIONS[:9]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 9")
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at, role) VALUES"
            " ('chef', 'x', '2026-01-01T00:00:00Z', 'admin'),"
            " ('leser', 'x', '2026-01-01T00:00:00Z', 'viewer'),"
            " ('nutzer', 'x', '2026-01-01T00:00:00Z', 'user')"
        )
    database.migrate()
    with closing(sqlite3.connect(database.path)) as conn:
        rows = conn.execute(
            "SELECT u.username, r.app, r.role FROM user_app_roles r"
            " JOIN users u ON u.id = r.user_id ORDER BY 1, 2"
        ).fetchall()
    assert rows == [
        ("leser", "certmanager", "viewer"),
        ("leser", "firewall", "viewer"),
        # Seit 3.30.0 (Schema 53): Die Berichte sind eine eigene Anwendung; wer mindestens eine
        # Anwendung hat, liest sie weiter.
        ("leser", "reports", "viewer"),
        ("nutzer", "certmanager", "user"),
        ("nutzer", "firewall", "user"),
        ("nutzer", "reports", "viewer"),
        # Seit 2.5.0 (Schema 28): Benutzer im Firewall-Management oder Zertifikatsinventar
        # bekommt dieselbe Rolle in Server / Systeme, wo Server angelegt werden.
        ("nutzer", "systems", "user"),
    ]


# --- Web ---


def test_no_access_hides_app_and_rejects_requests(
    admin: TestClient, repository: Repository, env: dict[str, str]
) -> None:
    repository.create_user("fwnutzer", OTHER_PASSWORD, ROLE_USER, apps=["firewall"])
    client = second_client(admin, "fwnutzer")
    try:
        home = client.get("/")
        assert 'href="/firewall/"' in home.text
        assert 'href="/certmanager/"' not in home.text
        denied = client.get("/certmanager/")
        assert denied.status_code == 403
        assert "Kein Zugriff auf Zertifikatsinventar" in denied.text
        assert "Verwaltung → Benutzer" in denied.text
        assert 'href="/firewall/"' in denied.text  # was er nutzen darf
        page = client.get("/firewall/")
        assert page.status_code == 200
        assert 'href="/certmanager/"' not in page.text
        post = client.post(
            "/certmanager/certificates/preview",
            data={"csrf_token": csrf_from(page.text)},
            follow_redirects=False,
        )
        assert post.status_code == 403
    finally:
        client.__exit__(None, None, None)
    entries = AuditLog(Database(load_settings(env).database_path)).entries(actor="fwnutzer")
    assert any(e.outcome == "abgewiesen" and "/certmanager/" in e.action for e in entries)


def test_role_differs_per_app(admin: TestClient, repository: Repository) -> None:
    repository.create_user("misch", OTHER_PASSWORD, ROLE_USER)
    repository.set_app_role("misch", "firewall", ROLE_VIEWER)
    client = second_client(admin, "misch")
    try:
        firewall = client.get("/firewall/")
        assert 'class="read-only"' in firewall.text
        certs = client.get("/certmanager/")
        assert 'class="read-only"' not in certs.text
        new_server = client.get("/firewall/")
        # Die Weiterleitung nach Server / Systeme greift erst nach der Rollenprüfung.
        blocked = client.post(
            "/firewall/servers/new",
            data={"csrf_token": csrf_from(new_server.text), "name": "web01"},
            follow_redirects=False,
        )
        assert blocked.status_code == 403
    finally:
        client.__exit__(None, None, None)


def test_role_change_applies_without_new_login(admin: TestClient, repository: Repository) -> None:
    repository.create_user("nutzer", OTHER_PASSWORD, ROLE_USER)
    client = second_client(admin, "nutzer")
    try:
        assert client.get("/certmanager/").status_code == 200
        repository.set_app_role("nutzer", "certmanager", "none")
        assert client.get("/certmanager/").status_code == 403
    finally:
        client.__exit__(None, None, None)


def test_admin_sets_app_role_in_form(admin: TestClient, repository: Repository) -> None:
    repository.create_user("nutzer", OTHER_PASSWORD, ROLE_USER)
    page = admin.get("/admin/users")
    assert 'action="/admin/users/app-role"' in page.text
    response = admin.post(
        "/admin/users/app-role",
        data={
            "csrf_token": csrf_from(page.text),
            "username": "nutzer",
            "app": "certmanager",
            "role": "none",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert row.role_for("certmanager") == "none"
    own = admin.post(
        "/admin/users/app-role",
        data={
            "csrf_token": csrf_from(page.text),
            "username": "admin",
            "app": "certmanager",
            "role": "none",
        },
    )
    assert own.status_code == 400


def test_cli_set_app_role(
    env: dict[str, str], repository: Repository, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    repository.create_user("admin", TEST_PASSWORD)
    repository.create_user("nutzer", OTHER_PASSWORD, ROLE_USER)
    assert main(["set-app-role", "nutzer", "firewall", "viewer"]) == 0
    assert "firewall: viewer" in capsys.readouterr().out
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert row.role_for("firewall") == ROLE_VIEWER
    assert main(["set-ad-account", "nutzer", "amuster"]) == 0
    assert "AD-Konto von 'nutzer': amuster" in capsys.readouterr().out
    assert next(r for r in repository.user_rows() if r.username == "nutzer").ad_account == "amuster"
    assert main(["set-ad-account", "nutzer", "a,b"]) != 0

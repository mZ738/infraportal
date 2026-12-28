"""Konten sperren, letzte Anmeldung, inaktive Konten und Sitzungen (seit 1.18.0)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.repository import (
    LOGIN_DISABLED,
    LOGIN_INACTIVE,
    LOGIN_OK,
    LOGIN_WRONG,
    Repository,
)

from ..conftest import base_env, csrf_from, login, make_client

PW = "ein-erstes-langes-passwort"


def sign_in(client: TestClient, username: str, password: str = PW, agent: str = "Testbrowser"):
    page = client.get("/login")
    return client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": csrf_from(page.text)},
        headers={"user-agent": agent},
        follow_redirects=False,
    )


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    assert login(client).status_code == 303
    return client


@pytest.fixture
def other(admin: TestClient) -> Iterator[TestClient]:
    with TestClient(admin.app, base_url=str(admin.base_url)) as second:
        yield second


def admin_post(admin: TestClient, path: str, **data: str):
    page = admin.get("/admin/users")
    return admin.post(
        path, data={"csrf_token": csrf_from(page.text), **data}, follow_redirects=False
    )


def row(repository: Repository, name: str):
    return next(r for r in repository.user_rows() if r.username == name)


# --- Sperren ------------------------------------------------------------------------------------


def test_disable_ends_sessions_and_blocks_login(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("alice", PW, "user")
    assert sign_in(other, "alice").status_code == 303
    assert other.get("/", follow_redirects=False).status_code == 200

    done = admin_post(admin, "/admin/users/disable", username="alice", disabled="1")
    assert "msg=user_disabled" in done.headers["location"]
    assert other.get("/", follow_redirects=False).headers["location"].startswith("/login")
    assert row(repository, "alice").disabled
    assert row(repository, "alice").disabled_reason == "von einem Admin"

    refused = sign_in(other, "alice")
    assert refused.status_code == 401
    assert "Das Konto ist gesperrt" in refused.text
    # Wer das Passwort nicht kennt, erfährt nichts über die Sperre.
    wrong = sign_in(other, "alice", "falsches-langes-passwort")
    assert "Benutzername oder Passwort ist falsch" in wrong.text

    enabled = admin_post(admin, "/admin/users/disable", username="alice", disabled="0")
    assert "msg=user_enabled" in enabled.headers["location"]
    assert sign_in(other, "alice").status_code == 303
    log = admin.get("/admin/audit").text
    assert "Benutzer sperren" in log
    assert LOGIN_DISABLED in log


def test_last_active_admin_and_own_account_cannot_be_disabled(
    admin: TestClient, repository: Repository
) -> None:
    assert (
        admin_post(admin, "/admin/users/disable", username="admin", disabled="1").status_code == 400
    )
    with pytest.raises(ValueError, match="letzte aktive Admin"):
        repository.set_disabled("admin", True)
    repository.create_user("chef2", PW, "admin")
    repository.set_disabled("chef2", True)
    # Ein gesperrter Admin zählt nicht mit: admin bleibt der letzte aktive.
    with pytest.raises(ValueError, match="letzte aktive Admin"):
        repository.set_disabled("admin", True)


def test_users_page_shows_status_last_login_and_sessions(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("bob", PW, "user")
    page = admin.get("/admin/users").text
    assert "nie" in page
    sign_in(other, "bob")
    assert row(repository, "bob").last_login_at is not None
    assert row(repository, "bob").sessions == 1
    repository.set_disabled("bob", True, "Test")
    page = admin.get("/admin/users").text
    assert "gesperrt" in page
    assert "Freigeben" in page


# --- Inaktive Konten -------------------------------------------------------------------------


def test_inactive_account_is_disabled_at_next_login(tmp_path: Path) -> None:
    database = Database(tmp_path / "p.sqlite3")
    database.migrate()
    repository = Repository(database)
    repository.create_user("admin", PW)
    repository.create_user("carl", PW, "user")
    later = utc_now() + timedelta(days=31)

    assert repository.check_login("carl", PW, inactive_days=30)[1] == LOGIN_OK
    assert repository.check_login("carl", PW, inactive_days=30, now=later)[1] == LOGIN_INACTIVE
    assert repository.check_login("carl", PW)[1] == LOGIN_DISABLED
    assert (
        "30 Tagen"
        in next(r for r in repository.user_rows() if r.username == "carl").disabled_reason
    )
    # Admins sind ausgenommen.
    assert repository.check_login("admin", PW, inactive_days=30, now=later)[1] == LOGIN_OK
    # Freigeben startet die Frist neu.
    repository.set_disabled("carl", False)
    assert repository.check_login("carl", PW, inactive_days=30)[1] == LOGIN_OK
    assert repository.check_login("carl", "falsch-falsch-falsch")[1] == LOGIN_WRONG


def test_recent_login_keeps_account_active(tmp_path: Path) -> None:
    database = Database(tmp_path / "p.sqlite3")
    database.migrate()
    repository = Repository(database)
    repository.create_user("admin", PW)
    user = repository.create_user("dora", PW, "user")
    old = utc_now() - timedelta(days=100)
    with database.transaction() as conn:
        conn.execute(
            "UPDATE users SET created_at = ? WHERE id = ?", (to_db_timestamp(old), user.id)
        )
    repository.record_login(user, now=utc_now() - timedelta(days=2))
    assert repository.check_login("dora", PW, inactive_days=30)[1] == LOGIN_OK


def test_inactive_setting_applies_in_web(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "USER_INACTIVE_DAYS": "30"}
    settings = load_settings(env)
    database = Database(settings.database_path)
    database.migrate()
    repository = Repository(database)
    with make_client(settings) as client:
        assert login(client).status_code == 303
        user = repository.create_user("erik", PW, "user")
        old = to_db_timestamp(utc_now() - timedelta(days=40))
        with database.transaction() as conn:
            conn.execute("UPDATE users SET created_at = ? WHERE id = ?", (old, user.id))
        with TestClient(client.app, base_url=str(client.base_url)) as second:
            refused = sign_in(second, "erik")
        assert refused.status_code == 401
        assert "Das Konto ist gesperrt" in refused.text
        log = client.get("/admin/audit").text
        assert "inaktiv seit 30 Tagen" in log


# --- Sitzungen ---------------------------------------------------------------------------------


def test_admin_sees_and_ends_sessions(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("fritz", PW, "user")
    sign_in(other, "fritz", agent="Browser A")
    page = admin.get("/admin/users/sessions?username=fritz")
    assert page.status_code == 200
    assert "Browser A" in page.text
    session_id = re.search(r'name="session" value="(\d+)"', page.text).group(1)
    done = admin.post(
        "/admin/users/sessions/end",
        data={"csrf_token": csrf_from(page.text), "username": "fritz", "session": session_id},
        follow_redirects=False,
    )
    assert "msg=sessions_ended" in done.headers["location"]
    assert other.get("/", follow_redirects=False).headers["location"].startswith("/login")
    assert "Sitzungen beenden" in admin.get("/admin/audit").text
    assert admin.get("/admin/users/sessions?username=gibtsnicht").status_code == 404


def test_user_ends_own_other_sessions(admin: TestClient, repository: Repository) -> None:
    repository.create_user("gina", PW, "viewer")
    with (
        TestClient(admin.app, base_url=str(admin.base_url)) as first,
        TestClient(admin.app, base_url=str(admin.base_url)) as second,
    ):
        sign_in(first, "gina", agent="Laptop")
        sign_in(second, "gina", agent="Telefon")
        account = first.get("/account")
        assert "Laptop" in account.text
        assert "Telefon" in account.text
        assert "diese Sitzung" in account.text
        done = first.post(
            "/account/sessions/end",
            data={"csrf_token": csrf_from(account.text)},
            follow_redirects=False,
        )
        # Auch Nur-Lesen darf die eigenen Sitzungen beenden.
        assert "msg=sessions_ended" in done.headers["location"]
        assert first.get("/", follow_redirects=False).status_code == 200
        assert second.get("/", follow_redirects=False).headers["location"].startswith("/login")


def test_session_list_never_shows_tokens(admin: TestClient, repository: Repository) -> None:
    page = admin.get("/admin/users/sessions?username=admin").text
    assert "diese Sitzung" in page
    for token in admin.cookies.values():
        assert token not in page


# --- Funde des Sicherheits-Reviews --------------------------------------------------------------


def test_migration_starts_inactivity_clock_at_upgrade(tmp_path: Path) -> None:
    """Fund F: Bestandskonten ohne letzte Anmeldung werden nach dem Update nicht sofort gesperrt."""
    import sqlite3
    from contextlib import closing

    from infraportal import db as db_module

    path = tmp_path / "alt.sqlite3"
    with closing(sqlite3.connect(path)) as conn:
        for statements in db_module._MIGRATIONS[:11]:
            for statement in db_module._split_statements(statements):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 11")
        old = to_db_timestamp(utc_now() - timedelta(days=400))
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at, role)"
            " VALUES (?, 'x', ?, 'user')",
            ("altkonto", old),
        )
        conn.commit()
    database = Database(path)
    database.migrate()
    repository = Repository(database)
    repository.set_password("altkonto", PW)
    assert repository.check_login("altkonto", PW, inactive_days=90)[1] == LOGIN_OK


def test_disabled_admin_can_be_deleted_and_demoted(repository: Repository) -> None:
    """Fund G: Der letzte *aktive* Admin ist geschützt, ein gesperrter Admin nicht."""
    repository.create_user("admin", PW)
    repository.create_user("alt1", PW, "admin")
    repository.create_user("alt2", PW, "admin")
    repository.set_disabled("alt1", True)
    repository.set_disabled("alt2", True)
    repository.set_role("alt1", "user")
    repository.delete_user("alt2")
    assert repository.list_users() == ["admin", "alt1"]

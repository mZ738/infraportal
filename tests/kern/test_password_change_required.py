"""Passwortänderung bei der nächsten Anmeldung verlangen (seit 1.18.0)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from infraportal.__main__ import main
from infraportal.repository import Repository

from ..conftest import csrf_from, login

PW = "ein-erstes-langes-passwort"
NEW_PW = "ein-ganz-neues-langes-passwort"


def sign_in(client: TestClient, username: str, password: str):
    return client.post(
        "/login",
        data={
            "username": username,
            "password": password,
            "csrf_token": csrf_from(client.get("/login").text),
        },
        follow_redirects=False,
    )


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    assert login(client).status_code == 303
    return client


@pytest.fixture
def other(admin: TestClient) -> Iterator[TestClient]:
    second = TestClient(admin.app, base_url=str(admin.base_url))
    with second:
        yield second


def admin_post(admin: TestClient, path: str, **data: str):
    page = admin.get("/admin/users")
    return admin.post(
        path, data={"csrf_token": csrf_from(page.text), **data}, follow_redirects=False
    )


def test_new_user_with_flag_is_sent_to_account_page(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    done = admin_post(
        admin, "/admin/users/new", username="neu", password=PW, role="user", must_change="1"
    )
    assert done.status_code == 303
    assert "muss Passwort ändern" in admin.get("/admin/users").text

    response = sign_in(other, "neu", PW)
    assert response.headers["location"] == "/account?msg=password_change_required"
    # Jede andere Seite führt zurück zur Konto-Seite, auch Anwendungen und POSTs.
    for path in ("/", "/certmanager/", "/firewall/", "/suggestions", "/info"):
        blocked = other.get(path, follow_redirects=False)
        assert blocked.status_code == 303, path
        assert blocked.headers["location"] == "/account?msg=password_change_required"
    account = other.get("/account")
    assert account.status_code == 200
    assert "Ein Admin hat verlangt" in account.text
    assert other.post("/firewall/servers", data={}, follow_redirects=False).status_code == 303

    changed = other.post(
        "/account/password",
        data={
            "csrf_token": csrf_from(account.text),
            "current": PW,
            "new": NEW_PW,
            "repeat": NEW_PW,
        },
        follow_redirects=False,
    )
    assert changed.headers["location"] == "/account?msg=password_changed"
    assert other.get("/", follow_redirects=False).status_code == 200
    assert not next(r for r in repository.user_rows() if r.username == "neu").must_change_password


def test_new_user_without_flag_is_not_blocked(admin: TestClient, other: TestClient) -> None:
    admin_post(admin, "/admin/users/new", username="frei", password=PW, role="user")
    assert sign_in(other, "frei", PW).headers["location"] == "/"
    assert other.get("/", follow_redirects=False).status_code == 200


def test_admin_password_reset_can_require_change(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("alice", PW, "user")
    admin_post(admin, "/admin/users/password", username="alice", password=NEW_PW, must_change="1")
    assert sign_in(other, "alice", NEW_PW).headers["location"].startswith("/account?msg=")
    admin_post(admin, "/admin/users/password", username="alice", password=PW)
    assert not next(r for r in repository.user_rows() if r.username == "alice").must_change_password


def test_toggle_applies_to_running_session(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("bob", PW, "user")
    assert sign_in(other, "bob", PW).headers["location"] == "/"
    done = admin_post(admin, "/admin/users/must-change", username="bob", required="1")
    assert "msg=must_change_set" in done.headers["location"]
    assert other.get("/", follow_redirects=False).headers["location"].startswith("/account")
    cleared = admin_post(admin, "/admin/users/must-change", username="bob", required="0")
    assert "msg=must_change_cleared" in cleared.headers["location"]
    assert other.get("/", follow_redirects=False).status_code == 200
    log = admin.get("/admin/audit").text
    assert "Passwortänderung verlangen" in log


def test_admin_cannot_flag_own_account(admin: TestClient) -> None:
    response = admin_post(admin, "/admin/users/must-change", username="admin", required="1")
    assert response.status_code == 400
    assert admin.get("/", follow_redirects=False).status_code == 200


def test_logout_stays_possible(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("carl", PW, "user", must_change_password=True)
    sign_in(other, "carl", PW)
    page = other.get("/account")
    out = other.post("/logout", data={"csrf_token": csrf_from(page.text)}, follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"].startswith("/login")


def test_static_files_and_health_stay_reachable(
    admin: TestClient, other: TestClient, repository: Repository
) -> None:
    repository.create_user("dora", PW, "user", must_change_password=True)
    sign_in(other, "dora", PW)
    assert other.get("/healthz").status_code == 200
    assert other.get("/-/static/style.css").status_code == 200


def test_cli_flags(
    settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(settings.database_path))
    monkeypatch.setenv("NEUES_PW", PW)
    assert (
        main(
            [
                "create-user",
                "erik",
                "--role",
                "user",
                "--password-env",
                "NEUES_PW",
                "--must-change-password",
            ]
        )
        == 0
    )
    assert main(["list-users"]) == 0
    assert "erik (user, muss Passwort ändern)" in capsys.readouterr().out
    assert main(["require-password-change", "erik", "--off"]) == 0
    assert main(["list-users"]) == 0
    assert "erik (user)" in capsys.readouterr().out
    assert main(["require-password-change", "erik"]) == 0
    assert main(["set-password", "erik", "--password-env", "NEUES_PW"]) == 0
    assert main(["list-users"]) == 0
    assert "erik (user)\n" in capsys.readouterr().out

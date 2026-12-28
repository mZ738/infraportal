"""Ersteinrichtung: den ersten Admin anlegen, mit Einmal-Code."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.__main__ import main
from infraportal.audit import AuditLog
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.repository import ROLE_ADMIN, Repository
from infraportal.setup_code import clear_code, code_path, ensure_code, normalize_code

from ..conftest import TEST_PASSWORD, base_env, csrf_from, make_client


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    values = base_env(tmp_path)
    del values["BOOTSTRAP_ADMIN_USERNAME"]
    del values["BOOTSTRAP_ADMIN_PASSWORD"]
    return values


@pytest.fixture
def client(env: dict[str, str]) -> Iterator[TestClient]:
    with make_client(load_settings(env)) as test_client:
        yield test_client


def code_of(env: dict[str, str]) -> str:
    return code_path(Path(env["DATABASE_PATH"])).read_text(encoding="ascii").strip()


def submit(client: TestClient, env: dict[str, str], **fields: str):
    page = client.get("/setup")
    data = {
        "csrf_token": csrf_from(page.text),
        "code": code_of(env),
        "username": "chefin",
        "password": TEST_PASSWORD,
        "repeat": TEST_PASSWORD,
    }
    data.update(fields)
    return client.post("/setup", data=data, follow_redirects=False)


def repository(env: dict[str, str]) -> Repository:
    return Repository(Database(Path(env["DATABASE_PATH"])))


@pytest.mark.parametrize("path", ["/", "/firewall/", "/certmanager/", "/login", "/admin/users"])
def test_every_way_leads_to_setup_first(client: TestClient, path: str) -> None:
    page = client.get(path)
    assert page.status_code == 200
    assert "Ersteinrichtung" in page.text
    assert str(page.url).endswith("/setup")


def test_setup_creates_admin_and_signs_in(client: TestClient, env: dict[str, str]) -> None:
    response = submit(client, env)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert client.get("/admin/users").status_code == 200
    rows = repository(env).user_rows()
    assert [(row.username, row.role) for row in rows] == [("chefin", ROLE_ADMIN)]


def test_code_is_gone_and_page_closed_afterwards(client: TestClient, env: dict[str, str]) -> None:
    code = code_of(env)
    assert submit(client, env).status_code == 303
    assert not code_path(Path(env["DATABASE_PATH"])).exists()
    with TestClient(client.app, base_url=str(client.base_url)) as other:
        assert str(other.get("/setup").url).endswith("/login")
        token = csrf_from(other.get("/login").text)
        second = other.post(
            "/setup",
            data={
                "csrf_token": token,
                "code": code,
                "username": "angreifer",
                "password": TEST_PASSWORD,
                "repeat": TEST_PASSWORD,
            },
            follow_redirects=False,
        )
    assert second.headers["location"] == "/login"
    assert repository(env).list_users() == ["chefin"]


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({"code": "0000-0000-0000-0000"}, "Einrichtungscode stimmt nicht"),
        ({"code": ""}, "Einrichtungscode stimmt nicht"),
        ({"repeat": "etwas-anderes-hier"}, "stimmen nicht"),
        ({"password": "kurz", "repeat": "kurz"}, "mindestens 15"),
        ({"username": "x"}, "3 bis 64"),
    ],
)
def test_invalid_input_creates_nobody(
    client: TestClient, env: dict[str, str], fields: dict[str, str], text: str
) -> None:
    response = submit(client, env, **fields)
    assert response.status_code == 400
    assert text in response.text
    assert repository(env).list_users() == []


def test_setup_needs_csrf(client: TestClient, env: dict[str, str]) -> None:
    response = client.post(
        "/setup",
        data={
            "code": code_of(env),
            "username": "chefin",
            "password": TEST_PASSWORD,
            "repeat": TEST_PASSWORD,
        },
    )
    assert response.status_code == 403
    assert repository(env).list_users() == []


def test_guessing_the_code_is_throttled(client: TestClient, env: dict[str, str]) -> None:
    for _ in range(5):
        assert submit(client, env, code="falsch").status_code == 400
    assert submit(client, env).status_code == 429
    assert repository(env).list_users() == []


def test_code_is_case_insensitive_and_tolerates_spaces(
    client: TestClient, env: dict[str, str]
) -> None:
    assert submit(client, env, code=f"  {code_of(env).upper()} ").status_code == 303


def test_attempts_are_in_the_audit_log_without_secrets(
    client: TestClient, env: dict[str, str]
) -> None:
    code = code_of(env)
    submit(client, env, code="falsch")
    submit(client, env)
    log = AuditLog(Database(Path(env["DATABASE_PATH"])))
    entries = log.entries()
    assert [(e.action, e.outcome) for e in entries][:2] == [
        ("Ersteinrichtung", "ok"),
        ("Ersteinrichtung", "falscher Code"),
    ]
    assert code not in repr(entries)
    assert TEST_PASSWORD not in repr(entries)


def test_code_survives_restart_and_is_logged(
    env: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    settings = load_settings(env)
    with make_client(settings):
        first = code_of(env)
    with caplog.at_level("WARNING"), make_client(settings):
        assert code_of(env) == first
    assert f"Einrichtungscode: {first}" in caplog.text


def test_existing_users_need_no_setup(tmp_path: Path) -> None:
    with make_client(load_settings(base_env(tmp_path))) as client:
        assert not code_path(tmp_path / "portal.sqlite3").exists()
        assert str(client.get("/setup").url).endswith("/login")


def test_stale_code_is_removed_when_users_exist(tmp_path: Path) -> None:
    ensure_code(code_path(tmp_path / "portal.sqlite3"))
    with make_client(load_settings(base_env(tmp_path))):
        assert not code_path(tmp_path / "portal.sqlite3").exists()


def test_only_one_of_two_parallel_setups_wins(env: dict[str, str]) -> None:
    database = Database(Path(env["DATABASE_PATH"]))
    database.migrate()
    results: list[object] = []

    def attempt(name: str) -> None:
        results.append(Repository(database).create_first_admin(name, TEST_PASSWORD))

    threads = [threading.Thread(target=attempt, args=(name,)) for name in ("erste", "zweite")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(1 for result in results if result is not None) == 1
    assert len(Repository(database).list_users()) == 1


def test_code_format() -> None:
    assert normalize_code(" AB-Cd ") == "ab-cd"


def test_ensure_code_keeps_existing_and_replaces_empty(tmp_path: Path) -> None:
    path = tmp_path / "unter" / "setup-code.txt"
    code = ensure_code(path)
    assert re.fullmatch(r"[0-9a-f]{4}(-[0-9a-f]{4}){3}", code)
    assert ensure_code(path) == code
    path.write_text("", encoding="ascii")
    assert ensure_code(path) != ""
    clear_code(path)
    clear_code(path)


def test_setup_code_command(
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_PATH", env["DATABASE_PATH"])
    assert main(["setup-code"]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed == code_of(env)
    repository(env).create_user("chefin", TEST_PASSWORD)
    assert main(["setup-code"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "abgeschlossen" in captured.err


def test_installer_creates_no_admin() -> None:
    root = Path(__file__).parent.parent.parent / "deploy" / "windows-iis"
    installer = (root / "install.ps1").read_text(encoding="utf-8-sig")
    assert "AdminUserName" not in installer
    assert "setup-code" in installer

"""Rollen, Benutzerverwaltung, Änderungsprotokoll und Sitzungs-Limits."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.__main__ import main
from infraportal.audit import AuditLog
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository, User

from ..conftest import TEST_PASSWORD, base_env, csrf_from, load_settings_api, make_client

OTHER_PASSWORD = "ein-zweites-langes-passwort"
API_TOKEN = "s" * 40


def sign_in(client: TestClient, username: str, password: str):
    page = client.get("/login")
    return client.post(
        "/login",
        data={"csrf_token": csrf_from(page.text), "username": username, "password": password},
        follow_redirects=False,
    )


def post_form(client: TestClient, page_url: str, action: str, **fields: str):
    page = client.get(page_url)
    return client.post(
        action, data={"csrf_token": csrf_from(page.text), **fields}, follow_redirects=False
    )


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {**base_env(tmp_path), "API_TOKEN": API_TOKEN}


@pytest.fixture
def repository(env: dict[str, str]) -> Repository:
    database = Database(load_settings_api(env).database_path)
    database.migrate()
    return Repository(database)


@pytest.fixture
def audit(env: dict[str, str]) -> AuditLog:
    return AuditLog(Database(load_settings_api(env).database_path))


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with make_client(load_settings_api(env)) as client:
        assert sign_in(client, "admin", TEST_PASSWORD).status_code == 303
        yield client


@pytest.fixture
def viewer(admin: TestClient, repository: Repository) -> Iterator[TestClient]:
    repository.create_user("leser", OTHER_PASSWORD, ROLE_VIEWER)
    with TestClient(admin.app, base_url=str(admin.base_url)) as client:
        assert sign_in(client, "leser", OTHER_PASSWORD).status_code == 303
        yield client


@pytest.fixture
def normal(admin: TestClient, repository: Repository) -> Iterator[TestClient]:
    repository.create_user("nutzer", OTHER_PASSWORD, ROLE_USER)
    with TestClient(admin.app, base_url=str(admin.base_url)) as client:
        assert sign_in(client, "nutzer", OTHER_PASSWORD).status_code == 303
        yield client


# --- Rollen im Datenbestand ---


def test_first_user_becomes_admin_later_users_not(repository: Repository) -> None:
    assert repository.create_user("erster", TEST_PASSWORD).role == ROLE_ADMIN
    assert repository.create_user("zweiter", TEST_PASSWORD).role == ROLE_USER


def test_migration_makes_oldest_user_admin(tmp_path: Path) -> None:
    from infraportal import db as db_module

    path = tmp_path / "alt.sqlite3"
    with closing(sqlite3.connect(path)) as conn:
        for statements in db_module._MIGRATIONS[:6]:
            for statement in db_module._split_statements(statements):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 6")
        now = to_db_timestamp(utc_now())
        for name in ("alt", "neu"):
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?, 'x', ?)",
                (name, now),
            )
        conn.commit()
    database = Database(path)
    database.migrate()
    assert [(row.username, row.role) for row in Repository(database).user_rows()] == [
        ("alt", ROLE_ADMIN),
        ("neu", ROLE_USER),
    ]


def test_last_admin_stays(repository: Repository) -> None:
    repository.create_user("chef", TEST_PASSWORD)
    repository.create_user("kollege", TEST_PASSWORD)
    with pytest.raises(ValueError, match="letzte Admin"):
        repository.set_role("chef", ROLE_USER)
    with pytest.raises(ValueError, match="letzte Admin"):
        repository.delete_user("chef")
    repository.set_role("kollege", ROLE_ADMIN)
    repository.set_role("chef", ROLE_USER)


def test_unknown_role_rejected(repository: Repository) -> None:
    with pytest.raises(ValueError, match="Unbekannte Rolle"):
        repository.create_user("chef", TEST_PASSWORD, "root")


def test_role_change_ends_sessions(repository: Repository) -> None:
    repository.create_user("chef", TEST_PASSWORD)
    user = repository.create_user("kollege", TEST_PASSWORD)
    token, _ = repository.create_session(user, timedelta(hours=1))
    repository.set_role("kollege", ROLE_VIEWER)
    assert repository.get_session(token) is None


# --- Nur-Lesen ---


@pytest.mark.parametrize(
    "path",
    [
        "/firewall/servers/new",
        "/certmanager/certificates/preview",
        "/suggestions/system/add",
        "/firewall/servers/1/delete",
    ],
)
def test_viewer_cannot_write_anywhere(viewer: TestClient, path: str, audit: AuditLog) -> None:
    response = viewer.post(path, data={"csrf_token": "egal"}, follow_redirects=False)
    assert response.status_code == 403
    assert "nur lesen" in response.text
    assert "content-security-policy" in response.headers
    entry = audit.entries(actor="leser")[0]
    assert (entry.action, entry.outcome) == (f"POST {path}", "abgewiesen")


def test_viewer_can_read_and_change_own_password(viewer: TestClient) -> None:
    for path in ("/", "/firewall/", "/certmanager/", "/suggestions", "/info", "/api"):
        page = viewer.get(path)
        assert page.status_code == 200
        assert 'class="read-only"' in page.text
    response = post_form(
        viewer,
        "/account",
        "/account/password",
        current=OTHER_PASSWORD,
        new="nochmal-ein-neues-passwort",
        repeat="nochmal-ein-neues-passwort",
    )
    assert response.status_code == 303


def test_viewer_keeps_his_own_account(viewer: TestClient, audit: AuditLog) -> None:
    """Seit 3.64.0: Darstellung und die eigenen Benachrichtigungen speichert auch „Nur-Lesen“."""
    theme = post_form(viewer, "/account", "/account/theme", theme="dark")
    assert theme.status_code == 303
    page = viewer.get("/account/notifications")
    assert 'action="/account/notifications/tasks"' in page.text
    saved = post_form(
        viewer, "/account/notifications", "/account/notifications/tasks", daily="1", assign="1"
    )
    assert saved.status_code == 303
    assert "notif_tasks_saved" in saved.headers["location"]
    assert not [e for e in audit.entries(actor="leser") if e.outcome == "abgewiesen"]
    # Die Anwendungen bleiben gesperrt.
    assert viewer.post("/firewall/servers/new", data={"csrf_token": "x"}).status_code == 403


def test_viewer_can_log_out(viewer: TestClient) -> None:
    page = viewer.get("/info")
    response = viewer.post(
        "/logout", data={"csrf_token": csrf_from(page.text)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert viewer.get("/info", follow_redirects=False).status_code == 303


def test_normal_user_may_write(normal: TestClient) -> None:
    page = normal.get("/systems/servers/new?back=firewall")
    response = normal.post(
        "/systems/servers/new?back=firewall",
        data={
            "csrf_token": csrf_from(page.text),
            "name": "web01.example.org",
            "ip_address": "10.0.10.5",
            "network": "10.0.10.0/24",
            "vlan": "",
            "products": "",
            "team": "Betrieb",
            "description": "",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert 'class="read-only"' not in normal.get("/firewall/").text


# --- Verwaltung ---


@pytest.mark.parametrize("path", ["/admin/users", "/admin/audit"])
def test_admin_pages_only_for_admins(
    normal: TestClient, viewer: TestClient, admin: TestClient, path: str
) -> None:
    assert normal.get(path).status_code == 403
    assert viewer.get(path).status_code == 403
    assert admin.get(path).status_code == 200


def test_admin_pages_redirect_without_login(env: dict[str, str]) -> None:
    with make_client(load_settings_api(env)) as client:
        assert client.get("/admin/users", follow_redirects=False).status_code == 303


def test_normal_user_cannot_post_admin(normal: TestClient, audit: AuditLog) -> None:
    page = normal.get("/account")
    response = normal.post(
        "/admin/users/role",
        data={"csrf_token": csrf_from(page.text), "username": "nutzer", "role": "admin"},
    )
    assert response.status_code == 403
    assert audit.entries(actor="nutzer")[0].outcome == "abgewiesen"


def test_admin_manages_users(admin: TestClient, repository: Repository, audit: AuditLog) -> None:
    response = post_form(
        admin,
        "/admin/users",
        "/admin/users/new",
        username="neuling",
        password=OTHER_PASSWORD,
        role="viewer",
    )
    assert response.status_code == 303
    assert repository.authenticate("neuling", OTHER_PASSWORD).role == ROLE_VIEWER

    post_form(admin, "/admin/users", "/admin/users/role", username="neuling", role="user")
    assert repository.authenticate("neuling", OTHER_PASSWORD).role == ROLE_USER

    changed = "ganz-neues-passwort-hier"
    post_form(admin, "/admin/users", "/admin/users/password", username="neuling", password=changed)
    assert repository.authenticate("neuling", changed) is not None

    post_form(admin, "/admin/users", "/admin/users/delete", username="neuling", confirm="1")
    assert "neuling" not in repository.list_users()

    actions = [entry.action for entry in audit.entries(actor="admin")]
    assert actions[:4] == [
        "Benutzer löschen",
        "Passwort setzen",
        "Rolle ändern",
        "Benutzer anlegen",
    ]
    assert audit.entries(actor="admin")[0].target == "neuling"


@pytest.mark.parametrize(
    ("action", "fields", "text"),
    [
        (
            "/admin/users/new",
            {"username": "x", "password": OTHER_PASSWORD, "role": "user"},
            "3 bis 64",
        ),
        (
            "/admin/users/new",
            {"username": "neu", "password": "kurz", "role": "user"},
            "mindestens 15",
        ),
        (
            "/admin/users/new",
            {"username": "neu", "password": OTHER_PASSWORD, "role": "root"},
            "Unbekannte Rolle",
        ),
        ("/admin/users/role", {"username": "admin", "role": "viewer"}, "eigene Konto"),
        ("/admin/users/delete", {"username": "ADMIN", "confirm": "1"}, "eigene Konto"),
        ("/admin/users/role", {"username": "gibtsnicht", "role": "user"}, "existiert nicht"),
    ],
)
def test_admin_errors_are_shown(
    admin: TestClient, action: str, fields: dict[str, str], text: str
) -> None:
    response = post_form(admin, "/admin/users", action, **fields)
    assert response.status_code == 400
    assert text in response.text


def test_admin_form_needs_csrf(admin: TestClient) -> None:
    response = admin.post("/admin/users/delete", data={"username": "admin"})
    assert response.status_code == 403


# --- Änderungsprotokoll ---


def test_login_results_are_logged_without_passwords(env: dict[str, str], audit: AuditLog) -> None:
    with make_client(load_settings_api(env)) as client:
        sign_in(client, "admin", "ein-falsches-passwort")
        sign_in(client, "admin", TEST_PASSWORD)
    entries = audit.entries(actor="admin")
    assert [(entry.action, entry.outcome) for entry in entries] == [
        ("Anmeldung", "ok"),
        ("Anmeldung", "fehlgeschlagen"),
    ]
    assert "falsches" not in repr(entries)


def test_writes_are_logged_with_path_only(admin: TestClient, audit: AuditLog) -> None:
    post_form(
        admin,
        "/systems/servers/new?back=firewall",
        "/systems/servers/new?back=firewall",
        name="geheimer-name",
        ip_address="10.0.10.5",
        network="10.0.10.0/24",
        vlan="",
        products="",
        team="",
        description="",
    )
    entry = audit.entries(actor="admin")[0]
    assert entry.action == "POST /systems/servers/new"
    assert "geheimer-name" not in repr(entry)


def test_api_writes_are_logged(admin: TestClient, audit: AuditLog) -> None:
    response = admin.post(
        "/api/v1/suggestions/system",
        headers={"Authorization": f"Bearer {API_TOKEN}"},
        content="server01.example.org\n",
    )
    assert response.status_code < 400
    # Seit 4.0.0 nennt der Eintrag den Client des Tokens.
    entry = audit.entries(actor="API-Token: test-voll")[0]
    assert entry.action == "POST /api/v1/suggestions/system"


def test_anonymous_post_is_not_logged(env: dict[str, str], audit: AuditLog) -> None:
    with make_client(load_settings_api(env)) as client:
        client.post("/systems/servers/new?back=firewall", data={}, follow_redirects=False)
    assert audit.entries() == []


def test_audit_page_filters_and_escapes(admin: TestClient, audit: AuditLog) -> None:
    audit.record("<b>böse</b>", "192.0.2.4", "Test")
    page = admin.get("/admin/audit")
    assert "&lt;b&gt;böse" in page.text
    filtered = admin.get("/admin/audit", params={"actor": "gibtsnicht"})
    assert "Keine Einträge" in filtered.text


def test_audit_page_has_pages(admin: TestClient, audit: AuditLog) -> None:
    for number in range(205):
        audit.record("massen", "192.0.2.4", f"Aktion {number}")
    page = admin.get("/admin/audit", params={"actor": "massen"})
    assert "Aktion 204" in page.text
    assert '<nav class="pager" aria-label="Seiten des Änderungsprotokolls">' in page.text
    assert 'href="/admin/audit?actor=massen&amp;page=2" rel="next"' in page.text
    older = admin.get("/admin/audit", params={"actor": "massen", "page": "2"})
    assert "Aktion 0<" in older.text
    assert 'rel="next"' not in older.text


def test_audit_filters(admin: TestClient, audit: AuditLog) -> None:
    audit.record("anna", "192.0.2.4", "Benutzer löschen", target="bernd")
    audit.record("anna", "192.0.2.4", "Passwort ändern", outcome="abgelehnt")
    audit.record("carl", "192.0.2.5", "AD-Berechtigungen: tenant", target="Mandant 50%_A")

    def actions(**params: str) -> list[str]:
        page = admin.get("/admin/audit", params=params).text
        return [
            cell.split("<", 1)[0] for cell in page.split('<td data-label="Was" class="mono">')[1:]
        ]

    assert actions(actor="ANNA") == ["Passwort ändern", "Benutzer löschen"]
    assert actions(outcome="abgelehnt") == ["Passwort ändern"]
    # Freitext in Aktion und Ziel; % und _ zählen als Zeichen, nicht als Platzhalter.
    assert actions(q="bernd") == ["Benutzer löschen"]
    assert actions(q="50%_a") == ["AD-Berechtigungen: tenant"]
    assert actions(q="5_%") == []
    today = admin.get("/admin/audit").text
    assert '<option value="abgelehnt">abgelehnt</option>' in today
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    day = datetime.now(ZoneInfo("Europe/Berlin")).date()  # Anzeigezeitzone der Tests
    assert len(actions(since=day.isoformat(), until=day.isoformat())) >= 3
    assert actions(until=(day - timedelta(days=2)).isoformat()) == []
    # Seit 3.41.1 TT.MM.JJJJ; ein alter Link mit JJJJ-MM-TT zeigt das Feld umgerechnet.
    german = day.strftime("%d.%m.%Y")
    assert len(actions(since=german, until=german)) >= 3
    old_link = admin.get("/admin/audit", params={"since": day.isoformat()}).text
    assert f'name="since" value="{german}"' in old_link
    assert 'type="date"' not in old_link
    reset = admin.get("/admin/audit", params={"actor": "anna"}).text
    assert '<a class="button" href="/admin/audit">Filter zurücksetzen</a>' in reset


def test_audit_filter_errors_at_fields(admin: TestClient) -> None:
    bad = admin.get("/admin/audit", params={"since": "gestern"})
    assert bad.status_code == 400
    assert '<a href="#audit-since">Datum als TT.MM.JJJJ' in bad.text
    assert 'aria-describedby="audit-since-error"' in bad.text
    reversed_range = admin.get(
        "/admin/audit", params={"since": "2026-11-10", "until": "2026-11-01"}
    )
    assert '<a href="#audit-until">Bis liegt vor Von.</a>' in reversed_range.text


def test_old_audit_entries_are_pruned(env: dict[str, str]) -> None:
    database = Database(load_settings_api(env).database_path)
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
            " VALUES (?, 'alt', '', 'x', '', 'ok')",
            (to_db_timestamp(utc_now() - timedelta(days=40)),),
        )
    AuditLog(database, retention_days=30).record("neu", "", "y")
    log = AuditLog(database)
    assert [entry.actor for entry in log.entries()] == ["neu"]


# --- Sitzungen ---


def age_session(repository: Repository, minutes: int) -> None:
    moment = to_db_timestamp(utc_now() - timedelta(minutes=minutes))
    with repository._db.transaction() as conn:
        conn.execute("UPDATE sessions SET last_seen_at = ?", (moment,))


def test_idle_session_ends(repository: Repository) -> None:
    user = repository.create_user("chef", TEST_PASSWORD)
    token, _ = repository.create_session(user, timedelta(hours=8))
    idle = timedelta(minutes=30)
    age_session(repository, 29)
    assert repository.get_session(token, idle=idle) is not None
    # Die Aktivität hat die Uhr zurückgesetzt.
    assert repository.get_session(token, idle=timedelta(minutes=1)) is not None
    age_session(repository, 31)
    assert repository.get_session(token, idle=idle) is None
    # Beendet, nicht nur abgewiesen.
    assert repository.get_session(token) is None


def test_absolute_limit_holds_despite_activity(repository: Repository) -> None:
    user = repository.create_user("chef", TEST_PASSWORD)
    token, _ = repository.create_session(user, timedelta(seconds=-1))
    assert repository.get_session(token, idle=timedelta(minutes=30)) is None


def test_session_settings_defaults(env: dict[str, str]) -> None:
    settings = load_settings_api(env)
    assert (settings.session_ttl_hours, settings.session_idle_minutes) == (8, 30)
    assert settings.audit_retention_days == 365


def test_user_properties() -> None:
    assert User(1, "a", ROLE_ADMIN).is_admin
    assert User(1, "a", ROLE_USER).can_write
    assert not User(1, "a", ROLE_VIEWER).can_write


# --- Kommandozeile ---


def test_role_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "portal.sqlite3"))
    monkeypatch.setenv("PORTAL_PW", TEST_PASSWORD)
    assert main(["create-user", "chef", "--password-env", "PORTAL_PW"]) == 0
    assert main(["create-user", "leser", "--password-env", "PORTAL_PW", "--role", "viewer"]) == 0
    assert main(["set-role", "leser", "user"]) == 0
    assert main(["set-role", "chef", "viewer"]) == 2
    assert "letzte Admin" in capsys.readouterr().err
    assert main(["list-users"]) == 0
    assert capsys.readouterr().out.splitlines() == ["chef (admin)", "leser (user)"]

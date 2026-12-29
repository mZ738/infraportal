"""Seit 4.0.0: API-Tokens je Client."""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import apitokens
from infraportal.audit import AuditLog
from infraportal.config import Settings, load_settings
from infraportal.db import Database, latest_schema_version, utc_now
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import key_env
from infraportal.secretstore import PREFIX, SecretBox, key_file_path, rotate_key
from infraportal.web import create_app

from ..conftest import (
    TEST_PASSWORD,
    add_api_token,
    base_env,
    csrf_from,
    login,
    token_store,
    undo_ticket_reference,
)

OLD_FULL = "alt-voll-" + "v" * 40
OLD_READ = "alt-lesen-" + "l" * 40
VALUE = "testwert-" + "a" * 40
OTHER = "testwert-" + "b" * 40
THIRD = "testwert-" + "c" * 40
FOURTH = "testwert-" + "d" * 40
MIGRATION = 113


def _settings(tmp_path: Path) -> Settings:
    return load_settings(base_env(tmp_path))


def _client(settings: Settings) -> TestClient:
    return TestClient(
        create_app(settings, start_scheduler=False), base_url="https://portal.example.test"
    )


def _auth(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def _undo_later(raw: sqlite3.Connection) -> None:
    """Spätere Migrationen zurück, damit sie beim erneuten Lauf nicht scheitern."""
    raw.execute("ALTER TABLE sap_package_items DROP COLUMN system")  # 117
    raw.execute("ALTER TABLE ticket_imports DROP COLUMN fields")  # 117
    for column in ("expires_on", "reminded"):  # 116
        raw.execute(f"ALTER TABLE user_devops_tokens DROP COLUMN {column}")
    raw.execute("ALTER TABLE maintenance_plan_silences DROP COLUMN target")  # 121
    for column in ("scope", "scope_team"):  # 121
        raw.execute(f"ALTER TABLE maintenance DROP COLUMN {column}")
    raw.execute("ALTER TABLE users DROP COLUMN start_page")  # 122
    raw.execute("DROP TABLE task_user_options")  # 125, 126
    raw.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
    for column in ("home_style", "accent", "motion"):  # 131
        raw.execute(f"ALTER TABLE users DROP COLUMN {column}")
    undo_ticket_reference(raw)  # 138


def _box(path: Path) -> SecretBox:
    return SecretBox(key_file_path(key_env(path)))


def _before_migration(path: Path, **old: str) -> Database:
    """Eine Datenbank auf dem Stand vor Migration 113, mit den alten Einstellungen ``old``."""
    database = Database(path)
    database.migrate()
    box = _box(path)
    raw = sqlite3.connect(path, isolation_level=None)
    raw.execute("DROP TABLE api_token_apps")
    raw.execute("DROP TABLE api_tokens")
    for key, value in old.items():
        raw.execute(
            "INSERT INTO app_settings (key, value, updated_at, updated_by)"
            " VALUES (?, ?, '2026-12-01T08:00:00Z', 'admin')",
            (key, box.encrypt(value)),
        )
    raw.execute(
        "INSERT INTO app_settings (key, value, updated_at, updated_by)"
        " VALUES ('BASE_URL', 'https://portal.example.test', '2026-12-01T08:00:00Z', 'a')"
    )
    _undo_later(raw)
    raw.execute(f"PRAGMA user_version = {MIGRATION - 1}")
    raw.close()
    return database


# --- Migration ---------------------------------------------------------------------------------


def test_migration_adopts_both_old_tokens(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = _before_migration(path, API_TOKEN=OLD_FULL, API_READ_TOKEN=OLD_READ)
    database.migrate()
    assert database.schema_version() == latest_schema_version() >= MIGRATION
    store = token_store(path)
    tokens = {token.origin: token for token in store.all()}
    assert set(tokens) == {"API_TOKEN", "API_READ_TOKEN"}
    full, read = tokens["API_TOKEN"], tokens["API_READ_TOKEN"]
    assert (full.client, full.kind, full.all_apps) == (
        "übernommen (API_TOKEN)",
        apitokens.KIND_READ_WRITE,
        True,
    )
    assert (read.client, read.kind, read.all_apps) == (
        "übernommen (API_READ_TOKEN)",
        apitokens.KIND_READ,
        True,
    )
    now = utc_now()
    for token in (full, read):
        assert token.inherited
        assert token.expires_at is not None
        assert timedelta(days=89, hours=23) < token.expires_at - now <= timedelta(days=90)
        assert token.usable(now)
    # Dieselben Werte wie vorher: Kein Skript braucht am Tag des Updates ein neues Token.
    assert store.reveal(full.id) == OLD_FULL
    assert store.reveal(read.id) == OLD_READ
    matched = store.match(OLD_READ)
    assert matched is not None
    assert matched.id == read.id
    with database.connect() as conn:
        left = {row["key"] for row in conn.execute("SELECT key FROM app_settings")}
        notes = conn.execute(
            "SELECT actor, target FROM audit_log WHERE action = 'API-Token übernehmen' ORDER BY id"
        ).fetchall()
    assert "BASE_URL" in left
    assert not {"API_TOKEN", "API_READ_TOKEN"} & left
    assert len(notes) == 2
    assert all(OLD_FULL not in row["target"] for row in notes)
    assert all(OLD_READ not in row["target"] for row in notes)
    assert AuditLog(database).verify().ok


def test_migration_runs_again_without_doubling(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = _before_migration(path, API_TOKEN=OLD_FULL)
    database.migrate()
    raw = sqlite3.connect(path, isolation_level=None)
    # Wie nach einem Rückweg mit halbem Stand: Einstellung wieder da, Token auch.
    raw.execute(
        "INSERT INTO app_settings (key, value, updated_at, updated_by)"
        " VALUES ('API_TOKEN', ?, '2026-12-01T08:00:00Z', 'admin')",
        (_box(path).encrypt(OLD_FULL),),
    )
    _undo_later(raw)
    raw.execute(f"PRAGMA user_version = {MIGRATION - 1}")
    raw.close()
    database.migrate()
    tokens = token_store(path).all()
    assert [token.origin for token in tokens] == ["API_TOKEN"]
    with database.connect() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action = 'API-Token übernehmen'"
            ).fetchone()[0]
            == 1
        )


def test_migration_without_old_tokens_leaves_the_api_off(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = _before_migration(path)
    database.migrate()
    assert token_store(path).all() == []
    assert not apitokens.has_tokens(database)


def test_adopted_tokens_keep_every_script_working(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _before_migration(settings.database_path, API_TOKEN=OLD_FULL, API_READ_TOKEN=OLD_READ)
    with _client(settings) as client:
        assert client.get("/api/v1/overview", headers=_auth(OLD_READ)).status_code == 200
        assert client.get("/api/v1/overview", headers=_auth(OLD_FULL)).status_code == 200
        body = b"Sachgebiet Nord\n"
        sent = client.post("/api/v1/suggestions/team", content=body, headers=_auth(OLD_FULL))
        assert sent.status_code == 200
        refused = client.post("/api/v1/suggestions/team", content=body, headers=_auth(OLD_READ))
        assert refused.status_code == 403


# --- Speicher ----------------------------------------------------------------------------------


def test_value_is_stored_encrypted_and_can_be_shown_again(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    store = token_store(path)
    token, value = store.create("inventar-skript", apitokens.KIND_WRITE, ["systems"], None, "admin")
    assert len(value) >= 60
    assert store.reveal(token.id) == value
    raw = sqlite3.connect(path)
    stored = raw.execute("SELECT secret FROM api_tokens").fetchone()[0]
    raw.close()
    assert stored.startswith(PREFIX)
    assert value not in stored
    assert value.encode() not in path.read_bytes()


def test_store_rules(tmp_path: Path) -> None:
    store = token_store(tmp_path / "portal.sqlite3")
    store.create("inventar-skript", apitokens.KIND_READ, ["systems"], None, "admin")
    with pytest.raises(apitokens.TokenError) as doubled:
        store.create("Inventar-Skript", apitokens.KIND_READ, ["systems"], None, "admin")
    assert doubled.value.field == "client"
    with pytest.raises(apitokens.TokenError) as no_apps:
        store.create("anderes", apitokens.KIND_READ, [], None, "admin")
    assert no_apps.value.field == "apps"
    with pytest.raises(apitokens.TokenError) as kind:
        store.create("anderes", "alles", ["systems"], None, "admin")
    assert kind.value.field == "kind"
    with pytest.raises(apitokens.TokenError):
        store.create("  ", apitokens.KIND_READ, ["systems"], None, "admin")


def test_match_revoke_delete(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    store = token_store(path)
    token = add_api_token(path, VALUE, client="inventar-skript", apps=["systems"])
    add_api_token(path, OTHER, client="lizenz-skript", apps=["licenses"])
    found = store.match(VALUE)
    assert found is not None
    assert found.client == "inventar-skript"
    assert store.match(VALUE[:-1]) is None
    assert store.match("") is None
    assert store.match(None) is None
    assert store.revoke(token.id, "admin")
    assert not store.revoke(token.id, "admin")
    revoked = store.match(VALUE)
    assert revoked is not None
    assert revoked.state(utc_now()) == apitokens.STATE_REVOKED
    assert store.delete(token.id)
    assert store.match(VALUE) is None
    assert [item.client for item in store.all()] == ["lizenz-skript"]


def test_states_and_expiry_input() -> None:
    now = utc_now()
    assert apitokens.check_expiry("", now) is None
    assert apitokens.check_expiry("365", now) == now + timedelta(days=365)
    for bad in ("0", "-1", "abc", "99999", "\uff11\uff12"):
        with pytest.raises(apitokens.TokenError):
            apitokens.check_expiry(bad, now)
    assert apitokens.DEFAULT_EXPIRY_DAYS == 365
    assert apitokens.WARN_DAYS == 14
    assert apitokens.LEGACY_EXPIRY_DAYS == 90


def test_key_rotation_covers_the_tokens(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    token = add_api_token(path, VALUE, client="inventar-skript")
    raw = sqlite3.connect(path)
    before = raw.execute("SELECT secret FROM api_tokens").fetchone()[0]
    raw.close()
    rotation = rotate_key(key_file_path(key_env(path)), path)
    assert rotation.values == 1
    raw = sqlite3.connect(path)
    after = raw.execute("SELECT secret FROM api_tokens").fetchone()[0]
    raw.close()
    assert after != before
    assert token_store(path).reveal(token.id) == VALUE


# --- Prüfung je Aufruf ---------------------------------------------------------------------------


def test_api_is_off_without_any_token(tmp_path: Path) -> None:
    with _client(_settings(tmp_path)) as client:
        response = client.get("/api/v1/overview", headers=_auth(VALUE))
        assert response.status_code == 404
        assert response.json()["code"] == "api_disabled"


def test_token_is_limited_to_its_applications(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    add_api_token(settings.database_path, VALUE, client="inventar-skript", apps=["systems"])
    add_api_token(settings.database_path, OTHER, client="dashboard", apps=[apitokens.SCOPE_PORTAL])
    with _client(settings) as client:
        assert client.get("/api/v1/systems", headers=_auth(VALUE)).status_code == 200
        for path in ("/api/v1/firewall/servers", "/api/v1/overview"):
            refused = client.get(path, headers=_auth(VALUE))
            assert refused.status_code == 403, path
            assert refused.json()["code"] == "token_scope"
        assert client.get("/api/v1/overview", headers=_auth(OTHER)).status_code == 200
        assert client.get("/api/v1/systems", headers=_auth(OTHER)).status_code == 403


def test_three_kinds(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.database_path
    values = {
        apitokens.KIND_READ: "testwert-" + "r" * 40,
        apitokens.KIND_WRITE: "testwert-" + "w" * 40,
        apitokens.KIND_READ_WRITE: "testwert-" + "x" * 40,
    }
    for kind, value in values.items():
        add_api_token(path, value, client=f"client-{kind}", kind=kind, apps=["systems"])
    expected = {
        apitokens.KIND_READ: (200, 403),
        apitokens.KIND_WRITE: (403, 422),
        apitokens.KIND_READ_WRITE: (200, 422),
    }
    with _client(settings) as client:
        for kind, (read_status, write_status) in expected.items():
            headers = _auth(values[kind])
            read = client.get("/api/v1/systems", headers=headers)
            assert read.status_code == read_status, kind
            # Ein leeres Objekt ist keine gültige Meldung: 422 heißt, das Token war zugelassen.
            write = client.post("/api/v1/systems/state", json={}, headers=headers)
            assert write.status_code == write_status, kind
            for response in (read, write):
                if response.status_code == 403:
                    assert response.json()["code"] == "token_kind"


def test_expired_revoked_and_wrong_tokens(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.database_path
    now = utc_now()
    add_api_token(path, VALUE, client="abgelaufen", expires_at=now - timedelta(minutes=1))
    revoked = add_api_token(path, OTHER, client="gesperrt")
    token_store(path).revoke(revoked.id, "admin")
    add_api_token(
        path, "testwert-" + "g" * 40, client="gilt-noch", expires_at=now + timedelta(days=1)
    )
    with _client(settings) as client:
        expired = client.get("/api/v1/overview", headers=_auth(VALUE))
        assert (expired.status_code, expired.json()["code"]) == (401, "token_expired")
        gone = client.get("/api/v1/overview", headers=_auth(OTHER))
        assert (gone.status_code, gone.json()["code"]) == (401, "token_revoked")
        wrong = client.get("/api/v1/overview", headers=_auth("falsch-" + "f" * 40))
        assert (wrong.status_code, wrong.json()["code"]) == (401, "token_invalid")
        assert wrong.headers["www-authenticate"] == "Bearer"
        missing = client.get("/api/v1/overview")
        assert (missing.status_code, missing.json()["code"]) == (401, "token_invalid")
        valid = client.get("/api/v1/overview", headers=_auth("testwert-" + "g" * 40))
        assert valid.status_code == 200


def test_expired_token_does_not_lock_its_client_out(tmp_path: Path) -> None:
    """Ein abgelaufenes Token ist kein Rateversuch: Zwölf Aufrufe sperren die Adresse nicht."""
    settings = _settings(tmp_path)
    path = settings.database_path
    add_api_token(path, VALUE, client="abgelaufen", expires_at=utc_now() - timedelta(days=1))
    add_api_token(path, OTHER, client="gilt")
    with _client(settings) as client:
        for _ in range(12):
            assert client.get("/api/v1/overview", headers=_auth(VALUE)).status_code == 401
        assert client.get("/api/v1/overview", headers=_auth(OTHER)).status_code == 200


def test_audit_names_the_client_and_last_use_is_kept(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.database_path
    token = add_api_token(path, VALUE, client="inventar-skript", apps=[apitokens.SCOPE_PORTAL])
    assert token.last_used_at is None
    with _client(settings) as client:
        sent = client.post(
            "/api/v1/suggestions/team", content=b"Sachgebiet Nord\n", headers=_auth(VALUE)
        )
        assert sent.status_code == 200
    with Database(path).connect() as conn:
        rows = conn.execute("SELECT actor, action, target FROM audit_log").fetchall()
    actors = {row["actor"] for row in rows if row["action"].startswith("POST /api/v1/")}
    assert actors == {"API-Token: inventar-skript"}
    assert all(VALUE not in f"{row['actor']} {row['action']} {row['target']}" for row in rows)
    used = token_store(path).get(token.id)
    assert used is not None
    assert used.last_used_at is not None


def test_no_token_value_in_the_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    settings = _settings(tmp_path)
    add_api_token(settings.database_path, VALUE, client="inventar-skript", apps=["systems"])
    wrong = "falsch-" + "f" * 40
    with caplog.at_level(logging.DEBUG), _client(settings) as client:
        client.get("/api/v1/systems", headers=_auth(VALUE))
        client.get("/api/v1/overview", headers=_auth(VALUE))
        client.get("/api/v1/systems", headers=_auth(wrong))
    text = caplog.text
    assert VALUE not in text
    assert wrong not in text
    assert "inventar-skript" in text


# --- Seite „API“, Reiter „Tokens“ -------------------------------------------------------------


def _audit(path: Path) -> list[tuple[str, str, str]]:
    with Database(path).connect() as conn:
        return [
            (row["actor"], row["action"], row["target"])
            for row in conn.execute("SELECT actor, action, target FROM audit_log ORDER BY id")
        ]


def _create(http: TestClient, csrf: str, **fields: str):
    data = {
        "csrf_token": csrf,
        "client": "inventar-skript",
        "kind": apitokens.KIND_WRITE,
        "expires_days": "365",
        "app-systems": "1",
        "app-licenses": "1",
    }
    data.update(fields)
    return http.post("/admin/api-tokens", data=data, follow_redirects=False)


def test_admin_creates_shows_revokes_and_deletes(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.database_path
    with _client(settings) as client:
        login(client)
        page = client.get("/api?tab=tokens")
        assert page.status_code == 200
        assert 'value="365"' in page.text
        # „Token anlegen“ klappt über der Liste auf; ohne Token steht es offen.
        fold = '<details class="create-fold" id="token-anlegen"'
        assert f"{fold} open>" in page.text
        assert '<summary class="button primary">Token anlegen</summary>' in page.text
        assert page.text.index(fold) < page.text.index("Es gibt noch kein Token")
        csrf = csrf_from(page.text)

        created = _create(client, csrf)
        assert created.status_code == 200
        assert created.headers["cache-control"] == "no-store"
        token = token_store(path).all()[0]
        value = token_store(path).reveal(token.id)
        assert value is not None
        assert value in created.text
        assert (token.client, token.kind, token.apps) == (
            "inventar-skript",
            apitokens.KIND_WRITE,
            frozenset({"systems", "licenses"}),
        )
        assert token.expires_at is not None
        assert timedelta(days=364) < token.expires_at - utc_now() <= timedelta(days=365)

        listed = client.get("/api?tab=tokens")
        assert "inventar-skript" in listed.text
        assert value not in listed.text
        assert f"{fold}>" in listed.text, "mit einem Token ist das Formular zu"
        assert listed.text.index(fold) < listed.text.index('<table class="api tokens">')

        shown = client.post(f"/admin/api-tokens/{token.id}/show", data={"csrf_token": csrf})
        assert shown.status_code == 200
        assert shown.headers["cache-control"] == "no-store"
        assert value in shown.text

        unconfirmed = client.post(
            f"/admin/api-tokens/{token.id}/revoke",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert unconfirmed.status_code == 303
        assert token_store(path).all()[0].revoked_at is None
        revoked = client.post(
            f"/admin/api-tokens/{token.id}/revoke",
            data={"csrf_token": csrf, "confirm": "1"},
            follow_redirects=False,
        )
        assert revoked.status_code == 303
        assert token_store(path).all()[0].revoked_at is not None
        refused = client.post("/api/v1/systems/state", json={}, headers=_auth(value))
        assert (refused.status_code, refused.json()["code"]) == (401, "token_revoked")

        unconfirmed = client.post(
            f"/admin/api-tokens/{token.id}/delete",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert unconfirmed.status_code == 303
        assert len(token_store(path).all()) == 1
        deleted = client.post(
            f"/admin/api-tokens/{token.id}/delete",
            data={"csrf_token": csrf, "confirm": "1"},
            follow_redirects=False,
        )
        assert deleted.status_code == 303
        assert token_store(path).all() == []

    entries = _audit(path)
    actions = [
        (actor, action, target) for actor, action, target in entries if "API-Token" in action
    ]
    assert [(actor, action) for actor, action, _ in actions] == [
        ("admin", "API-Token anlegen"),
        ("admin", "API-Token anzeigen"),
        ("admin", "API-Token sperren"),
        ("admin", "API-Token löschen"),
    ]
    assert all("inventar-skript" in target for _, _, target in actions)
    assert all(value not in " ".join(entry) for entry in entries)


def test_form_errors_keep_the_input(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with _client(settings) as client:
        login(client)
        csrf = csrf_from(client.get("/api?tab=tokens").text)
        response = _create(client, csrf, **{"client": "", "kind": "alles", "expires_days": "0"})
        assert response.status_code == 400
        assert "Fehler:" in response.text
        assert '<details class="create-fold" id="token-anlegen" open>' in response.text
        assert 'href="/api?tab=tokens" aria-current="page"' in response.text
        no_apps = client.post(
            "/admin/api-tokens",
            data={"csrf_token": csrf, "client": "x", "kind": "read", "expires_days": ""},
        )
        assert no_apps.status_code == 400
        assert "mindestens eine Anwendung" in no_apps.text
        # Die Liste der Fehler oben folgt der Reihenfolge der Felder.
        three = client.post(
            "/admin/api-tokens",
            data={"csrf_token": csrf, "client": "", "kind": "read", "expires_days": "0"},
        )
        positions = [
            three.text.index(text)
            for text in ("Client: Bitte", "Anwendungen: Bitte", "Ablauf: Zwischen")
        ]
        assert positions == sorted(positions)
        unknown = _create(client, csrf, **{"app-gibtesnicht": "1"})
        assert unknown.status_code == 400
        assert token_store(settings.database_path).all() == []
        without_expiry = _create(client, csrf, expires_days="")
        assert without_expiry.status_code == 200
        assert token_store(settings.database_path).all()[0].expires_at is None


def test_only_admins_manage_tokens(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.database_path
    token = add_api_token(path, VALUE, client="inventar-skript", apps=["systems"])
    Repository(Database(path)).create_user("admin2", TEST_PASSWORD)
    Repository(Database(path)).create_user("leser", TEST_PASSWORD, ROLE_USER)
    with _client(settings) as client:
        assert login(client, "leser").status_code == 303
        page = client.get("/api?tab=tokens", follow_redirects=True)
        assert "inventar-skript" not in page.text
        assert 'href="/api?tab=tokens"' not in client.get("/api").text
        own = csrf_from(client.get("/account").text)
        for target in (
            "/admin/api-tokens",
            f"/admin/api-tokens/{token.id}/show",
            f"/admin/api-tokens/{token.id}/revoke",
            f"/admin/api-tokens/{token.id}/delete",
        ):
            response = client.post(
                target, data={"csrf_token": own, "confirm": "1"}, follow_redirects=False
            )
            assert response.status_code == 403, target
            assert VALUE not in response.text
    assert token_store(path).all()[0].revoked_at is None


def test_page_points_out_adopted_and_expiring_tokens(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.database_path
    _before_migration(path, API_TOKEN=OLD_FULL)
    Database(path).migrate()
    add_api_token(
        path, VALUE, client="laeuft-bald-ab", expires_at=utc_now() + timedelta(days=5, hours=1)
    )
    add_api_token(path, OTHER, client="laeuft-lange", expires_at=utc_now() + timedelta(days=300))
    with _client(settings) as client:
        login(client)
        text = client.get("/api?tab=tokens").text
        assert "übernommen (API_TOKEN)" in text
        assert "Übernommene Tokens:" in text
        assert "läuft in 5 Tagen ab" in text
        assert "laeuft-bald-ab" in text
        # Der Hinweis steht für Admins schon auf dem ersten Reiter.
        first = client.get("/api").text
        assert "Übernommene Tokens ohne eigenen Client: 1." in first
        assert "in den nächsten 14 Tagen ablaufen: 1." in first
        for value in (OLD_FULL, VALUE, OTHER):
            assert value not in text
            assert value not in first


# --- Monitoring: Alarm vor dem Ablauf, Anmeldung an Prometheus ---------------------------------


def test_expiry_reaches_the_monitoring(tmp_path: Path) -> None:
    from infraportal.monitoring import rules
    from infraportal.monitoring.config import MonitoringSettings

    # Hinweis der Seite und Alarm nennen dieselbe Frist.
    assert rules.API_TOKEN_WARN_DAYS == apitokens.WARN_DAYS
    inputs = rules.RuleInputs(
        MonitoringSettings(config_dir="x"), "https://portal.example.test", 30, False, False, False
    )
    rule = next(
        rule for rule in rules.operation_rules(inputs) if rule["alert"] == rules.API_TOKEN_EXPIRES
    )
    assert str(14 * 86400) in str(rule["expr"])
    assert "portal_api_token_expiry_timestamp_seconds" in str(rule["expr"])

    settings = _settings(tmp_path)
    path = settings.database_path
    expires = utc_now() + timedelta(days=5)
    add_api_token(path, VALUE, client="laeuft-bald-ab", expires_at=expires)
    add_api_token(path, OTHER, client="ohne-ablauf")
    gone = add_api_token(path, THIRD, client="gesperrt", expires_at=expires)
    token_store(path).revoke(gone.id, "admin")
    add_api_token(path, FOURTH, client="nur-systeme", kind=apitokens.KIND_READ, apps=["systems"])
    with _client(settings) as client:
        # Die Messwerte prüfen ihr Token selbst (Abruf-Token des Bündels); ein API-Token muss
        # dort für Monitoring gelten.
        other_app = client.get("/api/v1/monitoring/metrics", headers=_auth(FOURTH))
        assert other_app.status_code == 403
        assert other_app.json()["code"] == "token_scope"
        text = client.get("/api/v1/monitoring/metrics", headers=_auth(OTHER)).text
    lines = [
        line
        for line in text.splitlines()
        if line.startswith("portal_api_token_expiry_timestamp_seconds{")
    ]
    assert len(lines) == 1
    assert 'client="laeuft-bald-ab"' in lines[0]
    assert float(lines[0].rsplit(" ", 1)[1]) == pytest.approx(expires.timestamp(), abs=1)
    for value in (VALUE, OTHER, THIRD):
        assert value not in text.replace(f"Bearer {OTHER}", "")


def test_prometheus_reads_with_the_oldest_valid_read_token(tmp_path: Path) -> None:
    path = _settings(tmp_path).database_path
    store = token_store(path)
    now = utc_now()
    assert store.read_value("monitoring", now) == ""
    add_api_token(path, "w" * 40, client="schreibt", kind=apitokens.KIND_WRITE)
    add_api_token(path, "v" * 40, client="beides")
    add_api_token(
        path, "s" * 40, client="liest-systeme", kind=apitokens.KIND_READ, apps=["systems"]
    )
    add_api_token(
        path,
        "a" * 40,
        client="abgelaufen",
        kind=apitokens.KIND_READ,
        expires_at=now - timedelta(days=1),
    )
    assert store.read_value("monitoring", now) == ""
    first = add_api_token(
        path, VALUE, client="grafana", kind=apitokens.KIND_READ, apps=["monitoring"]
    )
    add_api_token(path, OTHER, client="grafana-2", kind=apitokens.KIND_READ)
    assert store.read_value("monitoring", now) == VALUE
    store.revoke(first.id, "admin")
    assert store.read_value("monitoring", now) == OTHER

"""Einstellungen im Portal mit verschlüsselten Secrets und einmaliger Übernahme (seit 1.19.0)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.runtime_settings import SettingsStore, resolve_settings
from infraportal.secretstore import PREFIX, SecretBox, key_file_path

from ..conftest import base_env, csrf_from, login, settings_page_of

TOKEN = "ein-testwert-fuer-ein-secret-der-einstellungen"
PAT = "pat-geheim-1234567890"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        yield client


def raw(env: dict[str, str]) -> dict[str, str]:
    return SettingsStore(Database(Path(env["DATABASE_PATH"]))).values()


def save(client: TestClient, **fields: str):
    # Häkchen „entfernen“ (clear__SCHLÜSSEL) gehören zur Seite ihres Secrets.
    tab = settings_page_of(*(key.removeprefix("clear__") for key in fields))
    page = client.get("/admin/settings")
    return client.post(
        "/admin/settings",
        data={"csrf_token": csrf_from(page.text), "app": tab, **fields},
        follow_redirects=False,
    )


def test_secret_is_stored_encrypted_and_never_shown(admin: TestClient, env: dict[str, str]) -> None:
    assert save(admin, VULN_SC_ACCESS_KEY=TOKEN).status_code == 303
    stored = raw(env)["VULN_SC_ACCESS_KEY"]
    assert stored.startswith(PREFIX)
    assert TOKEN not in stored
    assert key_file_path(env).is_file()
    settings, problem = resolve_settings(env)
    assert problem is None
    assert settings.vulnerabilities.access_key == TOKEN
    page = admin.get(f"/admin/settings?app={settings_page_of('VULN_SC_ACCESS_KEY')}").text
    assert TOKEN not in page
    assert "gesetzt, verschlüsselt" in page
    log = admin.get("/admin/audit").text
    assert "VULN_SC_ACCESS_KEY=(geändert)" in log
    assert TOKEN not in log


def test_empty_secret_field_keeps_value_and_checkbox_removes(
    admin: TestClient, env: dict[str, str]
) -> None:
    save(admin, VULN_SC_ACCESS_KEY=TOKEN)
    before = raw(env)["VULN_SC_ACCESS_KEY"]
    assert save(admin, VULN_SC_ACCESS_KEY="").status_code == 303
    assert raw(env)["VULN_SC_ACCESS_KEY"] == before
    assert save(admin, clear__VULN_SC_ACCESS_KEY="1").status_code == 303
    assert "VULN_SC_ACCESS_KEY" not in raw(env)
    assert "VULN_SC_ACCESS_KEY=(entfernt)" in admin.get("/admin/audit").text


def test_invalid_secret_is_rejected_without_echo(admin: TestClient, env: dict[str, str]) -> None:
    response = save(admin, VULN_SC_ACCESS_KEY="geheim-mit\numbruch")
    assert response.status_code == 400
    assert "Zeilenumbruch" in response.text
    assert "geheim-mit" not in response.text
    assert "VULN_SC_ACCESS_KEY" not in raw(env)


def test_env_values_are_imported_once_and_secrets_encrypted(env: dict[str, str]) -> None:
    first = {
        **env,
        "AZDO_URL": "https://devops.example.com/Sammlung",
        "AZDO_PAT": PAT,
        "BASE_URL": "https://apps.example.com",
    }
    settings, problem = resolve_settings(first)
    assert problem is None
    assert settings.azure_devops is not None
    assert settings.azure_devops.pat == PAT
    stored = raw(env)
    assert stored["AZDO_URL"] == "https://devops.example.com/Sammlung"
    assert stored["AZDO_PAT"].startswith(PREFIX)
    # Danach zählt portal.env für diese Schlüssel nicht mehr.
    later, _ = resolve_settings({**first, "BASE_URL": "https://anders.example.com"})
    assert later.base_url == "https://apps.example.com"


def test_wrong_key_file_leaves_secret_unset(env: dict[str, str], tmp_path: Path) -> None:
    resolve_settings({**env, "VULN_SC_ACCESS_KEY": TOKEN})
    other = tmp_path / "anderer.key"
    SecretBox(other).encrypt("x")  # legt einen anderen Schlüssel an
    settings, problem = resolve_settings({**env, "SECRET_KEY_FILE": str(other)})
    assert settings.vulnerabilities.access_key == ""
    assert problem is not None
    assert "VULN_SC_ACCESS_KEY" in problem
    assert TOKEN not in problem


def test_settings_page_names_ignored_env_lines(env: dict[str, str]) -> None:
    resolve_settings(env)  # Übernahme ist erledigt
    host = PortalHost({**env, "SMTP_HOST": "mail.example.com"}, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        page = client.get("/admin/settings").text
        assert "seit 1.19.0 nur hier im Portal" in page
        assert "SMTP_HOST" in page


def test_key_file_path_defaults_next_to_database(env: dict[str, str]) -> None:
    assert key_file_path(env) == Path(env["DATABASE_PATH"]).parent / "portal.key"
    assert key_file_path({**env, "SECRET_KEY_FILE": "/x/y.key"}) == Path("/x/y.key")


def test_cli_secret_key_and_env_cleanup(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from infraportal.__main__ import main

    key = tmp_path / "config" / "portal.key"
    env_file = tmp_path / "portal.env"
    env_file.write_bytes(
        (
            f"DATABASE_PATH={env['DATABASE_PATH']}\r\n"
            f"SECRET_KEY_FILE={key}\r\n"
            "BASE_URL=https://apps.example.com\r\n"
            f"VULN_SC_ACCESS_KEY={TOKEN}\r\n"
            "# SMTP_HOST=mail.example.com\r\n"
        ).encode()
    )
    for name in ("DATABASE_PATH", "SECRET_KEY_FILE", "BASE_URL", "VULN_SC_ACCESS_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert main(["--env-file", str(env_file), "secret-key", "--create"]) == 0
    assert "angelegt" in capsys.readouterr().out
    assert key.is_file()
    assert main(["--env-file", str(env_file), "portal-env-cleanup", "--file", str(env_file)]) == 0
    out = capsys.readouterr().out
    assert "BASE_URL, VULN_SC_ACCESS_KEY" in out  # Reihenfolge der Datei
    assert TOKEN not in out
    text = env_file.read_bytes().decode()
    assert TOKEN not in text
    assert "https://apps.example.com" not in text
    assert f"SECRET_KEY_FILE={key}" in text  # Start-Werte bleiben
    assert "# SMTP_HOST=mail.example.com" in text  # Kommentare bleiben
    assert "\r\n" in text
    stored = raw(env)
    assert stored["BASE_URL"] == "https://apps.example.com"
    assert stored["VULN_SC_ACCESS_KEY"].startswith(PREFIX)


# --- Funde des Sicherheits-Reviews zu 1.19.0 --------------------------------------------------


def test_failed_secret_import_is_retried_and_not_lost(env: dict[str, str], tmp_path: Path) -> None:
    """Fund 1: Scheitert ein Secret, bleibt der Merker aus; der nächste Start holt es nach."""
    from infraportal.runtime_settings import ENV_IMPORTED_KEY, import_env_settings

    store = SettingsStore(Database(Path(env["DATABASE_PATH"])))
    resolve_settings(env)  # Datenbank anlegen
    with Database(Path(env["DATABASE_PATH"])).transaction() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (ENV_IMPORTED_KEY,))
    missing = SecretBox(tmp_path / "fehlt" / "portal.key", allow_create=False)
    imported = import_env_settings(
        {**env, "VULN_SC_ACCESS_KEY": TOKEN, "BASE_URL": "https://a.example"}, store, missing
    )
    assert imported == ["BASE_URL"]
    assert store.meta(ENV_IMPORTED_KEY) is None
    settings, _ = resolve_settings({**env, "VULN_SC_ACCESS_KEY": TOKEN})
    assert settings.vulnerabilities.access_key == TOKEN
    assert store.meta(ENV_IMPORTED_KEY)


def test_env_value_wins_over_older_stored_value_on_import(env: dict[str, str]) -> None:
    """Fund 2: Bis 1.18 galt der Wert aus portal.env; er bleibt der wirksame."""
    from infraportal.runtime_settings import ENV_IMPORTED_KEY

    resolve_settings(env)
    store = SettingsStore(Database(Path(env["DATABASE_PATH"])))
    store.replace({"PORTAL_TITLE": "Alt aus dem Portal"}, "test")
    with Database(Path(env["DATABASE_PATH"])).transaction() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (ENV_IMPORTED_KEY,))
    settings, _ = resolve_settings({**env, "PORTAL_TITLE": "Aus der Datei"})
    assert settings.title == "Aus der Datei"


def test_tokens_and_passwords_are_secrets() -> None:
    from infraportal.runtime_settings import SECRET_KEYS

    assert {"AZDO_PAT", "SMTP_PASSWORD", "VULN_SC_ACCESS_KEY"} <= SECRET_KEYS
    # Seit 4.0.0 liegen die Tokens der API je Client in der Datenbank (apitokens.py).
    assert not {"API_TOKEN", "API_READ_TOKEN"} & SECRET_KEYS
    # Die Webhook-Adresse der alten Benachrichtigung gibt es seit 3.21.0 nicht mehr; bei den
    # Zielen des Monitorings ist sie weiter ein Secret (monitoring/receivers.py).
    assert "WEBHOOK_URL" not in SECRET_KEYS


def test_secret_keeps_inner_spaces_and_rejects_newlines() -> None:
    from infraportal.env import ConfigError
    from infraportal.runtime_settings import check_secret

    assert check_secret("  a  b  ") == "a  b"
    with pytest.raises(ConfigError, match="Zeilenumbruch"):
        check_secret("a\nb")


def test_no_new_key_when_encrypted_values_exist(
    admin: TestClient,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fund 6: Fehlt die Schlüsseldatei, entsteht kein neuer Schlüssel, der alles unlesbar macht."""
    from infraportal.__main__ import main

    save(admin, VULN_SC_ACCESS_KEY=TOKEN)
    key_file_path(env).unlink()
    refused = save(admin, AZDO_PAT=PAT)
    assert refused.status_code == 400
    assert "Schlüsseldatei fehlt" in refused.text
    assert not key_file_path(env).exists()
    monkeypatch.setenv("DATABASE_PATH", env["DATABASE_PATH"])
    monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
    assert main(["secret-key", "--create"]) == 1
    assert "verschlüsselte Werte" in capsys.readouterr().err
    assert not key_file_path(env).exists()


def test_cleanup_keeps_lines_when_values_differ_or_problem(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fund 1/5: Nur austragen, was gleich in der Datenbank steht; bei einem Problem gar nichts."""
    from infraportal.__main__ import main

    env_file = tmp_path / "portal.env"
    env_file.write_text(
        f"DATABASE_PATH={env['DATABASE_PATH']}\nBASE_URL=https://a.example\n", encoding="utf-8"
    )
    for name in ("DATABASE_PATH", "BASE_URL", "DISPLAY_TIMEZONE"):
        monkeypatch.delenv(name, raising=False)
    resolve_settings(
        {**env, "BASE_URL": "https://anders.example"}
    )  # Datenbank hat einen anderen Wert
    assert main(["--env-file", str(env_file), "portal-env-cleanup", "--file", str(env_file)]) == 0
    assert "BASE_URL=https://a.example" in env_file.read_text(encoding="utf-8")


def test_backup_before_update_uses_stored_backup_dir(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fund 4: Nach dem Umzug ins Portal steht BACKUP_DIR nur noch in der Datenbank."""
    from infraportal.__main__ import main

    target = tmp_path / "eigener-ordner"
    resolve_settings({**env, "BACKUP_DIR": str(target)})
    monkeypatch.setenv("DATABASE_PATH", env["DATABASE_PATH"])
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    assert main(["backup", "--before-update", "1.18.1"]) == 0
    assert any(p.name.startswith("portal-vor-update-1.18.1-") for p in target.iterdir())


# --- Mehrere Schlüssel und Wechsel ------------------------------------------------------------


def test_a_key_file_with_several_keys_encrypts_with_the_first(tmp_path: Path) -> None:
    from cryptography.fernet import Fernet

    first, second = Fernet.generate_key(), Fernet.generate_key()
    path = tmp_path / "portal.key"
    path.write_bytes(second + b"\n")
    old_value = SecretBox(path).encrypt("geheim")
    path.write_bytes(first + b"\n" + second + b"\n\n")
    box = SecretBox(path)
    assert box.decrypt(old_value) == "geheim"
    new_value = box.encrypt("neu")
    assert Fernet(first).decrypt(new_value[len(PREFIX) :].encode()) == b"neu"


def test_rotate_puts_a_new_key_first_and_reencrypts_everything(
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cryptography.fernet import Fernet, InvalidToken

    from infraportal.__main__ import main

    azure = {"AZDO_URL": "https://devops.example.test/Sammlung", "AZDO_PAT": PAT}
    resolve_settings({**env, "VULN_SC_ACCESS_KEY": TOKEN, **azure})
    path = key_file_path(env)
    old_key = path.read_bytes().strip()
    before = raw(env)
    running = SecretBox(path)  # wie ein laufendes Portal, das den Schlüssel schon gelesen hat
    assert running.decrypt(before["VULN_SC_ACCESS_KEY"]) == TOKEN
    monkeypatch.setenv("DATABASE_PATH", env["DATABASE_PATH"])
    monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
    assert main(["secret-key", "--rotate"]) == 0
    out, err = capsys.readouterr()
    assert "2 Werte neu verschlüsselt" in out
    keys = [line for line in path.read_bytes().splitlines() if line]
    assert len(keys) == 2
    assert keys[1] == old_key
    for key in keys:
        assert key.decode() not in out + err
    after = raw(env)
    for name in ("VULN_SC_ACCESS_KEY", "AZDO_PAT"):
        assert after[name].startswith(PREFIX)
        assert after[name] != before[name]
        with pytest.raises(InvalidToken):
            Fernet(old_key).decrypt(after[name][len(PREFIX) :].encode())
    settings, problem = resolve_settings(env)
    assert problem is None
    assert settings.vulnerabilities.access_key == TOKEN
    # Das laufende Portal liest die geänderte Datei ohne Neustart.
    assert running.decrypt(after["VULN_SC_ACCESS_KEY"]) == TOKEN
    # Ein zweiter Wechsel behält beide bisherigen Schlüssel zum Lesen.
    assert main(["secret-key", "--rotate"]) == 0
    assert len([line for line in path.read_bytes().splitlines() if line]) == 3


def test_rotate_changes_nothing_when_a_value_does_not_fit(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from infraportal.__main__ import main

    resolve_settings(env)
    store = SettingsStore(Database(Path(env["DATABASE_PATH"])))
    store.replace({"VULN_SC_ACCESS_KEY": SecretBox(tmp_path / "fremd.key").encrypt(TOKEN)}, "test")
    path = key_file_path(env)
    SecretBox(path).encrypt("legt den Schlüssel an")
    key_before = path.read_bytes()
    value_before = raw(env)["VULN_SC_ACCESS_KEY"]
    monkeypatch.setenv("DATABASE_PATH", env["DATABASE_PATH"])
    monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
    assert main(["secret-key", "--rotate"]) == 1
    assert "app_settings.value passt nicht" in capsys.readouterr().err
    assert path.read_bytes() == key_before
    assert raw(env)["VULN_SC_ACCESS_KEY"] == value_before
    assert main(["secret-key", "--rotate", "--create"]) == 2

from __future__ import annotations

import io
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from infraportal.__main__ import main
from infraportal.db import Database
from infraportal.repository import Repository

from ..conftest import base_env


@pytest.fixture
def portal_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("LOG_FILE", "PORTAL_ENV_FILE", "LOG_LEVEL"):
        monkeypatch.delenv(key, raising=False)
    env = base_env(tmp_path)
    del env["BOOTSTRAP_ADMIN_USERNAME"], env["BOOTSTRAP_ADMIN_PASSWORD"]
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Path(env["DATABASE_PATH"])


@pytest.fixture(autouse=True)
def reset_logging() -> Iterator[None]:
    yield
    for handler in list(logging.getLogger().handlers):
        handler.close()
        logging.getLogger().removeHandler(handler)


def _stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def test_user_lifecycle(portal_env: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _stdin(monkeypatch, "ein-langes-passwort\n")
    assert main(["create-user", "ops", "--password-stdin"]) == 0
    _stdin(monkeypatch, "noch-ein-langes-passwort\n")
    assert main(["create-user", "Bea", "--password-stdin"]) == 0
    repository = Repository(Database(portal_env))
    assert repository.authenticate("ops", "ein-langes-passwort") is not None

    capsys.readouterr()
    assert main(["list-users"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Bea (user)", "ops (admin)"]

    _stdin(monkeypatch, "kurz\n")
    assert main(["set-password", "ops", "--password-stdin"]) == 2
    assert "mindestens 15 Zeichen" in capsys.readouterr().err

    assert main(["set-role", "Bea", "admin"]) == 0
    assert main(["delete-user", "ops"]) == 0
    assert repository.authenticate("ops", "ein-langes-passwort") is None
    assert main(["delete-user", "ops"]) == 2
    assert "existiert nicht" in capsys.readouterr().err


def test_check_prints_apps_without_secret(portal_env: Path, capsys) -> None:
    assert main(["check"]) == 0
    out = capsys.readouterr().out
    assert "Zertifikatsinventar (/certmanager/), Firewall-Management (/firewall/)" in out


def test_invalid_config_fails_cleanly(
    portal_env: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv("COOKIE_SECURE", "vielleicht")
    assert main(["check"]) == 2
    assert "COOKIE_SECURE muss true oder false sein" in capsys.readouterr().err


def test_env_file_and_log_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, portal_env: Path
) -> None:
    log_path = tmp_path / "logs" / "portal.log"
    env_file = tmp_path / "portal.env"
    env_file.write_text(f"LOG_FILE={log_path}\n", encoding="utf-8")
    assert main(["--env-file", str(env_file), "check"]) == 0
    logging.getLogger("infraportal.test").warning("Dateiprotokoll aktiv")
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "Dateiprotokoll aktiv" in log_path.read_text(encoding="utf-8")


def test_check_survives_narrow_console_encoding(
    portal_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows: umgeleitete Ausgabe in cp1252; Titel mit Zeichen außerhalb davon.
    monkeypatch.setenv("APP_FIREWALL_TITLE", "Firewall ✓")
    buffer = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(buffer, encoding="cp1252"))
    assert main(["check"]) == 0
    sys.stdout.flush()
    assert b"Firewall-Management (/firewall/)" in buffer.getvalue()


PASSWORD_WITH_UMLAUTS = "Grüße-Paßwort-ä123"


def test_password_from_environment(portal_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PW", PASSWORD_WITH_UMLAUTS)
    assert main(["create-user", "ops", "--password-env", "ADMIN_PW"]) == 0
    repository = Repository(Database(portal_env))
    assert repository.authenticate("ops", PASSWORD_WITH_UMLAUTS) is not None


def test_password_environment_variable_missing(
    portal_env: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.delenv("ADMIN_PW", raising=False)
    assert main(["create-user", "ops", "--password-env", "ADMIN_PW"]) == 2
    assert "Umgebungsvariable ADMIN_PW ist nicht gesetzt" in capsys.readouterr().err


def test_password_sources_are_exclusive(portal_env: Path) -> None:
    with pytest.raises(SystemExit):
        main(["create-user", "ops", "--password-stdin", "--password-env", "ADMIN_PW"])


def test_create_user_if_no_users(portal_env: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("ADMIN_PW", PASSWORD_WITH_UMLAUTS)
    args = ["create-user", "admin", "--password-env", "ADMIN_PW", "--if-no-users"]
    assert main(args) == 0
    assert main(args) == 0  # zweiter Lauf: nichts zu tun, kein Fehler
    assert "es wurde keiner angelegt" in capsys.readouterr().out
    other = ["create-user", "zweiter", "--password-env", "ADMIN_PW", "--if-no-users"]
    assert main(other) == 0
    assert Repository(Database(portal_env)).count_users() == 1
    assert main(["create-user", "admin", "--password-env", "ADMIN_PW"]) == 2  # ohne Flag: Fehler


def test_notify_now_is_gone(portal_env: Path) -> None:
    """Seit 3.0.0 verschickt der Alertmanager; den Befehl gibt es nicht mehr."""
    with pytest.raises(SystemExit):
        main(["notify-now"])

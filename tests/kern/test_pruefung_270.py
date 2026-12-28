"""Funde einer Code-Prüfung (2.7.0): je Fund ein Test, der ihn nachstellt."""

from __future__ import annotations

import base64
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository

from ..conftest import csrf_from, load_settings_api, login

OTHER_PASSWORD = "ein-zweites-langes-passwort"
QUOTES = [chr(code) for code in (0x27, 0x2018, 0x2019, 0x201A, 0x201B)]


# --- Software: PowerShell-Literal ----------------------------------------------------------


@pytest.mark.parametrize("quote", QUOTES)
def test_powershell_literal_doubles_every_quote_powershell_knows(quote: str) -> None:
    """PowerShell beendet '…' auch an typografischen Zeichen; bis 2.6.3 lief der Rest als Code."""
    from infraportal.integrations.winrm.powershell import ps_literal
    from infraportal.software.deploy import run_script

    text = f"/S {quote}; Write-Output EINGESCHLEUST; {quote}"
    literal = ps_literal(text)
    assert literal == "'" + text.replace(quote, quote * 2) + "'"
    # Im Inneren steht kein einzelnes Zeichen mehr, das das Literal beenden könnte.
    inner = literal[1:-1]
    for other in QUOTES:
        inner = inner.replace(other * 2, "")
    assert not any(other in inner for other in QUOTES)
    assert ps_literal(text) in run_script("C:\\Windows\\Temp\\setup.exe", text, 60)


def test_begin_starts_only_a_waiting_job(tmp_path) -> None:
    from infraportal.software.deploy import JobStore

    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    assert JobStore(database).begin(4711) is False


# --- Zertifikate ---------------------------------------------------------------------------


@pytest.mark.parametrize(("hours", "days"), [(1, 0), (23, 0), (25, 1), (49, 2)])
def test_expired_since_counts_full_days(hours: int, days: int) -> None:
    from infraportal.certificates.notify import days_expired, days_remaining

    now = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    cert = SimpleNamespace(not_after=now - timedelta(hours=hours))
    assert days_expired(cert, now) == days
    # Die API-Angabe bleibt, wie sie war: negativ, sobald abgelaufen.
    assert days_remaining(cert, now) < 0


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("10.0.0.5", True),
        ("192.168.1.10", True),
        ("fd00::10", True),
        ("2002:7f00:1::1", False),
        ("2001::1", False),
        ("198.18.0.1", False),
        ("192.0.0.8", False),
        ("127.0.0.1", False),
    ],
)
def test_monitoring_allows_only_internal_addresses(address: str, allowed: bool) -> None:
    from infraportal.certificates.monitoring import AddressPolicy

    assert AddressPolicy().allows(address) is allowed


# --- AD-Berechtigungen: ein Fehler ist kein leeres Ergebnis ---------------------------------


class _FailingConnection:
    entries: tuple = ()

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def search(self, *args: object, **kwargs: object) -> None:
        raise self._exc


def test_ldap_failure_is_an_error_and_missing_object_is_empty() -> None:
    from ldap3.core.exceptions import (
        LDAPBusyResult,
        LDAPNoSuchObjectResult,
        LDAPSocketReceiveError,
    )

    from infraportal.integrations.ldap.directory import DirectoryError, LdapDirectory

    directory = LdapDirectory.__new__(LdapDirectory)
    directory._gc_base = ""
    base, flt = "dc=firma,dc=example", "(sAMAccountName=a)"
    assert directory._search(_FailingConnection(LDAPNoSuchObjectResult()), base, flt) == []
    for exc in (LDAPSocketReceiveError("timeout"), LDAPBusyResult()):
        with pytest.raises(DirectoryError, match=type(exc).__name__):
            directory._search(_FailingConnection(exc), base, flt)
        with pytest.raises(DirectoryError):
            directory._group_members(
                _FailingConnection(exc), _FailingConnection(exc), "Gruppe", base
            )
    missing = _FailingConnection(LDAPNoSuchObjectResult())
    assert directory._group_members(missing, missing, "Gruppe", base) == []


# --- Portal ---------------------------------------------------------------------------------


def test_session_cookie_with_other_characters_is_just_a_wrong_token(client: TestClient) -> None:
    """Bis 2.6.3 ein HTTP 500 auf jeder Seite, bis das Cookie gelöscht war."""
    from infraportal.security import hash_token

    assert len(hash_token("t" + chr(0xF6) + "k")) == 64
    client.cookies.set("portal_session", "t%C3%B6k")
    assert client.get("/", follow_redirects=False).status_code in (303, 307)


def test_short_idle_limit_keeps_an_active_session(repository: Repository, monkeypatch) -> None:
    """SESSION_IDLE_MINUTES=1: Bis 2.6.3 endete die Sitzung nach 60 s trotz Aktivität."""
    import infraportal.repository as module

    start = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    clock = {"now": start}
    monkeypatch.setattr(module, "utc_now", lambda: clock["now"])
    user = repository.create_user("admin", "korrekt-pferd-batterie")
    token, _ = repository.create_session(user, timedelta(hours=8))
    idle = timedelta(minutes=1)
    for seconds in (20, 45, 70, 100, 130):
        clock["now"] = start + timedelta(seconds=seconds)
        assert repository.get_session(token, idle=idle) is not None, seconds
    clock["now"] = start + timedelta(seconds=200)
    assert repository.get_session(token, idle=idle) is None


# --- Vorschlagslisten: Rolle in den Anwendungen der Liste -----------------------------------


def _post(client: TestClient, path: str, **data: str):
    token = csrf_from(client.get("/account").text)
    return client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)


def test_user_without_an_app_cannot_read_or_change_lists(
    client: TestClient, settings: Settings
) -> None:
    """Bis 2.6.3 zählte die allgemeine Rolle: Umbenennen änderte Daten fremder Anwendungen."""
    repository = Repository(Database(settings.database_path))
    repository.create_user("ohne", OTHER_PASSWORD, ROLE_USER, apps=())
    assert login(client, "ohne", OTHER_PASSWORD).status_code == 303
    assert client.get("/suggestions?field=tenants").status_code == 403
    assert _post(client, "/suggestions/tenants/add", values="Mandant X").status_code == 403
    assert _post(client, "/suggestions/tenants/delete", value="Mandant X").status_code == 403
    renamed = _post(client, "/suggestions/tenants/rename", old="A", new="B", apply="1")
    assert renamed.status_code == 403


def test_user_of_one_app_changes_the_list_but_not_records_of_others(
    client: TestClient, settings: Settings
) -> None:
    repository = Repository(Database(settings.database_path))
    repository.create_user("eine", OTHER_PASSWORD, ROLE_USER, apps=["firewall"])
    assert login(client, "eine", OTHER_PASSWORD).status_code == 303
    assert client.get("/suggestions?field=tenants").status_code == 200
    assert _post(client, "/suggestions/tenants/add", values="Mandant X").status_code == 303
    # Mandanten stehen auch an Zertifikaten: in die Datensätze nur mit der Rolle überall.
    both = _post(client, "/suggestions/tenants/rename", old="Mandant X", new="Y", apply="1")
    assert both.status_code == 403
    only_list = _post(client, "/suggestions/tenants/rename", old="Mandant X", new="Mandant Y")
    assert only_list.status_code == 303


# --- 2.8.0 ----------------------------------------------------------------------------------


def test_ending_a_session_checks_whose_it_was(repository: Repository) -> None:
    """Die Nummer einer Sitzung vergibt SQLite neu; die Seite nennt deshalb den Benutzer mit."""
    admin = repository.create_user("admin", "korrekt-pferd-batterie")
    other = repository.create_user("andere", OTHER_PASSWORD, ROLE_USER)
    own, _ = repository.create_session(admin, timedelta(hours=1))
    repository.create_session(other, timedelta(hours=1))
    session_id = repository.list_sessions("andere")[0].id
    assert repository.end_session_by_id(session_id, keep_token=own, owner="admin") is None
    assert repository.end_session_by_id(session_id, keep_token=own, owner="andere") == "andere"


def test_rejected_api_calls_do_not_fill_the_audit_log(tmp_path) -> None:
    """Mit eingeschalteter API: 401 ohne Token und 429 der Drossel schreiben keine Zeile.

    Bis 2.8.0 lief dieser Test mit ausgeschalteter API (404) und prüfte die Änderung nicht.
    """
    from ..conftest import base_env, make_client

    settings = load_settings_api({**base_env(tmp_path), "API_TOKEN": "t" * 40})
    with make_client(settings) as client:
        before = _audit_rows(settings)
        seen = set()
        for _ in range(12):
            seen.add(client.post("/api/v1/systems/report", content=b"{}").status_code)
        assert seen == {401, 429}
        assert _audit_rows(settings) == before


def _audit_rows(settings: Settings) -> int:
    with Database(settings.database_path).connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]


# --- Weitere Prüfungen (2.8.1): echte PowerShell ---------------------------------------------

_POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
_needs_powershell = pytest.mark.skipif(
    not _POWERSHELL.is_file(), reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)"
)


def _powershell_value(literal: str) -> tuple[str, str]:
    """Wertet ``literal`` in Windows PowerShell 5.1 aus; liefert den Wert und die übrige Ausgabe."""
    script = (
        f"$v = {literal}\n"
        "'WERT ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$v))\n"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(  # noqa: S603 - fester Pfad, eigener Text
        [str(_POWERSHELL), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=120,
        check=False,
    )
    # Die Konsole antwortet in ihrer Codepage; der Wert selbst kommt als Base64.
    lines = result.stdout.decode("ascii", "replace").splitlines()
    values = [line[5:] for line in lines if line.startswith("WERT ")]
    rest = "\n".join(line for line in lines if not line.startswith("WERT "))
    value = base64.b64decode(values[0]).decode("utf-8") if values else ""
    return value, rest


@_needs_powershell
@pytest.mark.parametrize("quote", QUOTES)
def test_real_powershell_reads_the_literal_as_text(quote: str) -> None:
    """Der Beleg an der echten PowerShell: Der Text kommt unverändert an, nichts läuft als Code."""
    from infraportal.integrations.winrm.powershell import ps_literal

    text = f"/S {quote}; 'EINGESCHLEUST'; {quote} $(1+1) `n \"x\""
    value, rest = _powershell_value(ps_literal(text))
    assert value == text
    assert "EINGESCHLEUST" not in rest


@_needs_powershell
@pytest.mark.parametrize("quote", QUOTES[1:])
def test_real_powershell_ran_the_rest_before_the_fix(quote: str) -> None:
    """Gegenprobe: Mit der Maskierung bis 2.6.3 (nur U+0027) läuft der Rest als Befehl."""
    text = f"/S {quote}; Write-Output EINGESCHLEUST; {quote}"
    old = "'" + text.replace("'", "''") + "'"
    value, rest = _powershell_value(old)
    assert value == "/S "
    assert "EINGESCHLEUST" in rest

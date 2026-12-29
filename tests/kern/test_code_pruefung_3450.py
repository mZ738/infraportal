"""Seit 3.45.0: offene Funde der Code-Prüfung."""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from ldap3 import MOCK_SYNC, Connection, Server

from infraportal.audit import AuditLog
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.integrations.ldap import negotiate
from infraportal.integrations.ldap.directory import LdapDirectory
from infraportal.integrations.ldap.settings import AdSettings
from infraportal.repository import Repository
from infraportal.security import OncePer
from infraportal.software import deploy, versions
from infraportal.ui import kit

from ..conftest import csrf_from, login


def test_once_per_lets_a_key_through_once_per_window() -> None:
    now = [0.0]
    notes = OncePer(window_seconds=60, max_keys=3, clock=lambda: now[0])
    assert notes.first("a")
    assert not notes.first("a")
    now[0] = 61.0
    assert notes.first("a")
    # Ist der Speicher voll, fallen die ältesten Schlüssel heraus, nicht die neuen.
    for key in ("b", "c", "d"):
        assert notes.first(key)
    assert notes.first("a")  # "a" war der älteste und ist herausgefallen


def test_throttled_logins_write_one_audit_entry_per_address(
    client: TestClient, settings: Settings
) -> None:
    for _ in range(12):
        login(client, password="falsch-falsch-falsch")
    with Database(settings.database_path).connect() as conn:
        outcomes = [
            row[0]
            for row in conn.execute(
                "SELECT outcome FROM audit_log WHERE action = 'Anmeldung' ORDER BY id"
            )
        ]
    assert outcomes.count("gedrosselt") == 1
    # Die Fehlversuche selbst stehen weiter einzeln darin.
    assert len(outcomes) == 6


def _direct_calls(path: Path) -> dict[str, set[str]]:
    """Je async-Funktion die Namen der Aufrufe, die nicht awaited und nicht in eigenen
    Funktionen stehen (die laufen über run_in_threadpool)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    result: dict[str, set[str]] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        names: set[str] = set()

        def visit(node: ast.AST, names: set[str] = names) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    continue
                if isinstance(child, ast.Await):
                    for inner in ast.iter_child_nodes(child):
                        visit(inner)
                    continue
                if isinstance(child, ast.Call):
                    func = child.func
                    if isinstance(func, ast.Name):
                        names.add(func.id)
                    elif isinstance(func, ast.Attribute):
                        names.add(func.attr)
                visit(child)

        visit(fn)
        result[fn.name] = names
    return result


def test_async_handlers_render_pages_with_database_reads_in_the_threadpool() -> None:
    """Code-Prüfung: Seiten, die beim Rendern die Datenbank lesen, nicht in der Event-Loop."""
    web = Path(__file__).resolve().parents[2] / "src" / "infraportal" / "web"
    reading = {"account_page", "locked_page", "suggestions_page", "tab_page"}
    for name in ("account.py", "suggestions.py", "admin_settings.py"):
        for function, calls in _direct_calls(web / name).items():
            assert not calls & reading, (name, function, calls & reading)


def test_ad_account_name_outside_the_username_rule_gets_a_usable_name(tmp_path: Path) -> None:
    """Code-Prüfung: Bis 3.44 endete so ein Name als „gesperrt“."""
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    repository = Repository(database)
    user, how = repository.user_for_ad("S-1-5-21-1-2-3-1001", "anna müller$", "firma.test")
    assert how == "angelegt"
    assert user.username == "anna_müller_"
    with database.connect() as conn:
        account = conn.execute(
            "SELECT ad_account FROM users WHERE username = ?", (user.username,)
        ).fetchone()[0]
    assert account == "anna müller$"
    # Derselbe Name ein zweites Mal (andere SID) bekommt einen freien Namen.
    second, _ = repository.user_for_ad("S-1-5-21-1-2-3-1002", "anna müller$", "firma.test")
    assert second.username == "anna_müller_@firma.test"


def test_three_part_registry_version_matches_a_four_part_exe() -> None:
    """Code-Prüfung: Nach der Installation von 8.9.9.1 meldet die Registry nur 8.9.9."""
    available = versions.parse("8.9.9.1")
    installed = versions.parse("8.9.9")
    assert available is not None
    assert installed is not None
    assert not versions.is_newer(
        available, installed, msi=False, installed_parts=versions.parts("8.9.9")
    )
    # Mit vier Stellen in der Registry bleibt der Vergleich genau.
    assert versions.is_newer(
        available, versions.parse("8.9.9.0") or installed, msi=False, installed_parts=4
    )
    # Eine ältere dritte Stelle ist weiter ein Update.
    older = versions.parse("8.9.8")
    assert older is not None
    assert versions.is_newer(available, older, msi=False, installed_parts=3)
    assert versions.parts("8.9") == 2
    assert versions.parts("") == 0


def test_install_timeout_ends_the_whole_process_tree() -> None:
    """Code-Prüfung: Bis 3.44 beendete die Zeitgrenze nur den Startprozess."""
    script = deploy.run_script(r"C:\Temp\setup.exe", "/S", 30)
    assert "taskkill.exe /PID $p.Id /T /F" in script
    # Der Baum endet vor dem Startprozess; die Zeitgrenze steht in Millisekunden darin.
    assert script.index("taskkill.exe") < script.index("$p.Kill()")
    assert "WaitForExit(30000)" in script


def test_suggestion_list_changes_name_list_and_values(
    client: TestClient, settings: Settings
) -> None:
    """Code-Prüfung: Bis 3.44 nannte das Änderungsprotokoll nur Methode und Adresse."""
    login(client)
    token = csrf_from(client.get("/suggestions?field=tenants").text)
    for path, data in (
        ("/suggestions/tenants/add", {"values": "Alpha\nBeta\n"}),
        ("/suggestions/tenants/rename", {"old": "Beta", "new": "Gamma"}),
        ("/suggestions/tenants/delete", {"value": "Alpha"}),
    ):
        response = client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
        assert response.status_code == 303, path
    with Database(settings.database_path).connect() as conn:
        rows = conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Vorschlagsliste%' ORDER BY id"
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("Vorschlagsliste ergänzen", "Mandant: Alpha, Beta"),
        ("Vorschlagsliste umbenennen", "Mandant: Beta → Gamma"),
        ("Vorschlagsliste kürzen", "Mandant: Alpha"),
    ]


def _locked_error(tmp_path: Path) -> sqlite3.OperationalError:
    """Echte Sperre: eine zweite Verbindung schreibt, während die erste die Datei hält."""
    path = tmp_path / "sperre.sqlite3"
    holder = sqlite3.connect(path, isolation_level=None)
    other = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        holder.execute("CREATE TABLE t (x)")
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            other.execute("INSERT INTO t VALUES (1)")
        return caught.value
    finally:
        holder.close()
        other.close()


def test_database_busy_recognises_only_a_lock(tmp_path: Path) -> None:
    assert kit.database_busy(_locked_error(tmp_path))
    memory = sqlite3.connect(":memory:")
    try:
        with pytest.raises(sqlite3.OperationalError) as missing:
            memory.execute("SELECT * FROM fehlt")
    finally:
        memory.close()
    assert not kit.database_busy(missing.value)
    assert not kit.database_busy(ValueError("database is locked"))


def test_busy_middleware_answers_503_with_retry_after(tmp_path: Path) -> None:
    """Code-Prüfung: Bis 3.44 endete eine zu lange belegte Datenbank mit HTTP 500."""
    error = _locked_error(tmp_path)

    async def busy(scope, receive, send) -> None:
        raise error

    # Ohne with: kein Lifespan, die Test-Anwendung kennt nur HTTP.
    response = TestClient(kit.BusyDatabaseMiddleware(busy)).get("/")
    assert response.status_code == 503
    assert response.headers["retry-after"] == str(kit.RETRY_AFTER_SECONDS)

    async def broken(scope, receive, send) -> None:
        raise sqlite3.OperationalError("no such table: fehlt")

    with pytest.raises(sqlite3.OperationalError):
        TestClient(kit.BusyDatabaseMiddleware(broken)).get("/")


def test_busy_database_in_a_route_gives_the_error_page_with_503(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(client)
    error = _locked_error(tmp_path)

    def entries(*args: object, **kwargs: object) -> list[object]:
        raise error

    monkeypatch.setattr(AuditLog, "entries", entries)
    response = client.get("/admin/audit")
    assert response.status_code == 503
    assert response.headers["retry-after"] == str(kit.RETRY_AFTER_SECONDS)
    assert "content-security-policy" in response.headers
    assert kit.BUSY_MESSAGE in response.text


def _mock_directory() -> LdapDirectory:
    """LdapDirectory gegen das Mock-LDAP von ldap3: echte Auswertung der Filter."""
    conn = Connection(
        Server("dc.firma.test"), user="cn=svc", password="x", client_strategy=MOCK_SYNC
    )
    conn.strategy.add_entry(
        "CN=amuster,OU=Benutzer,DC=firma,DC=test",
        {
            "objectCategory": "person",
            "objectClass": "user",
            "sAMAccountName": "amuster",
            "userPrincipalName": "anna.muster@firma.example",
            "displayName": "Muster, Anna",
        },
    )
    return LdapDirectory(AdSettings(), connect=lambda domain, gc: conn, gc_base="DC=firma,DC=test")


def test_ad_user_is_found_by_upn() -> None:
    """Code-Prüfung: Bis 3.44 fand die Suche eine abweichende UPN nicht."""
    directory = _mock_directory()
    resolution = directory.resolve("anna.muster@firma.example", "firma.test")
    assert resolution.status == "found"
    assert resolution.user is not None
    assert resolution.user.sam == "amuster"
    assert [user.sam for user in directory.search_users("anna.mu", "firma.test")] == ["amuster"]
    # Der Kontoname bleibt der erste Weg.
    assert directory.resolve("amuster", "firma.test").status == "found"


def test_install_script_grants_rights_to_the_chosen_account() -> None:
    """Code-Prüfung: Konto der Aufgaben wählbar (gMSA). Kein Recht darf fest an „LOKALER DIENST“
    hängen, sonst behielte es beim Wechsel Schreibrechte oder das gMSA bekäme keine."""
    script = (
        Path(__file__).resolve().parents[2] / "deploy" / "windows-iis" / "install.ps1"
    ).read_text(encoding="utf-8-sig")
    assert "[string] $ServiceAccount" in script
    assert "*${sidLocalService}:(" not in script
    assert script.count("*${serviceSid}:(") == 10
    assert "-LogonType $serviceLogonType" in script
    assert '"/remove:g", "*$staleSid"' in script


def test_samba_rejection_names_the_way_out() -> None:
    """Code-Prüfung: Gegen Samba scheitert Negotiate mit „data 57“; die Meldung nennt den Ausweg."""
    samba = negotiate._rejection(
        {"description": "invalidCredentials", "message": "80090308: LdapErr: ..., data 57, v1db1"}
    )
    assert samba == "invalidCredentials, data 57" + negotiate.SAMBA_HINT
    windows = negotiate._rejection(
        {"description": "invalidCredentials", "message": "80090308: LdapErr: ..., data 52e, v4563"}
    )
    assert windows == "invalidCredentials, data 52e"

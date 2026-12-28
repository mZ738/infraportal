"""Seit 3.51.0: einen Dienst starten und den Server neu starten, aus der Seite des Servers.

Beides läuft über WinRM mit einem Konto, das der Benutzer eingibt (wie die Installation in der
Anwendung Software). Die Knöpfe sieht jeder Benutzer der Anwendung, auch „Nur-Lesen“: Ob jemand
darf, entscheidet der Server am Konto. Das Passwort steht danach nirgends, der Vorgang mit
Benutzer, Konto, Ergebnis und (beim Neustart) Grund im Änderungsprotokoll.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems.config import InventorySettings
from infraportal.systems.control import (
    RESTART_DELAY_SECONDS,
    ControlError,
    ServerControl,
    restart_comment,
    restart_script,
    start_script,
)

from ..conftest import csrf_from, login
from .conftest import AUTH, OTHER, REPORT, report
from .test_pruefungen import service

FQDN = "web01.firma.example"
ACCOUNT = "FIRMA\\adm-anna"
SECRET = "Nur-im-Speicher-9431!"


@dataclass
class FakeServer:
    """Steht für den Server hinter WinRM: merkt sich die Aufrufe und antwortet wie bestellt."""

    output: str = "STATE Running\n"
    error: ControlError | None = None
    calls: list[tuple[str, str, str, str]] = field(default_factory=list)

    def __call__(
        self,
        host: str,
        username: str,
        password: str,
        script: str,
        settings: InventorySettings,
        wait_seconds: int,
    ) -> str:
        self.calls.append((host, username, password, script))
        if self.error is not None:
            raise self.error
        return self.output


@pytest.fixture
def server(client: TestClient) -> FakeServer:
    fake = FakeServer()
    control: ServerControl = client.app.state.systems.state.control  # type: ignore[attr-defined]
    control.runner = fake
    control.resolve = lambda host, port: ["192.0.2.10"]
    return fake


@pytest.fixture
def portal(client: TestClient, server: FakeServer) -> TestClient:
    """Ein Windows-Server mit Diensten; angemeldet ist der Admin."""
    services = [
        service("laeuft", status="Running"),
        service("manuell", start_type="Manual"),
        service("aus", start_type="Disabled"),
        service("appdienst"),
    ]
    assert client.post(REPORT, json=report(services=services), headers=AUTH).status_code == 200
    login(client)
    return client


def token_of(client: TestClient) -> str:
    return csrf_from(client.get("/account").text)


def start(client: TestClient, name: str = "appdienst", **changes: str):
    data = {"csrf_token": token_of(client), "name": name, "account": ACCOUNT, "password": SECRET}
    data.update(changes)
    return client.post("/systems/systems/1/control/service", data=data, follow_redirects=False)


def restart(client: TestClient, **changes: str):
    data = {
        "csrf_token": token_of(client),
        "account": ACCOUNT,
        "password": SECRET,
        "reason": "Patch einspielen",
    }
    data.update(changes)
    return client.post("/systems/systems/1/control/restart", data=data, follow_redirects=False)


def audit(settings: Settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT actor, action, target FROM audit_log"
            " WHERE action IN ('Dienst starten', 'Server neu starten') ORDER BY id"
        ).fetchall()


def statuses(settings: Settings) -> dict[str, str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return dict(conn.execute("SELECT name, status FROM system_services").fetchall())


def secret_free(settings: Settings) -> bool:
    """Das Passwort steht in keiner Datei der Datenbank (auch nicht im WAL)."""
    folder = Path(settings.database_path).parent
    return all(
        SECRET.encode() not in path.read_bytes() for path in folder.iterdir() if path.is_file()
    )


# --- Skripte ---------------------------------------------------------------------------------


def test_the_service_name_reaches_powershell_as_a_literal() -> None:
    script = start_script("a'b" + chr(0x2019) + "; Stop-Computer *")
    # Jedes Zeichen, das PowerShell als einfaches Anführungszeichen liest, ist verdoppelt.
    assert "-ArgumentList 'a''b" + chr(0x2019) * 2 + "; Stop-Computer *'" in script
    # Kein Cmdlet mit Platzhaltern im Namen: * und ? träfen sonst mehrere Dienste.
    assert "Start-Service" not in script
    assert "Get-Service" not in script


def test_the_restart_is_planned_with_delay_and_reason() -> None:
    comment = restart_comment("anna", 'Patch "KB1"\n einspielen')
    assert comment == "Infrastruktur-Portal, anna: Patch 'KB1' einspielen"
    script = restart_script(comment)
    assert f"shutdown.exe /r /t {RESTART_DELAY_SECONDS} /d p:0:0 /c " in script
    assert "'Infrastruktur-Portal, anna: Patch ''KB1'' einspielen'" in script
    assert len(restart_comment("anna", "x" * 2000)) <= 512


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ("TIMEOUT", "läuft nach 60 Sekunden noch nicht"),
        ("STATE Stopped", "Zustand Stopped"),
        ("ERROR Zugriff verweigert", "Der Server meldet: Zugriff verweigert"),
        ("", "keinen Zustand"),
    ],
)
def test_only_running_counts_as_started(output: str, message: str) -> None:
    control = ServerControl(
        InventorySettings(),
        runner=FakeServer(output=output),
        resolve=lambda host, port: ["192.0.2.10"],
    )
    with pytest.raises(ControlError, match=message):
        control.start_service(FQDN, "appdienst", ACCOUNT, SECRET)


def test_names_outside_the_allowed_networks_are_not_contacted() -> None:
    fake = FakeServer()
    control = ServerControl(
        InventorySettings(), runner=fake, resolve=lambda host, port: ["8.8.8.8"]
    )
    with pytest.raises(ControlError, match="Adresse nicht erlaubt"):
        control.restart(FQDN, "Grund", ACCOUNT, SECRET)

    def unknown(host: str, port: int) -> list[str]:
        raise OSError("unbekannt")

    control.resolve = unknown
    with pytest.raises(ControlError, match="lässt sich nicht auflösen"):
        control.start_service(FQDN, "appdienst", ACCOUNT, SECRET)
    assert fake.calls == []


# --- Seite des Servers -----------------------------------------------------------------------


def test_reported_services_stand_first_and_only_stopped_ones_get_a_button(
    portal: TestClient,
) -> None:
    page = portal.get("/systems/systems/1").text
    table = page.split('<caption class="visually-hidden">Dienste</caption>')[1].split("</table>")[0]
    rows = table.split("<tr>")[2:]
    # Die Prüfung meldet nur „appdienst“ (automatisch, aber gestoppt): Er steht oben, der Rest
    # folgt nach Namen.
    assert [row.split('class="muted small mono">')[1].split("<")[0] for row in rows] == [
        "appdienst",
        "aus",
        "laeuft",
        "manuell",
    ]
    buttons = {
        row.split('class="muted small mono">')[1].split("<")[0]: "control/service?name=" in row
        for row in rows
    }
    # Starten lässt sich, was steht und nicht deaktiviert ist.
    assert buttons == {"appdienst": True, "aus": False, "laeuft": False, "manuell": True}
    assert 'href="/systems/systems/1/control/restart">Server neu starten</a>' in page


def test_linux_servers_have_neither_button_nor_page(client: TestClient, server: FakeServer) -> None:
    linux = report(os={"family": "linux", "name": "Debian 13", "version": "13", "build": ""})
    assert client.post(REPORT, json=linux, headers=AUTH).status_code == 200
    login(client)
    page = client.get("/systems/systems/1").text
    assert "control/" not in page
    assert client.get("/systems/systems/1/control/restart").status_code == 404
    assert restart(client).status_code == 404
    assert server.calls == []


# --- Dienst starten --------------------------------------------------------------------------


def test_starting_a_service_asks_for_an_account_and_runs_with_it(
    portal: TestClient, server: FakeServer, settings: Settings
) -> None:
    form = portal.get("/systems/systems/1/control/service", params={"name": "appdienst"})
    assert form.status_code == 200
    assert 'name="account" value="admin"' in form.text
    assert 'type="password"' in form.text
    assert 'autocomplete="new-password"' in form.text

    answer = start(portal)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/systems/systems/1?msg=service_started#services"
    [(host, username, password, script)] = server.calls
    assert (host, username, password) == (FQDN, ACCOUNT, SECRET)
    assert "-ArgumentList 'appdienst'" in script

    # Der Dienst läuft laut Server; die Prüfung meldet ihn nicht mehr.
    assert statuses(settings)["appdienst"] == "Running"
    page = portal.get(answer.headers["location"]).text
    assert "Der Dienst wurde gestartet und läuft." in page
    assert "control/service?name=appdienst" not in page
    assert audit(settings) == [("admin", "Dienst starten", f"{FQDN}: appdienst als {ACCOUNT}")]
    assert secret_free(settings)


def test_a_refused_login_shows_at_the_password_and_is_recorded(
    portal: TestClient, server: FakeServer, settings: Settings
) -> None:
    server.error = ControlError("Anmeldung abgelehnt (Konto oder Passwort)", auth=True)
    answer = start(portal)
    assert answer.status_code == 400
    assert 'id="field-password-error"' in answer.text
    assert "Anmeldung abgelehnt" in answer.text
    # Das Konto bleibt stehen, das Passwort nicht.
    assert "FIRMA\\adm-anna" in answer.text
    assert SECRET not in answer.text
    assert statuses(settings)["appdienst"] == "Stopped"
    assert audit(settings) == [
        (
            "admin",
            "Dienst starten",
            f"{FQDN}: appdienst als {ACCOUNT}: fehlgeschlagen"
            " (Anmeldung abgelehnt (Konto oder Passwort))",
        )
    ]
    assert secret_free(settings)


def test_a_service_that_does_not_come_up_stays_reported(
    portal: TestClient, server: FakeServer, settings: Settings
) -> None:
    server.output = "TIMEOUT\n"
    answer = start(portal)
    assert answer.status_code == 400
    assert "läuft nach 60 Sekunden noch nicht" in answer.text
    assert statuses(settings)["appdienst"] == "Stopped"


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"name": "gibt-es-nicht"}, 404),
        ({"name": "*"}, 404),
        ({"name": "aus"}, 400),
        ({"account": ""}, 400),
        ({"password": ""}, 400),
        ({"account": "a" * 201}, 400),
    ],
)
def test_nothing_reaches_the_server_without_a_known_service_and_an_account(
    portal: TestClient, server: FakeServer, changes: dict[str, str], status: int
) -> None:
    assert start(portal, **changes).status_code == status
    assert server.calls == []


# --- Neustart --------------------------------------------------------------------------------


def test_restart_needs_a_reason_and_carries_it_to_the_server(
    portal: TestClient, server: FakeServer, settings: Settings
) -> None:
    server.output = "OK\n"
    form = portal.get("/systems/systems/1/control/restart")
    assert 'name="reason"' in form.text
    assert f"{RESTART_DELAY_SECONDS} Sekunden" in form.text

    missing = restart(portal, reason="  ")
    assert missing.status_code == 400
    assert 'id="field-reason-error"' in missing.text
    assert server.calls == []

    answer = restart(portal)
    assert answer.headers["location"] == "/systems/systems/1?msg=restart_requested"
    [(host, username, password, script)] = server.calls
    assert (host, username, password) == (FQDN, ACCOUNT, SECRET)
    assert "shutdown.exe /r " in script
    assert "'Infrastruktur-Portal, admin: Patch einspielen'" in script
    assert audit(settings) == [
        ("admin", "Server neu starten", f"{FQDN} als {ACCOUNT}: Patch einspielen")
    ]
    assert secret_free(settings)


def test_a_refused_restart_is_recorded_too(
    portal: TestClient, server: FakeServer, settings: Settings
) -> None:
    server.output = "ERROR 5 Zugriff verweigert\n"
    answer = restart(portal)
    assert answer.status_code == 400
    assert "Der Server meldet: 5 Zugriff verweigert" in answer.text
    assert "Patch einspielen" in answer.text
    [(_user, action, target)] = audit(settings)
    assert action == "Server neu starten"
    assert target.endswith("fehlgeschlagen (Der Server meldet: 5 Zugriff verweigert)")


# --- Wer darf --------------------------------------------------------------------------------


def test_read_only_users_see_the_buttons_and_may_use_them(
    portal: TestClient, server: FakeServer, settings: Settings
) -> None:
    users = Repository(Database(settings.database_path))
    users.create_user("mit", OTHER, ROLE_VIEWER, apps=["systems"])
    users.create_user("ohne", OTHER, ROLE_VIEWER, apps=["tasks"])
    portal.cookies.clear()
    login(portal, "mit", OTHER)

    page = portal.get("/systems/systems/1").text
    assert "Server neu starten" in page
    assert "control/service?name=appdienst" in page
    # Alles andere bleibt ihnen verschlossen.
    assert "Bearbeiten</a>" not in page
    assert (
        portal.post(
            "/systems/systems/1/inventory/run", data={"csrf_token": token_of(portal)}
        ).status_code
        == 403
    )

    assert start(portal).status_code == 303
    server.output = "OK\n"
    assert restart(portal).status_code == 303
    assert [row[:2] for row in audit(settings)] == [
        ("mit", "Dienst starten"),
        ("mit", "Server neu starten"),
    ]

    # Ohne Zugriff auf die Anwendung geht nichts.
    portal.cookies.clear()
    login(portal, "ohne", OTHER)
    calls = len(server.calls)
    assert start(portal).status_code == 403
    assert len(server.calls) == calls


def test_the_forms_check_the_csrf_token(portal: TestClient, server: FakeServer) -> None:
    assert start(portal, csrf_token="falsch").status_code == 403
    assert restart(portal, csrf_token="falsch").status_code == 403
    assert server.calls == []

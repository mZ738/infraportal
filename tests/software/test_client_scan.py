"""Seit 3.62.0: den SCCM-Client eines Servers neu abfragen lassen.

Ein echter Server kommt nicht vor: ``FakeClient`` ersetzt ihn und spielt die Antwort des Skripts.
Der Aufruf im Client des Configuration Manager selbst ist an keinem Server gemessen.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.software.clientscan import (
    KIND_SCAN,
    SCAN_ACTION,
    SCAN_PRODUCT,
    SCAN_SCHEDULES,
    ClientScan,
    parse_scan,
    scan_script,
)
from infraportal.software.deploy import STATE_FAILED, STATE_STARTED, Installer
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import TEST_PASSWORD, csrf_from, login
from .test_patch_installation import APP, ARTICLE, DB, SECRET, WEB, FakeClient
from .test_software import (  # noqa: F401 - Fixtures
    client,
    database,
    fake_installers,
    settings,
    system_report,
)

URL = "/software/sccm-scan"


def rated(article: str, status: str) -> dict:
    return {
        "id": article + status,
        "article": article,
        "title": f"Update (KB{article})",
        "status": status,
        "scanned": "2026-12-14T06:00:00Z",
    }


def servers(db: Database) -> None:
    """web01: Patch fehlt; db01: Client nennt ihn nicht; app01: installiert."""
    repository = SystemRepository(db)
    for name, patches in (
        (WEB, [rated(ARTICLE, "Missing")]),
        (DB, [rated("5140001", "Installed")]),
        (APP, [rated(ARTICLE, "Installed")]),
    ):
        repository.store_report(parse_report({**system_report(name, []), "patches": patches}))


def scan_of(client: TestClient) -> ClientScan:  # noqa: F811
    return client.app.state.software.state.client_scan


def installer_of(client: TestClient) -> Installer:  # noqa: F811
    return client.app.state.software.state.installer


def start(client: TestClient, *systems: str, query: str = f"?article={ARTICLE}"):  # noqa: F811
    form = client.get(URL + query)
    data: dict[str, object] = {
        "system": list(systems) or ["1"],
        "account": "FIRMA\\adm-test",
        "password": SECRET,
        "csrf_token": csrf_from(form.text),
    }
    return client.post(URL + query, data=data, follow_redirects=False)


def audit(cfg: Settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(cfg.database_path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'SCCM-Neu%'"
            " ORDER BY id"
        ).fetchall()


# --- Skript und Ergebnis ------------------------------------------------------------------------


def test_script_triggers_scan_then_evaluation_and_nothing_else() -> None:
    script = scan_script()
    first, second = (schedule for schedule, _title in SCAN_SCHEDULES)
    assert first.endswith("000000000113}")
    assert second.endswith("000000000108}")
    assert script.index(first) < script.index(second)
    assert script.count("TriggerSchedule") == 2
    assert "-Namespace 'root\\ccm' -Class SMS_Client" in script
    # Der Fehlerfall nennt nur den Typ, nie die Meldung.
    assert "$_.Exception.GetType().Name" in script
    assert "Exception.Message" not in script
    for word in ("InstallUpdates", "shutdown", "Restart-Computer", "Stop-Process"):
        assert word not in script
    assert script.rstrip().endswith("'RESULT triggered'")


@pytest.mark.parametrize(
    ("lines", "ok", "text"),
    [
        (["RESULT triggered"], True, "angestoßen"),
        (["x", "RESULT refused 1 ManagementException"], False, "„Update-Scan“"),
        (["RESULT refused 2 UnauthorizedAccessException"], False, "„Bewertung der Bereit"),
        (["RESULT refused 9 X"], False, "kein Ergebnis"),
        (["irgendwas vom Server"], False, "kein Ergebnis"),
        ([], False, "kein Ergebnis"),
    ],
)
def test_result_line_becomes_outcome_without_raw_text(
    lines: list[str], ok: bool, text: str
) -> None:
    triggered, message = parse_scan(lines)
    assert triggered is ok
    assert text in message
    assert "irgendwas" not in message


# --- Seite --------------------------------------------------------------------------------------


def test_patch_search_and_server_page_offer_the_scan(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    found = client.get(f"/systems/patch-search?q=KB{ARTICLE}").text
    assert (
        f'href="/software/sccm-scan?article={ARTICLE}">SCCM neu abfragen, wo er fehlt (2)' in found
    )
    assert f'href="/software/sccm-scan?article={ARTICLE}&amp;system=1">SCCM neu abfragen' in found
    assert f"article={ARTICLE}&amp;system=2" in found
    # app01 hat ihn installiert: kein Knopf in seiner Zeile.
    assert f"article={ARTICLE}&amp;system=3" not in found
    assert (
        'href="/software/sccm-scan?system=1">SCCM neu abfragen</a>'
        in client.get("/systems/systems/1").text
    )


def test_page_lists_servers_by_state_and_preselects_the_missing_ones(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    page = client.get(f"{URL}?article={ARTICLE}").text
    assert 'value="1" checked> web01' in page
    assert 'name="system" value="2"> db01' in page
    assert "nicht gefunden" in page
    assert 'name="system" value="3"' not in page
    assert "Update-Scan, Bewertung der Bereitstellungen" in page
    assert 'name="when"' not in page
    assert 'name="restart"' not in page

    one = client.get(f"{URL}?article={ARTICLE}&system=2").text
    assert 'value="2" checked> db01' in one
    assert 'value="1"> web01' in one

    # Ohne Artikel: alle Windows-Server, nichts vorgewählt.
    every = client.get(URL).text
    for number in "123":
        assert f'name="system" value="{number}">' in every
    assert "checked" not in every
    assert 'value="3" checked> app01' in client.get(f"{URL}?system=3").text
    # Was keine KB-Nummer ist, gilt als kein Artikel.
    assert 'name="system" value="3">' in client.get(f"{URL}?article='%3B+Stop-Computer").text


# --- Ablauf -------------------------------------------------------------------------------------


def test_scan_triggers_the_client_and_requeries_later(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient("RESULT triggered")
    installer = installer_of(client)
    installer.target_factory = fake.factory
    queried: list[int] = []
    installer.requery = queried.append
    scan = scan_of(client)
    scan.requery = True
    planned: list[tuple[float, Callable[[], None]]] = []
    scan.later = lambda seconds, action: planned.append((seconds, action))

    with caplog.at_level(logging.DEBUG):
        done = start(client, "1", "2")
        assert done.status_code == 303
        assert done.headers["location"] == "/software/jobs?batch=1"
        installer.wait(1)

    assert fake.credentials == [
        (WEB, "FIRMA\\adm-test", SECRET),
        (DB, "FIRMA\\adm-test", SECRET),
    ]
    assert [text for _host, text, _timeout in fake.scripts] == [scan_script()] * 2
    assert fake.closed == 2
    # Die Neuabfrage kommt erst nach der Wartezeit, je Server einmal.
    assert queried == []
    assert [seconds for seconds, _action in planned] == [600, 600]
    for _seconds, action in planned:
        action()
    assert queried == [1, 2]

    job = installer.jobs.get(1)
    assert (job.state, job.kind, job.product, job.file_name, job.version) == (
        STATE_STARTED,
        KIND_SCAN,
        SCAN_PRODUCT,
        SCAN_ACTION,
        f"KB{ARTICLE}",
    )
    assert "in 10 Minuten neu ab" in job.message
    shown = client.get("/software/jobs/1").text
    assert "SCCM neu abfragen auf web01" in shown
    assert "Neu-Abfrage durch den SCCM-Client" in shown
    assert "Version vorher" not in shown
    assert f'href="/systems/patch-search?q=KB{ARTICLE}">Zur Patch-Suche</a>' in shown

    for path in settings.database_path.parent.glob(settings.database_path.name + "*"):
        assert SECRET.encode() not in path.read_bytes(), path.name
    assert SECRET not in caplog.text
    assert SECRET not in shown
    actions = audit(settings)
    assert actions[0] == (
        "SCCM-Neuabfrage starten",
        f"{WEB}, {DB} wegen KB{ARTICLE} (Konto FIRMA\\adm-test)",
        "ok",
    )
    assert [(action, outcome) for action, _target, outcome in actions[1:]] == [
        ("SCCM-Neuabfrage beendet", "ok"),
        ("SCCM-Neuabfrage beendet", "ok"),
    ]


def test_refused_action_fails_and_is_not_requeried(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient("RESULT refused 1 ManagementException")
    installer = installer_of(client)
    installer.target_factory = fake.factory
    scan = scan_of(client)
    scan.requery = True
    planned: list[float] = []
    scan.later = lambda seconds, _action: planned.append(seconds)

    assert start(client).status_code == 303
    installer.wait(1)
    job = installer.jobs.get(1)
    assert job.state == STATE_FAILED
    assert "„Update-Scan“ nicht angenommen (ManagementException)" in job.message
    assert planned == []
    assert audit(settings)[-1][2] == "fehlgeschlagen"


def test_without_own_inventory_the_message_says_so(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient("RESULT triggered")
    installer = installer_of(client)
    installer.target_factory = fake.factory
    scan = scan_of(client)
    scan.requery = False
    planned: list[float] = []
    scan.later = lambda seconds, _action: planned.append(seconds)

    assert start(client, query="").status_code == 303
    installer.wait(1)
    job = installer.jobs.get(1)
    assert (job.state, job.version) == (STATE_STARTED, "")
    assert "fragt Server nicht selbst ab" in job.message
    assert planned == []
    assert "nicht selbst ab" in client.get(URL).text


def test_rejected_logon_stops_the_remaining_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient("RESULT triggered")
    fake.reject = {WEB}
    installer = installer_of(client)
    installer.target_factory = fake.factory
    scan_of(client).later = lambda _seconds, _action: None

    assert start(client, "1", "2").status_code == 303
    installer.wait(1)
    assert installer.jobs.get(1).state == STATE_FAILED
    assert installer.jobs.get(2).state != STATE_STARTED
    assert fake.scripts == []


def test_form_needs_server_account_and_password_and_write_access(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    token = csrf_from(client.get(f"{URL}?article={ARTICLE}").text)
    base = {"csrf_token": token, "account": "FIRMA\\adm-test", "password": SECRET}
    target = f"{URL}?article={ARTICLE}"
    # app01 steht mit diesem Artikel nicht zur Wahl.
    for data, text in (
        ({**base}, "mindestens einen Server"),
        ({**base, "system": "3"}, "mindestens einen Server"),
        ({**base, "system": "1", "account": ""}, "Bitte das Konto angeben"),
        ({**base, "system": "1", "password": ""}, "Bitte das Passwort eingeben"),
    ):
        answer = client.post(target, data=data)
        assert answer.status_code == 400
        assert text in answer.text
        assert SECRET not in answer.text
    assert (
        client.post(target, data={**base, "csrf_token": "falsch", "system": "1"}).status_code == 403
    )
    assert installer_of(client).jobs.get(1) is None

    Repository(Database(settings.database_path)).create_user("leser", TEST_PASSWORD, ROLE_VIEWER)
    client.post("/logout", data={"csrf_token": token})
    login(client, "leser")
    assert client.get(URL).status_code == 403

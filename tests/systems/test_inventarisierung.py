"""Seit 1.36.0: Das Portal fragt Systeme selbst ab (WinRM), Status mit Grund am System."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient
from pypsrp.exceptions import AuthenticationError, WinRMTransportError, WSManFaultError

from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.env import ConfigError
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import ServerInput
from infraportal.integrations import remote
from infraportal.integrations.winrm import client as winrm_client
from infraportal.jobs import JOB_INVENTORY
from infraportal.repository import ROLE_VIEWER, Repository, User
from infraportal.systems import inventory as inv
from infraportal.systems.config import InventorySettings, load_inventory_settings
from infraportal.systems.models import INVENTORY_AUTO, INVENTORY_EXTERN, INVENTORY_NONE
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login
from .conftest import AUTH, OTHER, READ_TOKEN, REPORT, TOKEN, report

FQDN = "web01.firma.example"
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
ACCOUNT = InventorySettings(enabled=True, username="FIRMA\\inventar", password="geheim-im-test")


def payload(**changes: object) -> dict:
    """Ausgabe von abfrage.ps1: Der Server nennt sich selbst, oft nur mit dem Kurznamen."""
    data = report(name="WEB01", fqdn="WEB01")
    data.update(changes)
    return data


def private(host: str, port: int) -> list[str]:
    return ["192.0.2.10"] if host.endswith(".example") else ["10.0.0.5"]


def service(database: Database, query, settings: InventorySettings = ACCOUNT, resolve=None):
    return inv.InventoryService(
        database,
        settings,
        query=query,
        resolve=resolve or (lambda host, port: ["10.0.0.5"]),
    )


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


def add_system(database: Database, name: str = FQDN) -> int:
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at)"
            " VALUES (1, 'admin', 'x', 'admin', '2026-01-01T00:00:00Z')"
            " ON CONFLICT DO NOTHING"
        )
    server_id = FirewallRepository(database).create_server(
        ServerInput(name=name, ip_address="10.0.0.5").validated(),
        User(id=1, username="admin", role="admin"),
    )
    systems = SystemRepository(database)
    system_id = next(i for i, server in systems.server_ids().items() if server == server_id)
    # Seit 2.13.0 steht ein von Hand angelegter Server auf „keine“; diese Tests prüfen die Abfrage.
    systems.set_inventory(system_id, INVENTORY_AUTO)
    return system_id


# --- Eine Quelle für die Abfrage ---------------------------------------------------------


def test_the_portal_and_the_collection_script_run_the_same_block() -> None:
    root = Path(__file__).parent.parent.parent
    script = (root / "deploy" / "skripte" / "system-abfrage.ps1").read_bytes()
    text = script.removeprefix(bytes([0xEF, 0xBB, 0xBF])).decode("utf-8").replace("\r\n", "\n")
    body = "\n".join(line for line in inv.SCRIPT.splitlines() if not line.startswith("#"))
    assert "$collect = {\n" + body.strip("\n") + "\n}\n" in text
    assert "Get-CimInstance -ClassName Win32_OperatingSystem" in inv.SCRIPT


# --- Einstellungen -----------------------------------------------------------------------


def test_settings_have_safe_defaults_and_hide_the_password() -> None:
    default = load_inventory_settings({})
    assert (default.enabled, default.port, default.https, default.verify_tls) == (
        False,
        5986,
        True,
        True,
    )
    assert (default.interval_hours, default.pause_after_days, default.retry_days) == (24, 7, 30)
    assert not default.has_account
    http = load_inventory_settings({"INVENTORY_HTTPS": "false"})
    assert http.port == 5985
    full = load_inventory_settings(
        {
            "INVENTORY_USER": " inventar ",
            "INVENTORY_PASSWORD": "geheim",
            "INVENTORY_AUTH": "NTLM",
            "INVENTORY_ALLOWED_NETWORKS": "127.0.0.1/32, 203.0.113.0/24",
        }
    )
    assert full.has_account
    assert full.auth == "ntlm"
    assert full.extra_networks == ("127.0.0.1/32", "203.0.113.0/24")
    assert "geheim" not in repr(full)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"INVENTORY_AUTH": "basic"}, "INVENTORY_AUTH"),
        ({"INVENTORY_ALLOWED_NETWORKS": "0.0.0.0/0"}, "/0"),
        ({"INVENTORY_ALLOWED_NETWORKS": "kein-netz"}, "kein Netz"),
        ({"INVENTORY_INTERVAL_HOURS": "0"}, "INVENTORY_INTERVAL_HOURS"),
    ],
)
def test_invalid_settings_are_rejected(raw: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_inventory_settings(raw)


# --- Vorprüfung und Gründe ---------------------------------------------------------------


def test_target_is_checked_before_connecting() -> None:
    no_account = InventorySettings(enabled=True)
    assert inv.check_target(FQDN, no_account).reason == remote.REASON_NO_ACCOUNT

    def unknown(host: str, port: int) -> list[str]:
        raise OSError("nicht da")

    assert inv.check_target(FQDN, ACCOUNT, unknown).reason == remote.REASON_UNRESOLVABLE
    public = inv.check_target(FQDN, ACCOUNT, lambda h, p: ["8.8.8.8"])
    assert public.reason == remote.REASON_BLOCKED
    assert "8.8.8.8" in public.error
    loopback = inv.check_target(FQDN, ACCOUNT, lambda h, p: ["127.0.0.1"])
    assert loopback.reason == remote.REASON_BLOCKED
    opened = InventorySettings(
        enabled=True, username="u", password="p", extra_networks=("127.0.0.1/32",)
    )
    assert inv.check_target(FQDN, opened, lambda h, p: ["127.0.0.1"]) is None
    assert inv.check_target(FQDN, ACCOUNT, lambda h, p: ["10.0.0.5"]) is None


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (AuthenticationError("Server did not response with NTLM"), remote.REASON_AUTH),
        (WinRMTransportError("http", 401, "geheim-im-test"), remote.REASON_AUTH),
        (WinRMTransportError("http", 403, ""), remote.REASON_ACCESS),
        (WinRMTransportError("http", 500, ""), remote.REASON_QUERY),
        (
            WSManFaultError(5, "host", "Access is denied.", None, None, None),
            remote.REASON_ACCESS,
        ),
        (requests.exceptions.SSLError("cert"), remote.REASON_TLS),
        (requests.exceptions.ConnectTimeout("t"), remote.REASON_TIMEOUT),
        (requests.exceptions.ConnectionError("refused"), remote.REASON_UNREACHABLE),
        (RuntimeError("geheim-im-test"), remote.REASON_QUERY),
    ],
)
def test_errors_become_reasons_without_raw_text(exc: BaseException, reason: str) -> None:
    outcome = winrm_client.classify(exc)
    assert outcome.reason == reason
    assert "geheim-im-test" not in outcome.error
    assert remote.REASON_TITLES[reason]


# --- Ablauf ------------------------------------------------------------------------------


def test_success_stores_the_data_on_the_system_and_keeps_it_automatic(
    database: Database,
) -> None:
    system_id = add_system(database)
    asked: list[str] = []

    def query(host: str, settings: InventorySettings) -> remote.Outcome:
        asked.append(host)
        return remote.Outcome(payload=payload())

    state = service(database, query).check_one(system_id, now=NOW)
    assert asked == [FQDN]
    assert state is not None
    assert (state.result, state.reason, state.failing_since) == (inv.RESULT_OK, "", None)
    systems = SystemRepository(database)
    stored = systems.get_system(system_id)
    # Der Name bleibt der des Systems, auch wenn der Server sich anders nennt.
    assert stored.name == FQDN
    assert (stored.inventory, stored.report_count, stored.software_count) == (INVENTORY_AUTO, 1, 2)
    assert systems.count_systems() == 1


def test_failure_counts_until_the_pause_and_then_waits_for_the_retry(database: Database) -> None:
    system_id = add_system(database)
    outcome = remote.Outcome(reason=remote.REASON_ACCESS, error="Access is denied.")
    worker = service(
        database,
        lambda host, settings: outcome,
        InventorySettings(
            enabled=True, username="u", password="p", interval_hours=24, pause_after_days=7
        ),
    )
    assert worker.run_once(now=NOW) == (1, 1)
    first = worker.states()[system_id]
    assert (first.result, first.reason, first.reason_title) == (
        inv.RESULT_FAILED,
        remote.REASON_ACCESS,
        "Keine Berechtigung",
    )
    assert first.failing_since == NOW
    assert first.paused_at is None
    # Im Abstand von 24 Stunden wieder fällig, vorher nicht.
    assert worker.run_once(now=NOW + timedelta(hours=1)) == (0, 0)
    assert worker.run_once(now=NOW + timedelta(days=1)) == (1, 1)
    worker.run_once(now=NOW + timedelta(days=7))
    paused = worker.states()[system_id]
    assert paused.paused_at == NOW + timedelta(days=7)
    assert paused.failing_since == NOW
    # Pausiert: erst nach 30 Tagen wieder.
    assert worker.run_once(now=NOW + timedelta(days=8)) == (0, 0)
    assert worker.run_once(now=NOW + timedelta(days=37)) == (1, 1)


def test_a_success_after_failures_clears_the_pause(database: Database) -> None:
    system_id = add_system(database)
    answers = [remote.Outcome(reason=remote.REASON_UNREACHABLE, error="x")] * 3 + [
        remote.Outcome(payload=payload())
    ]
    worker = service(
        database,
        lambda host, settings: answers.pop(0),
        InventorySettings(enabled=True, username="u", password="p", pause_after_days=1),
    )
    worker.run_once(now=NOW)
    worker.run_once(now=NOW + timedelta(days=1))
    assert worker.states()[system_id].paused_at is not None
    worker.check_one(system_id, now=NOW + timedelta(days=2))
    worker.check_one(system_id, now=NOW + timedelta(days=3))
    state = worker.states()[system_id]
    assert (state.result, state.failing_since, state.paused_at) == (inv.RESULT_OK, None, None)
    assert state.last_success_at == NOW + timedelta(days=3)


def test_setting_problems_do_not_pause_and_need_no_connection(database: Database) -> None:
    system_id = add_system(database)

    def never(host: str, settings: InventorySettings) -> remote.Outcome:
        raise AssertionError("ohne Konto wird nicht verbunden")

    worker = service(
        database, never, InventorySettings(enabled=True, pause_after_days=1), resolve=private
    )
    for day in range(5):
        worker.run_once(now=NOW + timedelta(days=day))
    state = worker.states()[system_id]
    assert (state.reason, state.failing_since, state.paused_at) == (
        remote.REASON_NO_ACCOUNT,
        None,
        None,
    )


def test_only_automatic_systems_are_due_and_nothing_runs_when_off(database: Database) -> None:
    automatic = add_system(database)
    systems = SystemRepository(database)
    external = systems.store_report(parse_report(report(name="db01.firma.example"))).system_id
    manual = add_system(database, "dateiserver.firma.example")
    systems.set_inventory(manual, INVENTORY_NONE)
    worker = service(database, lambda host, settings: remote.Outcome(payload=payload()))
    assert [system_id for system_id, _ in worker.due(NOW)] == [automatic]
    assert systems.get_system(external).inventory == INVENTORY_EXTERN
    off = service(
        database,
        lambda host, settings: remote.Outcome(payload=payload()),
        InventorySettings(enabled=False, username="u", password="p"),
    )
    assert off.run_once(now=NOW) == (0, 0)
    assert worker.run_once(now=NOW) == (1, 0)
    with database.connect() as conn:
        job = conn.execute("SELECT ok, summary FROM job_runs WHERE job = ?", (JOB_INVENTORY,))
        assert tuple(job.fetchone()) == (1, "1 abgefragt, 0 fehlgeschlagen")


def test_invalid_output_is_a_failed_query(database: Database) -> None:
    system_id = add_system(database)
    worker = service(database, lambda host, settings: remote.Outcome(payload={"os": "kaputt"}))
    state = worker.check_one(system_id, now=NOW)
    assert state.reason == remote.REASON_QUERY
    assert state.error.startswith("Daten ungültig")


# --- Migration ---------------------------------------------------------------------------


def test_migration_from_schema_20_keeps_systems_and_starts_without_state(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:20]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 20")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count,"
            " inventory, origin) VALUES (4, 'web01.firma.example', ?, ?, 2, 'extern', 'report')",
            (stamp, stamp),
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 21
    worker = inv.InventoryService(Database(path), ACCOUNT)
    state = worker.states()[4]
    assert (state.result, state.reason, state.last_check_at) == ("", "", None)


# --- Oberfläche --------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path) -> Iterator[TestClient]:
    settings = load_settings_api(
        {
            **base_env(tmp_path),
            "API_TOKEN": TOKEN,
            "API_READ_TOKEN": READ_TOKEN,
            "INVENTORY_ENABLED": "true",
            "INVENTORY_USER": "inventar",
            "INVENTORY_PASSWORD": "geheim-im-test",
        }
    )
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        yield client


def systems_service(client: TestClient) -> inv.InventoryService:
    return client.app.state.systems.state.inventory


def set_automatic(client: TestClient, system_id: int = 1) -> None:
    """Stellt wie ein Admin auf der Seite des Servers auf „automatisch“ (seit 2.13.0 nötig)."""
    detail = client.get(f"/systems/systems/{system_id}").text
    assert "Das Portal fragt nur Server mit „automatisch“ ab." in detail
    answer = client.post(
        f"/systems/systems/{system_id}/inventory",
        data={"inventory": "auto", "csrf_token": csrf_from(detail)},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.status_code


def test_admin_queries_one_system_and_sees_the_reason(portal: TestClient) -> None:
    login(portal)
    form = portal.get("/systems/servers/new?back=firewall")
    portal.post(
        "/systems/servers/new?back=firewall",
        data={
            "name": FQDN,
            "ip_address": "10.0.0.5",
            "team": "Betrieb",
            "csrf_token": csrf_from(form.text),
        },
    )
    set_automatic(portal)
    worker = systems_service(portal)
    worker._resolve = lambda host, port: ["10.0.0.5"]
    worker._query = lambda host, settings: remote.Outcome(
        reason=remote.REASON_AUTH, error="Anmeldung abgelehnt (Konto oder Passwort)"
    )
    detail = portal.get("/systems/systems/1").text
    assert "Jetzt abfragen" in detail
    assert "noch keine" in detail
    done = portal.post(
        "/systems/systems/1/inventory/run",
        data={"csrf_token": csrf_from(detail)},
        follow_redirects=False,
    )
    # Seit 2.4.1 im Hintergrund: Die Seite kehrt sofort zurück.
    assert done.headers["location"] == "/systems/systems/1?msg=query_started"
    worker.wait()
    after = portal.get("/systems/systems/1").text
    assert "fehlgeschlagen: Anmeldung abgelehnt" in after
    assert "schlägt fehl seit" in after
    assert "geheim-im-test" not in after
    listed = portal.get("/systems/").text
    assert "Inventarisierung fehlgeschlagen (1)" in listed
    assert "fehlgeschlagen: Anmeldung abgelehnt" in listed
    only = portal.get("/systems/?status=failed").text
    assert FQDN in only

    # Seit 3.1.0: Auf „keine“ fragt das Portal nicht mehr ab, das alte Ergebnis zählt nicht mehr.
    # Dazu der Filter nach der Art der Inventarisierung.
    for mode, shown in (("none", False), ("auto", True)):
        portal.post(
            "/systems/systems/1/inventory",
            data={"inventory": mode, "csrf_token": csrf_from(detail)},
        )
        title = "keine" if mode == "none" else "automatisch"
        assert f"Inventarisierung {title} (1)" in portal.get("/systems/").text
        assert FQDN in portal.get(f"/systems/?status=inv_{mode}").text
        other = "inv_auto" if mode == "none" else "inv_none"
        assert FQDN not in portal.get(f"/systems/?status={other}").text
        assert FQDN in portal.get(f"/systems/systems.csv?status=inv_{mode}").text
        assert FQDN not in portal.get(f"/systems/systems.csv?status={other}").text
        assert ("Inventarisierung fehlgeschlagen (1)" in portal.get("/systems/").text) is shown
        assert (FQDN in portal.get("/systems/?status=failed").text) is shown

    worker._query = lambda host, settings: remote.Outcome(payload=payload())
    portal.post("/systems/systems/1/inventory/run", data={"csrf_token": csrf_from(detail)})
    worker.wait()
    ok = portal.get("/systems/systems/1").text
    assert "erfolgreich" in ok
    assert "Windows Server 2022 Standard" in ok
    assert "Inventarisierung fehlgeschlagen" not in portal.get("/systems/").text


def test_read_only_users_do_not_start_a_query(portal: TestClient, tmp_path) -> None:
    portal.post(REPORT, headers=AUTH, json=report())
    users = Repository(Database(load_settings_api(base_env(tmp_path)).database_path))
    # Seit 1.41.0 zählt die Rolle in der Anwendung: Nur-Lesen darf nicht, Benutzer darf.
    users.create_user("mit", OTHER, ROLE_VIEWER, apps=["systems"])
    login(portal, "mit", OTHER)
    page = portal.get("/systems/systems/1").text
    assert "Jetzt abfragen" not in page
    assert "Alle Server jetzt abfragen" not in portal.get("/systems/").text
    token = csrf_from(portal.get("/account").text)
    for path in ("/systems/inventory/run", "/systems/systems/1/inventory/run"):
        assert portal.post(path, data={"csrf_token": token}).status_code == 403


def test_settings_tab_lists_the_inventory_fields(tmp_path) -> None:
    from ..kern.test_settings_home import host_client

    with host_client(base_env(tmp_path)) as client:
        login(client)
        tab = client.get("/admin/settings?app=systems").text
        # Seit 3.36.0 stehen Konto und Anmeldung unter „Anbindungen“.
        connections = client.get("/admin/settings?app=anbindungen").text
    assert "Inventarisierung durch das Portal" in tab
    assert 'id="INVENTORY_ENABLED"' in tab
    for key in ("INVENTORY_USER", "INVENTORY_PASSWORD", "INVENTORY_AUTH"):
        assert f'id="{key}"' in connections
        assert f'id="{key}"' not in tab


def test_missing_parts_are_shown_with_a_successful_query(database: Database) -> None:
    system_id = add_system(database)
    data = payload(missing=["letzter Neustart", "letztes Update"])
    data["os"] = {**data["os"], "last_boot": "", "last_update": ""}
    state = service(database, lambda host, settings: remote.Outcome(payload=data)).check_one(
        system_id, now=NOW
    )
    assert state.result == inv.RESULT_OK
    assert state.error == "Ohne: letzter Neustart, letztes Update (nicht lesbar)"
    stored = SystemRepository(database).get_system(system_id)
    assert (stored.last_boot, stored.last_update) == (None, "")
    full = service(database, lambda host, settings: remote.Outcome(payload=payload())).check_one(
        system_id, now=NOW + timedelta(days=1)
    )
    assert full.error == ""


def test_query_runs_in_the_background_and_the_page_reloads(portal: TestClient) -> None:
    import threading

    login(portal)
    form = portal.get("/systems/servers/new?back=firewall")
    portal.post(
        "/systems/servers/new?back=firewall",
        data={
            "name": FQDN,
            "ip_address": "10.0.0.5",
            "team": "Betrieb",
            "csrf_token": csrf_from(form.text),
        },
    )
    set_automatic(portal)
    worker = systems_service(portal)
    worker._resolve = lambda host, port: ["10.0.0.5"]
    gate = threading.Event()

    def slow(host, settings):
        gate.wait(10)
        return remote.Outcome(payload=payload())

    worker._query = slow
    detail = portal.get("/systems/systems/1").text
    try:
        done = portal.post(
            "/systems/systems/1/inventory/run",
            data={"csrf_token": csrf_from(detail)},
            follow_redirects=False,
        )
        # Die Antwort kommt, obwohl der Server noch nicht geantwortet hat.
        assert done.headers["location"] == "/systems/systems/1?msg=query_started"
        page = portal.get("/systems/systems/1?msg=query_started").text
        assert "Die Abfrage läuft im Hintergrund." in page
        assert "Abfrage läuft …" in page
        assert '<meta http-equiv="refresh" content="3; url=/systems/systems/1">' in page
        assert ">Jetzt abfragen</button>" not in page
        # Ein zweiter Start und „Alle abfragen“ warten, bis die erste fertig ist.
        again = portal.post(
            "/systems/systems/1/inventory/run",
            data={"csrf_token": csrf_from(detail)},
            follow_redirects=False,
        )
        assert again.headers["location"] == "/systems/systems/1?msg=run_busy"
    finally:
        gate.set()
    worker.wait()
    after = portal.get("/systems/systems/1").text
    assert "http-equiv" not in after
    assert "Abfrage läuft …" not in after
    assert "erfolgreich" in after
    assert ">Jetzt abfragen</button>" in after
    with closing(sqlite3.connect(portal.app.state.systems.state.inventory._db.path)) as conn:
        entries = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Server abfragen'"
        ).fetchall()
    assert entries == [(f"{FQDN}: ok",)]


@pytest.mark.parametrize(("parallel", "expected"), [(1, 1), (3, 3)])
def test_a_run_queries_at_most_the_configured_number_at_once(
    database: Database, parallel: int, expected: int
) -> None:
    """Seit 2.5.0 einstellbar (INVENTORY_PARALLEL, Vorgabe 4); 1 = einer nach dem anderen."""
    for number in range(6):
        add_system(database, f"s{number}.firma.example")
    lock = threading.Lock()
    running = peak = 0

    def query(host, settings):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        # Warten, bis so viele gleichzeitig laufen wie erlaubt (höchstens 5 s), statt einer
        # festen Pause: Unter Last startete der dritte Thread sonst erst nach dem ersten Ende.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with lock:
                if peak >= expected:
                    break
            time.sleep(0.005)
        with lock:
            running -= 1
        return remote.Outcome(payload=payload())

    worker = service(database, query, replace(ACCOUNT, parallel=parallel))
    assert worker.run_once(force=True) == (6, 0)
    assert peak == expected


def test_parallel_setting_has_limits() -> None:
    assert load_inventory_settings({}).parallel == 4
    assert load_inventory_settings({"INVENTORY_PARALLEL": "1"}).parallel == 1


def test_querying_now_never_switches_a_system_to_automatic(database: Database) -> None:
    """Bis 2.6.3 stellte „Jetzt abfragen“ (auch nach einer Installation) auf automatisch um."""
    systems = SystemRepository(database)
    external = systems.store_report(parse_report(report(name="db01.firma.example"))).system_id
    manual = add_system(database, "dateiserver.firma.example")
    systems.set_inventory(manual, INVENTORY_NONE)
    asked: list[str] = []

    def query(host, settings):
        asked.append(host)
        return remote.Outcome(payload=payload())

    worker = service(database, query)
    assert worker.check_one(external, now=NOW) is None
    assert worker.check_one(manual, now=NOW) is None
    assert worker.start_one(external) is False
    assert asked == []
    assert systems.get_system(external).inventory == INVENTORY_EXTERN
    assert systems.get_system(manual).inventory == INVENTORY_NONE


def test_a_rename_or_delete_during_the_query_wins(database: Database) -> None:
    """Der Lauf kennt den Namen vom Beginn; bis 2.6.3 schrieb er ihn zurück."""
    system_id = add_system(database)
    systems = SystemRepository(database)

    def rename_meanwhile(host, settings):
        systems.rename_system(system_id, "neu01.firma.example")
        return remote.Outcome(payload=payload())

    service(database, rename_meanwhile).check_one(system_id, now=NOW)
    assert systems.get_system(system_id).name == "neu01.firma.example"

    def delete_meanwhile(host, settings):
        with database.transaction() as conn:
            conn.execute("DELETE FROM servers WHERE system_id = ?", (system_id,))
            conn.execute("DELETE FROM systems WHERE id = ?", (system_id,))
        return remote.Outcome(payload=payload())

    service(database, delete_meanwhile).check_one(system_id, now=NOW)
    assert systems.get_system(system_id) is None
    assert [s.name for s in systems.list_systems()] == []


def test_a_long_ws_management_fault_is_cut_to_its_first_line() -> None:
    """Rohtext vom Server nur in der ersten Zeile, höchstens 120 Zeichen."""
    reason = "Der WS-Management-Dienst kann die Anforderung nicht verarbeiten. " * 4 + "\nZeile 2"
    outcome = winrm_client.classify(WSManFaultError(5, "host", reason, None, None, None))
    assert outcome.reason == remote.REASON_QUERY
    assert len(outcome.error) <= remote.MAX_REMOTE_LENGTH
    assert "Zeile 2" not in outcome.error

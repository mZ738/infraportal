"""Software Stufe 2 (2.2.0): Installation auf einem Server.

Ein echter Server kommt nicht vor: ``FakeTarget`` ersetzt Kopie und Start. Den Weg über SMB und
WinRM prüft nur ein Lauf gegen einen echten Windows-Server.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import BinaryIO

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.software.deploy import (
    STATE_FAILED,
    STATE_OK,
    STATE_REBOOT,
    STATE_SKIPPED,
    DeployError,
    Installer,
    JobFields,
    JobStore,
    check_args,
    command,
    effective_args,
    result_state,
    run_script,
)
from infraportal.software.installer import KIND_EXE, KIND_INNO, KIND_MSI, KIND_NSIS
from infraportal.software.repository import SoftwareRepository
from infraportal.software.scanner import Scanner
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import csrf_from, login
from .test_software import (  # noqa: F401 - Fixtures
    IIS_SOFTWARE,
    NOW,
    OTHER,
    client,
    database,
    fake_installers,
    inventory,
    put,
    settings,
    share,
    system_report,
)

SERVER = "app01.firma.example"
SECRET = "Sehr-geheimes-Kennwort-4711"


class FakeTarget:
    """Server-Attrappe: merkt sich Aufrufe; ``on_run`` spielt die Wirkung der Installation."""

    def __init__(self, exit_code: int | None = 0, on_run=None, gate: threading.Event | None = None):
        self.exit_code = exit_code
        self.on_run = on_run
        self.gate = gate
        self.calls: list[tuple] = []
        self.credentials: tuple[str, str, str] | None = None
        self.corrupt = False
        self.host = ""
        self.hosts: list[str] = []
        self.exit_codes: dict[str, int] = {}
        self.reject: set[str] = set()

    def factory(self, host: str, username: str, password: str) -> FakeTarget:
        self.credentials = (host, username, password)
        self.host = host
        self.hosts.append(host)
        return self

    def copy(self, source: BinaryIO, name: str) -> tuple[str, str]:
        if self.host in self.reject:
            raise DeployError("Kopie nach C$ fehlgeschlagen: Anmeldung abgewiesen", auth=True)
        data = source.read()
        self.calls.append(("copy", name, len(data)))
        digest = "0" * 64 if self.corrupt else hashlib.sha256(data).hexdigest()
        return f"C:\\Windows\\Temp\\{name}", digest

    def run(self, program: str, arguments: str, timeout_seconds: int) -> int | None:
        self.calls.append(("run", program, arguments, timeout_seconds))
        if self.gate is not None:
            self.gate.wait(10)
        if self.on_run is not None:
            self.on_run()
        return self.exit_codes.get(self.host, self.exit_code)

    def remove(self, name: str) -> None:
        self.calls.append(("remove", name))

    def close(self) -> None:
        self.calls.append(("close",))


def installer_of(client: TestClient) -> Installer:  # noqa: F811
    return client.app.state.software.state.installer


def add_product(db: Database, cfg: Settings, name: str, folder: Path, *, key: str = "") -> int:
    repository = SoftwareRepository(db)
    product_id = repository.add_product(name, str(folder), now=NOW)
    Scanner(db, cfg.software).run_one(product_id)
    if key:
        repository.set_rule(product_id, key=key, name="", publisher="")
    return product_id


def start(client: TestClient, product_id: int, **changes: str):  # noqa: F811
    form = client.get(f"/software/products/{product_id}/install", params={"system": "1"})
    data = {
        "system": "1",
        "account": "FIRMA\\adm-test",
        "password": SECRET,
        "csrf_token": csrf_from(form.text),
    }
    data.update(changes)
    return client.post(
        f"/software/products/{product_id}/install", data=data, follow_redirects=False
    )


# --- Rechnung ------------------------------------------------------------------------------


def test_arguments_and_command_per_kind() -> None:
    assert effective_args("", KIND_MSI) == "/qn /norestart"
    assert effective_args("", KIND_NSIS) == "/S"
    assert effective_args("", KIND_INNO).startswith("/VERYSILENT")
    assert effective_args("", KIND_EXE) is None
    assert effective_args(" /quiet ", KIND_EXE) == "/quiet"
    assert command(KIND_MSI, "C:\\T\\a.msi", "/qn /norestart", "C:\\T\\a.log") == (
        "msiexec.exe",
        '/i "C:\\T\\a.msi" /qn /norestart /l*v "C:\\T\\a.log"',
    )
    assert command(KIND_NSIS, "C:\\T\\a.exe", "/S", "x") == ("C:\\T\\a.exe", "/S")
    assert check_args("  /S  ") == "/S"
    with pytest.raises(ValueError, match="Zeilenumbr"):
        check_args("/S\n/x")
    with pytest.raises(ValueError, match="500"):
        check_args("x" * 501)


def test_exit_codes() -> None:
    assert result_state(KIND_MSI, 0) == STATE_OK
    assert result_state(KIND_MSI, 3010) == STATE_REBOOT
    assert result_state(KIND_MSI, 1641) == STATE_REBOOT
    assert result_state(KIND_MSI, 1603) == STATE_FAILED
    # 3010 hat nur bei MSI diese Bedeutung.
    assert result_state(KIND_NSIS, 3010) == STATE_FAILED
    assert result_state(KIND_NSIS, 0) == STATE_OK


def test_remote_script_quotes_its_values() -> None:
    script = run_script("C:\\Temp\\it's.exe", "/D='C:\\Program Files'", 60)
    assert "-FilePath 'C:\\Temp\\it''s.exe'" in script
    assert "-ArgumentList '/D=''C:\\Program Files'''" in script
    assert "WaitForExit(60000)" in script
    assert "-ArgumentList" not in run_script("a.exe", "", 5)


# --- Ablauf --------------------------------------------------------------------------------


def test_install_copies_runs_cleans_up_and_reads_the_new_version(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)

    def installed() -> None:
        newer = [dict(item) for item in IIS_SOFTWARE]
        newer[1].update(name="PuTTY release 0.85 (64-bit)", version="0.85.0.0")
        SystemRepository(db).store_report(parse_report(system_report(SERVER, newer)))

    target = FakeTarget(on_run=installed)
    installer = installer_of(client)
    installer.target_factory = target.factory
    queried: list[int] = []
    installer.requery = queried.append

    page = client.get(f"/software/products/{product_id}")
    assert f'href="/software/products/{product_id}/install?system=1">Aktualisieren</a>' in page.text
    form = client.get(f"/software/products/{product_id}/install", params={"system": "1"})
    assert "putty-0.85.msi" in form.text
    assert "msiexec.exe /i &#34;C:\\Windows\\Temp\\putty-0.85.msi&#34; /qn /norestart" in form.text
    assert 'value="admin"' in form.text  # Konto vorbelegt mit dem angemeldeten Benutzer
    assert 'type="password"' in form.text

    with caplog.at_level(logging.DEBUG):
        done = start(client, product_id)
        assert done.status_code == 303
        assert done.headers["location"] == "/software/jobs/1"
        installer.wait(1)

    assert target.credentials == (SERVER, "FIRMA\\adm-test", SECRET)
    kinds = [call[0] for call in target.calls]
    assert kinds == ["copy", "run", "remove", "close"]
    assert target.calls[0][1] == "portal-install-1-putty-0.85.msi"
    assert target.calls[1][1:] == (
        "msiexec.exe",
        '/i "C:\\Windows\\Temp\\portal-install-1-putty-0.85.msi" /qn /norestart'
        ' /l*v "C:\\Windows\\Temp\\portal-install-1.log"',
        30 * 60,
    )
    assert queried == [1]

    job = installer.jobs.get(1)
    assert (job.state, job.exit_code, job.message) == (STATE_OK, 0, "Rückgabecode 0")
    assert (job.version_before, job.version_after) == ("0.83.0.0", "0.85.0.0")
    assert (job.actor, job.account, job.system) == ("admin", "FIRMA\\adm-test", SERVER)
    shown = client.get("/software/jobs/1").text
    assert "<strong>installiert</strong>" in shown
    assert "http-equiv" not in shown
    assert "0.85.0.0" in client.get("/software/jobs").text

    # Das Passwort steht in keiner Tabelle, keinem Log und auf keiner Seite.
    for path in settings.database_path.parent.glob(settings.database_path.name + "*"):
        assert SECRET.encode() not in path.read_bytes(), path.name
    assert SECRET not in caplog.text
    assert SECRET not in shown

    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'Software-Inst%'"
            " ORDER BY id"
        ).fetchall()
    assert rows == [
        (
            "Software-Installation starten",
            "PuTTY 0.85 auf app01.firma.example (Konto FIRMA\\adm-test)",
            "ok",
        ),
        (
            "Software-Installation beendet",
            "PuTTY 0.85 auf app01.firma.example: installiert, Rückgabecode 0",
            "ok",
        ),
    ]
    assert "Software-Installation beendet" in client.get("/admin/audit").text


def test_running_job_reloads_and_blocks_a_second_one_on_the_same_server(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    gate = threading.Event()
    target = FakeTarget(gate=gate)
    installer = installer_of(client)
    installer.target_factory = target.factory
    try:
        assert start(client, product_id).status_code == 303
        # Erst ansehen, wenn der Hintergrund-Thread im Lauf steckt: Vorher steht der Auftrag
        # noch auf „wartet“ (sonst scheitert der Test gelegentlich).
        deadline = time.monotonic() + 5
        while not any(call[0] == "run" for call in target.calls) and time.monotonic() < deadline:
            time.sleep(0.02)
        running = client.get("/software/jobs/1").text
        assert '<meta http-equiv="refresh" content="5">' in running
        assert '<span class="pill">läuft</span>' in running
        second = start(client, product_id)
        assert second.status_code == 409
        assert (
            "Auf diesen Servern wartet oder läuft schon eine Installation: app01.firma.example"
            in second.text
        )
    finally:
        gate.set()
    installer.wait(1)
    assert installer.jobs.get(1).state == STATE_OK
    assert installer.jobs.get(2) is None


@pytest.mark.parametrize(
    ("exit_code", "state", "message"),
    [
        (3010, STATE_REBOOT, "Rückgabecode 3010"),
        (1603, STATE_FAILED, "Rückgabecode 1603"),
        (
            None,
            STATE_FAILED,
            "Zeitgrenze von 30 Minuten überschritten; das Programm wurde beendet.",
        ),
    ],
)
def test_result_follows_the_exit_code(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
    exit_code: int | None,
    state: str,
    message: str,
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    target = FakeTarget(exit_code=exit_code)
    installer = installer_of(client)
    installer.target_factory = target.factory
    start(client, product_id)
    installer.wait(1)
    job = installer.jobs.get(1)
    assert (job.state, job.exit_code, job.message) == (state, exit_code, message)
    assert ("remove", "portal-install-1-putty-0.85.msi") in target.calls
    page = client.get("/software/jobs/1").text
    assert ("fehlgeschlagen" in page) == (state == STATE_FAILED)
    assert ("Neustart ausstehend" in page) == (state == STATE_REBOOT)


def test_changed_file_is_not_started(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    target = FakeTarget()
    target.corrupt = True
    installer = installer_of(client)
    installer.target_factory = target.factory
    start(client, product_id)
    installer.wait(1)
    job = installer.jobs.get(1)
    assert job.state == STATE_FAILED
    assert "hat sich seit dem Einlesen geändert" in job.message
    assert [call[0] for call in target.calls] == ["copy", "remove", "close"]


def test_unknown_kind_needs_own_arguments_and_nsis_uses_its_default(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    put(share / "tool", "tool-2.0.exe", "exe|2.0.0.0||Tool|Firma")
    tool = add_product(db, settings, "Tool", share / "tool", key="Tool")
    npp = add_product(db, settings, "Notepad++", share / "notepad++", key="Notepad++")
    login(client)
    target = FakeTarget()
    installer = installer_of(client)
    installer.target_factory = target.factory

    blocked = client.get(f"/software/products/{tool}/install", params={"system": "1"})
    assert "kennt das Portal keine Parameter" in blocked.text
    assert 'type="password"' not in blocked.text
    assert start(client, tool).status_code == 400
    assert installer.jobs.recent() == []

    page = client.get(f"/software/products/{tool}")
    assert "erst mit eigenen Parametern" in page.text
    saved = client.post(
        f"/software/products/{tool}/args",
        data={"args": "/quiet /norestart", "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert saved.headers["location"] == f"/software/products/{tool}?msg=args#installation"
    assert start(client, tool).status_code == 303
    installer.wait(1)
    assert target.calls[1][1:3] == (
        "C:\\Windows\\Temp\\portal-install-1-tool-2.0.exe",
        "/quiet /norestart",
    )

    assert start(client, npp).status_code == 303
    installer.wait(2)
    run = [call for call in target.calls if call[0] == "run"][-1]
    assert run[1:3] == ("C:\\Windows\\Temp\\portal-install-2-npp.8.9.9.1.exe", "/S")


def test_form_needs_server_account_and_password(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    installer = installer_of(client)
    installer.target_factory = FakeTarget().factory
    for field, changes in (
        ("password", {"password": ""}),
        ("account", {"account": " "}),
        ("system", {"system": "99"}),
    ):
        bad = start(client, product_id, **changes)
        assert bad.status_code == 400, field
        assert "<title>Fehler:" in bad.text
        assert f'href="#field-{field}"' in bad.text
        assert SECRET not in bad.text
    assert installer.jobs.recent() == []


def test_only_writers_install(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    inventory(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    Repository(db).create_user("mit", OTHER, ROLE_VIEWER, apps=["software"])
    login(client, "mit", OTHER)
    page = client.get(f"/software/products/{product_id}")
    assert "Aktualisieren" not in page.text
    assert 'id="installation"' not in page.text
    assert client.get(f"/software/products/{product_id}/install").status_code == 403
    token = csrf_from(client.get("/account").text)
    data = {"system": "1", "account": "x", "password": SECRET, "csrf_token": token}
    assert client.post(f"/software/products/{product_id}/install", data=data).status_code == 403
    assert (
        client.post(
            f"/software/products/{product_id}/args", data={"args": "/S", "csrf_token": token}
        ).status_code
        == 403
    )
    # Lesen dürfen sie die Aufträge.
    assert client.get("/software/jobs").status_code == 200


# --- Datenbank -----------------------------------------------------------------------------


def test_migration_from_schema_25_keeps_products_and_adds_jobs(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:25]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 25")
        conn.execute(
            "INSERT INTO software_products (id, name, folder, created_at)"
            " VALUES (3, 'PuTTY', '/mnt/software/putty', '2026-11-01T00:00:00Z')"
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 26
    product = SoftwareRepository(Database(path)).get_product(3)
    assert (product.name, product.install_args) == ("PuTTY", "")
    assert JobStore(Database(path)).recent() == []


def test_interrupted_jobs_do_not_stay_running(
    database: Database,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    inventory(database)
    product_id = add_product(database, settings, "PuTTY", share / "putty")
    product = SoftwareRepository(database).get_product(product_id)
    jobs = JobStore(database)
    inventory(database, "app02.firma.example")
    servers = [(1, SERVER, "0.83.0.0", None), (2, "app02.firma.example", "", None)]
    file = product.latest
    fields = JobFields(product.id, product.name, file.file_name, file.version, file.kind, "/qn")
    ids, busy = jobs.enqueue_fields(fields, servers, "admin", "adm")
    assert (ids, busy) == ([1, 2], [])
    assert [job.batch_id for job in jobs.batch(1)] == [1, 1]
    # Solange ein Auftrag wartet oder läuft, kommt auf demselben Server kein zweiter dazu.
    again = jobs.enqueue_fields(fields, servers[:1], "admin", "adm")
    assert again == ([], [SERVER])
    jobs.begin(1)
    assert jobs.abandon_running() == 2
    running, waiting = jobs.get(1), jobs.get(2)
    assert (running.state, waiting.state) == (STATE_FAILED, STATE_SKIPPED)
    assert "neu gestartet" in running.message
    assert "vor dem Start neu gestartet" in waiting.message
    assert running.finished_at is not None


def test_rejected_logon_names_the_account_format(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    """Ein lokales Konto ohne Servernamen weist SMB ab."""
    from infraportal.software.deploy import WindowsTarget

    class RejectedError(Exception):
        pass

    RejectedError.__name__ = "SMBAuthenticationError"

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RejectedError(f"Anmeldung mit {SECRET} abgelehnt")

    import smbclient

    original = smbclient.register_session
    smbclient.register_session = refuse
    try:
        db = Database(settings.database_path)
        inventory(db)
        product_id = add_product(db, settings, "PuTTY", share / "putty")
        login(client)
        installer = installer_of(client)
        installer.target_factory = lambda host, user, password: WindowsTarget(
            host, user, password, settings.inventory, 5
        )
        form = client.get(f"/software/products/{product_id}/install", params={"system": "1"})
        assert 'aria-describedby="field-account-hint"' in form.text
        assert "SERVERNAME\\benutzer" in form.text
        start(client, product_id, account="Administrator")
        installer.wait(1)
    finally:
        smbclient.register_session = original
    job = installer.jobs.get(1)
    assert job.state == STATE_FAILED
    assert job.message.startswith(
        "Kopie nach C$ auf app01.firma.example fehlgeschlagen (SMBAuthenticationError):"
        " Anmeldung abgewiesen."
    )
    assert "SERVERNAME\\benutzer" in job.message
    assert SECRET not in job.message


# --- Mehrere Server (2.3.0) ----------------------------------------------------------------

SERVERS = ("app01.firma.example", "app02.firma.example", "app03.firma.example")


def three_servers(db: Database) -> None:
    for name in SERVERS:
        inventory(db, name)


def start_many(client: TestClient, product_id: int, systems: list[str]):  # noqa: F811
    form = client.get(f"/software/products/{product_id}/install")
    return client.post(
        f"/software/products/{product_id}/install",
        data={
            "system": systems,
            "account": "FIRMA\\adm-test",
            "password": SECRET,
            "csrf_token": csrf_from(form.text),
        },
        follow_redirects=False,
    )


def test_several_servers_run_one_after_another_and_a_failure_does_not_stop_the_rest(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    three_servers(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    target = FakeTarget()
    target.exit_codes = {"app02.firma.example": 1603}
    installer = installer_of(client)
    installer.target_factory = target.factory

    page = client.get(f"/software/products/{product_id}")
    assert "Alle 3 Server mit Update vorwählen" in page.text
    assert (
        f"/software/products/{product_id}/install?system=1&amp;system=2&amp;system=3" in page.text
    )
    form = client.get(
        f"/software/products/{product_id}/install", params={"system": ["1", "3"]}
    ).text
    assert form.count('type="checkbox" name="system"') == 3
    assert 'value="1" checked' in form
    assert 'value="2" checked' not in form
    assert 'value="3" checked' in form
    assert "installiert: 0.83.0.0, Update möglich" in form

    done = start_many(client, product_id, ["1", "2", "3"])
    assert done.status_code == 303
    assert done.headers["location"] == "/software/jobs?batch=1"
    installer.wait(1)
    assert target.hosts == list(SERVERS)
    jobs = installer.jobs.batch(1)
    assert [(job.system, job.state, job.exit_code) for job in jobs] == [
        ("app01.firma.example", STATE_OK, 0),
        ("app02.firma.example", STATE_FAILED, 1603),
        ("app03.firma.example", STATE_OK, 0),
    ]
    overview = client.get("/software/jobs", params={"batch": "1"}).text
    assert "<h1>Installation auf 3 Servern</h1>" in overview
    assert "Abgeschlossen: 2 von 3 installiert." in overview
    assert "http-equiv" not in overview
    assert "Alle 3 Server dieses Starts" in client.get("/software/jobs/2").text
    assert client.get("/software/jobs", params={"batch": "99"}).status_code == 404
    with closing(sqlite3.connect(settings.database_path)) as conn:
        started = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Software-Installation starten'"
        ).fetchall()
        ended = conn.execute(
            "SELECT count(*) FROM audit_log WHERE action = 'Software-Installation beendet'"
        ).fetchone()[0]
    assert started == [
        (
            "PuTTY 0.85 auf app01.firma.example, app02.firma.example, app03.firma.example"
            " (Konto FIRMA\\adm-test)",
        )
    ]
    assert ended == 3


def test_rejected_logon_stops_the_remaining_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    three_servers(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    target = FakeTarget()
    target.reject = {"app01.firma.example"}
    installer = installer_of(client)
    installer.target_factory = target.factory
    start_many(client, product_id, ["1", "2", "3"])
    installer.wait(1)
    # Nur ein Versuch mit dem Konto: Die übrigen Server sieht es nicht.
    assert target.hosts == ["app01.firma.example"]
    jobs = installer.jobs.batch(1)
    assert [job.state for job in jobs] == [STATE_FAILED, STATE_SKIPPED, STATE_SKIPPED]
    assert jobs[1].message == (
        "Nicht gestartet: app01.firma.example hat die Anmeldung des Kontos abgewiesen."
    )
    overview = client.get("/software/jobs", params={"batch": "1"}).text
    assert overview.count("nicht gestartet") == 2
    assert "Abgeschlossen: 0 von 3 installiert." in overview


def test_waiting_jobs_reload_the_overview_and_block_their_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    three_servers(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    gate = threading.Event()
    target = FakeTarget(gate=gate)
    installer = installer_of(client)
    installer.target_factory = target.factory
    try:
        start_many(client, product_id, ["1", "2"])
        overview = client.get("/software/jobs", params={"batch": "1"}).text
        assert '<meta http-equiv="refresh" content="5">' in overview
        assert "Noch 2 von 2 Servern offen." in overview
        assert '<span class="pill">wartet</span>' in client.get("/software/jobs/2").text
        # Der wartende Server ist belegt, ein dritter nicht.
        assert start_many(client, product_id, ["2"]).status_code == 409
    finally:
        gate.set()
    installer.wait(1)
    assert [job.state for job in installer.jobs.batch(1)] == [STATE_OK, STATE_OK]


def test_migration_from_schema_26_keeps_jobs(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:26]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 26")
        conn.execute(
            "INSERT INTO software_jobs (id, product_name, file_name, version, kind, arguments,"
            " system_name, actor, account, state, exit_code, message, version_before,"
            " version_after, started_at, finished_at) VALUES (7, 'PuTTY', 'putty.msi', '0.85',"
            " 'msi', '/qn /norestart', 'app01.firma.example', 'admin', 'adm', 'ok', 0,"
            " 'Rückgabecode 0', '0.83.0.0', '0.85.0.0', '2026-11-15T15:18:00Z',"
            " '2026-11-15T15:19:00Z')"
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 27
    job = JobStore(Database(path)).get(7)
    assert (job.product, job.state, job.exit_code, job.version_after, job.batch_id) == (
        "PuTTY",
        STATE_OK,
        0,
        "0.85.0.0",
        7,
    )


# --- Suchfeld über der Serverauswahl (2.4.0) -----------------------------------------------


def test_install_page_offers_a_search_above_the_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    three_servers(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    page = client.get(f"/software/products/{product_id}/install").text
    # Ohne JavaScript bleibt das Feld ausgeblendet; es hat keinen Namen und wird nicht gesendet.
    assert '<div class="choice-search" data-choice-search hidden>' in page
    assert '<label for="system-search">Server suchen</label>' in page
    search = page.split('id="system-search"')[1].split(">")[0]
    assert "name=" not in search
    assert 'role="status" data-choice-status' in page
    assert "/software/static/choices.js?v=" in page
    assert page.index("data-choice-search") < page.index('type="checkbox" name="system"')
    script = client.get("/software/static/choices.js")
    assert script.status_code == 200
    # Enter im Suchfeld darf das Formular nicht absenden; Angekreuztes bleibt sichtbar.
    assert 'if (event.key === "Enter") event.preventDefault();' in script.text
    assert "choice.hidden = !(matches || isChecked);" in script.text

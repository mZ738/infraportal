"""Seit 3.59.0: ein bereitgestelltes Update über den SCCM-Client installieren.

Ein echter Server kommt nicht vor: ``FakeClient`` ersetzt den Server und spielt die Antwort des
Skripts. Der Aufruf im Client des Configuration Manager selbst ist an keinem Server gemessen.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.software.deploy import (
    STATE_FAILED,
    STATE_OK,
    STATE_REBOOT,
    STATE_SKIPPED,
    STATE_STARTED,
    DeployError,
    Installer,
    JobStore,
)
from infraportal.software.patchdeploy import (
    KIND_UPDATE,
    RESTART_ARGUMENT,
    install_script,
    parse_result,
    restart_script,
    valid_article,
)
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, csrf_from, load_settings_api, login
from .test_software import (  # noqa: F401 - Fixtures
    OTHER,
    TOKEN,
    client,
    database,
    fake_installers,
    settings,
    system_report,
)

SECRET = "Sehr-geheimes-Kennwort-4711"
ARTICLE = "5143580"
NAME = "2026-12 Cumulative Update for Microsoft server operating system (KB5143580)"
WEB, DB, APP = "web01.firma.example", "db01.firma.example", "app01.firma.example"


def update(state: int, article: str = ARTICLE, name: str = NAME) -> dict:
    return {"id": f"u-{article}", "article": article, "name": name, "state": str(state)}


def servers(db: Database) -> None:
    """web01 und db01 haben das Update offen (db01 wartet schon auf den Neustart), app01 nicht."""
    repository = SystemRepository(db)
    for name, updates in ((WEB, [update(0)]), (DB, [update(8)]), (APP, [update(0, "5140001")])):
        repository.store_report(parse_report({**system_report(name, []), "updates": updates}))


class FakeClient:
    """Server-Attrappe: merkt sich die Skripte und antwortet je Server mit einer Zeile."""

    def __init__(self, answer: str = "RESULT done") -> None:
        self.answer = answer
        self.answers: dict[str, str] = {}
        self.restart_answer = "RESULT restart 0"
        self.scripts: list[tuple[str, str, int]] = []
        self.credentials: list[tuple[str, str, str]] = []
        self.reject: set[str] = set()
        self.host = ""
        self.closed = 0

    def factory(self, host: str, username: str, password: str) -> FakeClient:
        self.credentials.append((host, username, password))
        self.host = host
        return self

    def script(self, text: str, timeout_seconds: int) -> list[str]:
        if self.host in self.reject:
            raise DeployError("Start über WinRM fehlgeschlagen: Anmeldung abgelehnt", auth=True)
        self.scripts.append((self.host, text, timeout_seconds))
        if "shutdown.exe" in text:
            return [self.restart_answer]
        return ["STARTED", self.answers.get(self.host, self.answer)]

    def close(self) -> None:
        self.closed += 1


def installer_of(client: TestClient) -> Installer:  # noqa: F811
    return client.app.state.software.state.installer


def start(client: TestClient, *systems: str, **changes: str):  # noqa: F811
    form = client.get(f"/software/patches/{ARTICLE}/install")
    data: dict[str, object] = {
        "system": list(systems) or ["1"],
        "account": "FIRMA\\adm-test",
        "password": SECRET,
        "when": "window",
        "csrf_token": csrf_from(form.text),
    }
    data.update(changes)
    return client.post(f"/software/patches/{ARTICLE}/install", data=data, follow_redirects=False)


def audit(cfg: Settings) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(cfg.database_path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'Patch-Inst%'"
            " ORDER BY id"
        ).fetchall()


# --- Skript und Ergebnis ------------------------------------------------------------------------


def test_script_installs_only_the_article_and_never_kills_anything() -> None:
    script = install_script(ARTICLE, 1800)
    assert "$article = '5143580'" in script
    assert "CCM_SoftwareUpdatesManager" in script
    assert "InstallUpdates([System.Management.ManagementObject[]]$start)" in script
    assert "AddSeconds(1800)" in script
    assert "Start-Sleep -Seconds 15" in script
    # Nach der Zeitgrenze arbeitet der Client weiter: kein Abbruch, kein Neustart.
    for word in ("taskkill", "Kill(", "shutdown", "Restart-Computer", "Stop-Process"):
        assert word not in script
    assert script.rstrip().endswith("'RESULT running ' + $last")


@pytest.mark.parametrize("article", ["", "5143580'; Restart-Computer", "51 43", "x" * 21, "a_b"])
def test_only_plain_articles_reach_a_script(article: str) -> None:
    assert not valid_article(article)
    with pytest.raises(ValueError, match="Artikel"):
        install_script(article, 60)


def test_restart_is_planned_with_a_delay_and_a_reason() -> None:
    script = restart_script()
    assert "shutdown.exe /r /t 60 /d p:2:17" in script
    assert script.rstrip().endswith("'RESULT restart ' + $LASTEXITCODE")


@pytest.mark.parametrize(
    ("line", "state", "text"),
    [
        ("RESULT done", STATE_OK, "nicht mehr als offen"),
        ("RESULT reboot", STATE_REBOOT, "verlangt einen Neustart"),
        ("RESULT none", STATE_SKIPPED, "inzwischen installiert oder nicht mehr bereitgestellt"),
        ("RESULT refused 5", STATE_FAILED, "abgelehnt (Rückgabewert 5)"),
        ("RESULT error 2149842976", STATE_FAILED, "Fehler (0x80240020)"),
        ("RESULT error -2145124320", STATE_FAILED, "Fehler (0x80240020)"),
        ("RESULT error", STATE_FAILED, "Fehler (ohne Code)"),
        ("RESULT waiting 14", STATE_STARTED, "wartet selbst: wartet auf Wartungsfenster"),
        ("RESULT running 5,7,7", STATE_STARTED, "Zuletzt: wird heruntergeladen, wird installiert"),
        ("RESULT running 99", STATE_STARTED, "Zustand 99"),
    ],
)
def test_result_line_becomes_state_and_text(line: str, state: str, text: str) -> None:
    outcome = parse_result(["etwas davor", line], 30)
    assert outcome.state == state
    assert text in outcome.message


@pytest.mark.parametrize("lines", [[], ["Fehlertext ohne Ergebnis"], ["RESULT unbekannt"]])
def test_missing_result_is_an_error_without_raw_text(lines: list[str]) -> None:
    with pytest.raises(DeployError) as caught:
        parse_result(lines, 30)
    assert "Fehlertext" not in str(caught.value)


# --- Ablauf -------------------------------------------------------------------------------------


def test_search_offers_installation_and_the_page_lists_only_deployed_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    search = client.get("/systems/patch-search", params={"q": "KB5143580"})
    assert (
        'href="/software/patches/5143580/install">Installieren, wo bereitgestellt (2)</a>'
        in search.text
    )
    page = client.get("/software/patches/KB5143580/install")
    assert page.status_code == 200
    assert NAME in page.text
    assert WEB in page.text
    assert DB in page.text
    assert APP not in page.text
    # Vorgewählt ist, wo noch zu installieren ist; db01 wartet nur auf den Neustart.
    assert 'name="system" value="1" checked> web01' in page.text
    assert 'name="system" value="2"> db01' in page.text
    assert "Neustart nötig, schon installiert" in page.text
    assert 'name="restart" value="1"' in page.text
    assert "putty" not in page.text.casefold()
    # Ein Artikel ohne Bereitstellung: Erklärung statt Formular.
    empty = client.get("/software/patches/5999999/install")
    assert "keinem Windows-Server bereitgestellt" in empty.text
    assert 'type="password"' not in empty.text
    assert client.get("/software/patches/a_b/install").status_code == 404


def test_install_runs_through_the_client_and_requeries(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient()
    installer = installer_of(client)
    installer.target_factory = fake.factory
    queried: list[int] = []
    installer.requery = queried.append

    with caplog.at_level(logging.DEBUG):
        done = start(client)
        assert done.status_code == 303
        assert done.headers["location"] == "/software/jobs/1"
        installer.wait(1)

    assert fake.credentials == [(WEB, "FIRMA\\adm-test", SECRET)]
    assert [(host, timeout) for host, _text, timeout in fake.scripts] == [(WEB, 30 * 60)]
    assert "$article = '5143580'" in fake.scripts[0][1]
    assert fake.closed == 1
    assert queried == [1]

    job = installer.jobs.get(1)
    assert (job.state, job.kind, job.product, job.version) == (
        STATE_OK,
        KIND_UPDATE,
        "KB5143580",
        "",
    )
    assert (job.file_name, job.arguments, job.product_id) == (NAME, "", None)
    assert (job.actor, job.account, job.system) == ("admin", "FIRMA\\adm-test", WEB)
    shown = client.get("/software/jobs/1").text
    assert "<strong>installiert</strong>" in shown
    assert "Update über den SCCM-Client" in shown
    assert "nicht durch das Portal" in shown
    assert "Version vorher" not in shown
    assert 'href="/systems/patch-search?q=KB5143580">Zur Patch-Suche</a>' in shown
    assert "KB5143580" in client.get("/software/jobs").text

    for path in settings.database_path.parent.glob(settings.database_path.name + "*"):
        assert SECRET.encode() not in path.read_bytes(), path.name
    assert SECRET not in caplog.text
    assert SECRET not in shown
    assert audit(settings) == [
        (
            "Patch-Installation starten",
            "KB5143580 auf web01.firma.example (Konto FIRMA\\adm-test)",
            "ok",
        ),
        (
            "Patch-Installation beendet",
            "KB5143580 auf web01.firma.example: installiert, Der Client nennt das Update nicht"
            " mehr als offen.",
            "ok",
        ),
    ]


def test_several_servers_and_each_result_has_its_state(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient()
    fake.answers = {WEB: "RESULT running 7", DB: "RESULT error 2149842976"}
    installer = installer_of(client)
    installer.target_factory = fake.factory
    queried: list[int] = []
    installer.requery = queried.append

    done = start(client, "1", "2")
    assert done.headers["location"] == "/software/jobs?batch=1"
    installer.wait(1)
    first, second = installer.jobs.batch(1)
    assert (first.system, first.state) == (WEB, STATE_STARTED)
    assert "Zeitgrenze von 30 Minuten erreicht; der Client arbeitet weiter" in first.message
    assert (second.system, second.state) == (DB, STATE_FAILED)
    assert "0x80240020" in second.message
    # Ohne sicheres Ende keine neue Abfrage: Sie zeigte nur den Zwischenstand.
    assert queried == []
    overview = client.get("/software/jobs?batch=1").text
    assert "0 von 2 installiert, 1 angestoßen und noch nicht abgeschlossen." in overview
    assert '<span class="pill">angestoßen, noch nicht abgeschlossen</span>' in overview
    assert (
        "angestoßen</span> Der Client des Servers arbeitet weiter"
        in client.get("/software/jobs/1").text
    )
    assert [row[2] for row in audit(settings)] == ["ok", "ok", "fehlgeschlagen"]


def test_rejected_logon_stops_the_remaining_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient()
    fake.reject = {WEB}
    installer = installer_of(client)
    installer.target_factory = fake.factory
    start(client, "1", "2")
    installer.wait(1)
    first, second = installer.jobs.batch(1)
    assert (first.state, second.state) == (STATE_FAILED, STATE_SKIPPED)
    assert "Anmeldung" in second.message
    assert fake.scripts == []


def test_one_job_per_server_across_products_and_patches(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    servers(db)
    login(client)
    # Ein wartender Auftrag einer anderen Art belegt den Server.
    JobStore(db).enqueue_fields(_fields("PuTTY"), [(1, WEB, "", None)], "admin", "adm")
    again = start(client)
    assert again.status_code == 409
    assert "wartet oder läuft schon eine Installation: web01.firma.example" in again.text
    assert SECRET not in again.text


def _fields(product: str):
    from infraportal.software.deploy import JobFields

    return JobFields(None, product, "putty.msi", "0.85", "msi", "/qn")


# --- Neustart -----------------------------------------------------------------------------------


def test_restart_only_when_the_client_asks_for_it(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient()
    fake.answers = {WEB: "RESULT done", DB: "RESULT reboot"}
    installer = installer_of(client)
    installer.target_factory = fake.factory
    queried: list[int] = []
    installer.requery = queried.append

    start(client, "1", "2", restart="1")
    installer.wait(1)
    first, second = installer.jobs.batch(1)
    assert (first.state, first.arguments) == (STATE_OK, RESTART_ARGUMENT)
    assert "Neustart" not in first.message
    assert second.state == STATE_REBOOT
    assert second.message.endswith("Neustart in 60 Sekunden ausgelöst.")
    restarts = [host for host, text, _ in fake.scripts if "shutdown.exe" in text]
    assert restarts == [DB]
    # Der Server fährt gerade herunter: keine Abfrage dorthin.
    assert queried == [1]
    assert "mit Neustart, wenn nötig" in audit(settings)[0][1]
    assert "Neustart, wenn nötig" in client.get("/software/jobs/2").text


def test_without_the_choice_the_portal_never_restarts(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient("RESULT reboot")
    installer = installer_of(client)
    installer.target_factory = fake.factory
    start(client, "2")
    installer.wait(1)
    job = installer.jobs.get(1)
    assert (job.state, job.message) == (
        STATE_REBOOT,
        "Installiert; der Client verlangt einen Neustart.",
    )
    assert not [text for _, text, _ in fake.scripts if "shutdown.exe" in text]


def test_failed_restart_is_named(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient("RESULT reboot")
    fake.restart_answer = "RESULT restart 5"
    installer = installer_of(client)
    installer.target_factory = fake.factory
    start(client, "2", restart="1")
    installer.wait(1)
    assert installer.jobs.get(1).message.endswith("Der Neustart ließ sich nicht auslösen.")


def test_no_restart_outside_the_window_of_the_server(tmp_path: Path) -> None:
    """„Sofort“ darf ein Admin auch außerhalb des Fensters; neu gestartet wird dort nicht."""
    from infraportal.web import create_app

    # Ein Fenster, das zum Zeitpunkt des Tests sicher zu ist: nur am anderen Wochentag.
    today = datetime.now(UTC).weekday()
    other = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")[(today + 3) % 7]
    cfg = load_settings_api(
        {
            **base_env(tmp_path),
            "API_TOKEN": TOKEN,
            "SOFTWARE_INSTALL_WINDOWS": f"*: {other} 12:00-13:00",
        }
    )
    app = create_app(cfg, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        servers(Database(cfg.database_path))
        login(test_client)
        fake = FakeClient("RESULT reboot")
        installer = installer_of(test_client)
        installer.target_factory = fake.factory
        done = start(test_client, "2", restart="1", when="now")
        assert done.status_code == 303
        installer.wait(1)
        job = installer.jobs.get(1)
        assert job.state == STATE_REBOOT
        assert job.message.endswith("Das Fenster des Servers ist geschlossen.")
        assert not [text for _, text, _ in fake.scripts if "shutdown.exe" in text]


# --- Rechte und Eingaben ------------------------------------------------------------------------


def test_only_writers_install_and_only_admins_restart(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    servers(db)
    users = Repository(db)
    users.create_user("liest", OTHER, ROLE_VIEWER, apps=["software", "systems"])
    users.create_user("schreibt", OTHER, ROLE_USER, apps=["software", "systems"])
    fake = FakeClient()
    installer_of(client).target_factory = fake.factory

    login(client, "liest", OTHER)
    assert client.get(f"/software/patches/{ARTICLE}/install").status_code == 403
    token = csrf_from(client.get("/account").text)
    data = {"system": "1", "account": "x", "password": SECRET, "csrf_token": token}
    assert client.post(f"/software/patches/{ARTICLE}/install", data=data).status_code == 403
    client.post("/logout", data={"csrf_token": token})

    login(client, "schreibt", OTHER)
    page = client.get(f"/software/patches/{ARTICLE}/install")
    assert page.status_code == 200
    assert 'name="restart"' not in page.text
    assert 'value="now"' not in page.text
    refused = start(client, restart="1")
    assert refused.status_code == 400
    assert "Den Neustart dürfen nur Admins wählen." in refused.text
    assert SECRET not in refused.text
    assert fake.scripts == []
    assert start(client).status_code == 303
    installer_of(client).wait(1)
    assert installer_of(client).jobs.get(1).state == STATE_OK


def test_form_needs_server_account_and_password(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    servers(Database(settings.database_path))
    login(client)
    fake = FakeClient()
    installer_of(client).target_factory = fake.factory
    # app01 hat das Update nicht bereitgestellt: nicht wählbar.
    for changes, message in (
        ({"system": ["3"]}, "Bitte mindestens einen Server wählen."),
        ({"account": " "}, "Bitte das Konto angeben."),
        ({"password": ""}, "Bitte das Passwort eingeben."),
    ):
        response = start(client, **changes)
        assert response.status_code == 400
        assert message in response.text
    assert fake.scripts == []
    assert installer_of(client).jobs.recent() == []


# --- Datenbank ----------------------------------------------------------------------------------


def test_migration_from_schema_84_keeps_jobs_and_allows_the_new_state(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:84]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 84")
        conn.execute(
            "INSERT INTO software_jobs (id, product_name, file_name, version, kind, arguments,"
            " system_name, actor, account, state, started_at, batch_id, not_before, schedule)"
            " VALUES (7, 'PuTTY', 'putty-0.85.msi', '0.85', 'msi', '/qn', 'app01', 'admin',"
            " 'adm', 'ok', '2026-12-01T10:00:00Z', 7, '2026-12-01T09:00:00Z', 'window')"
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 85
    jobs = JobStore(Database(path))
    job = jobs.get(7)
    assert (job.product, job.state, job.batch_id, job.schedule) == ("PuTTY", "ok", 7, "window")
    assert job.not_before == datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    jobs.finish(7, STATE_STARTED, "angestoßen", None, "")
    assert jobs.get(7).title == "angestoßen, noch nicht abgeschlossen"


def test_the_server_list_narrows_by_product_and_environment(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    """Seit 3.61.0: Zur Wahl steht, was an den Servern mit dem offenen Update eingetragen ist;
    der Filter zeigt nur passende Server und wählt nur unter ihnen vor."""
    db = Database(settings.database_path)
    servers(db)
    now = "2026-12-14 08:00:00"
    rows = (
        (WEB, 1, "Webshop, Intranet", "Produktion"),
        (DB, 2, "Webshop", "Test"),
        (APP, 3, "Archiv", "Entwicklung"),
    )
    with closing(sqlite3.connect(db.path)) as conn, conn:
        for name, system_id, products, environment in rows:
            conn.execute(
                "INSERT INTO servers (name, created_at, updated_at, system_id, products,"
                " environment) VALUES (?, ?, ?, ?, ?, ?)",
                (name, now, now, system_id, products, environment),
            )
    login(client)
    url = "/software/patches/5143580/install"
    page = client.get(url).text
    # app01 hat das Update nicht offen: Sein Produkt und seine Umgebung stehen nicht zur Wahl.
    assert '<option value="Intranet">' in page
    assert '<option value="Webshop">' in page
    assert "Archiv" not in page
    assert '<option value="Produktion">' in page
    assert "Entwicklung" not in page
    assert "2 Server." in page
    assert "Webshop, Intranet · " in page

    intranet = client.get(url, params={"product": "Intranet"}).text
    assert 'value="1" checked> web01' in intranet
    assert 'name="system" value="2"' not in intranet
    assert "1 von 2 Servern, Produkt „Intranet“" in intranet
    assert '<option value="Intranet" selected>' in intranet

    test = client.get(url, params={"product": "Webshop", "environment": "Test"}).text
    assert 'name="system" value="1"' not in test
    assert 'name="system" value="2"> db01' in test
    # Der Filter bleibt beim Absenden in der Adresse, damit ein Fehler dieselbe Liste zeigt.
    assert f'action="{url}?product=Webshop&amp;environment=Test"' in test

    nothing = client.get(url, params={"product": "Intranet", "environment": "Test"}).text
    assert "Kein Server mit diesem Produkt und dieser Umgebung" in nothing
    # Ein unbekannter Wert filtert nicht.
    assert "2 Server." in client.get(url, params={"product": "Gibt es nicht"}).text
    # Ein ausdrücklich gewählter Server bleibt sichtbar, auch wenn er nicht zum Filter passt.
    kept = client.get(url, params={"product": "Intranet", "system": "2"}).text
    assert 'name="system" value="2" checked> db01' in kept

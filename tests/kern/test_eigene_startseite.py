"""Seit 4.10.0: eigene Startseite. Über den Kacheln steht der Block „Für mich“ aus Bausteinen
(web/home_widgets.py); welche dort stehen, ordnet jeder unter Konto → Startseite
(web/home_page.py, web/home_layout.py)."""

from __future__ import annotations

import re
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertRepo
from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.licenses.models import CredentialInput, LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring import alertmanager
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient, BundleError
from infraportal.monitoring.maintenance_scope import SCOPE_ALL, Scope
from infraportal.monitoring.plans import PlanInput, PlanRepository
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.owners import OwnerStore
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.tasks.models import PRIORITY_HIGH, TaskInput
from infraportal.tasks.repository import TaskRepository
from infraportal.web import home_widgets
from infraportal.web.common import own_account_post
from infraportal.web.home_layout import (
    DEFAULT_DAYS,
    WIDTH_FULL,
    WIDTH_HALF,
    HomeLayoutStore,
    UnknownWidgetError,
)
from infraportal.web.home_widgets import ALERT_TIMEOUT, WIDGETS, AlertBoard

from ..certificates.conftest import make_bundle
from ..conftest import TEST_PASSWORD, base_env, csrf_from, login, make_client, undo_ticket_reference

OTHER = "Anderes-Passwort-123!"
STAMP = "2026-12-01T00:00:00Z"
KEYS = [widget.key for widget in WIDGETS]
REAL_ALERTS = AlertmanagerClient.alerts
"""Die Fixture ersetzt die Abfrage; ein Test des Zeitlimits braucht die echte."""
ALL = frozenset(KEYS)


@dataclass(frozen=True)
class World:
    settings: Settings
    database: Database
    today: date
    ids: dict[str, int]
    servers: dict[str, int]


def _system(database: Database, name: str, team: str) -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    system_id = SystemRepository(database).store_report(report).system_id
    with database.transaction() as conn:
        changed = conn.execute(
            "UPDATE servers SET team = ? WHERE system_id = ?", (team, system_id)
        ).rowcount
        if not changed:
            conn.execute(
                "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (system_id, name, team, STAMP, STAMP),
            )
    return system_id


def _certificate(database: Database, name: str, day: date, team: str, serial: int) -> None:
    creator = Repository(database).active_user(1)
    assert creator is not None
    not_after = datetime.combine(day, time(12, 0), UTC)
    parsed = parse_certificate_file(make_bundle(name, not_after=not_after, serial=serial).leaf_pem)
    CertRepo(database).add_certificate(
        parsed.certificate,
        metadata=CertificateMetadata(team=team),
        source_filename=f"{name}.pem",
        created_by=creator,
    )


def _plan(day: date, comment: str = "Updates") -> PlanInput:
    return PlanInput(
        rhythm="daily",
        start_time=time(22, 0),
        minutes=120,
        valid_from=day,
        valid_until=day,
        comment=comment,
    )


def _alert(name: str, server: str, server_id: int, team: str, severity: str = "warning") -> Alert:
    return Alert(
        fingerprint=f"{name}-{server}",
        labels={
            "alertname": name,
            "severity": severity,
            "server": server,
            "server_id": str(server_id),
            "sachgebiet": team,
        },
        annotations={"summary": f"{name} auf dem Server"},
        starts_at=datetime.now(UTC) - timedelta(hours=1),
        state="active",
        silenced_by=(),
        inhibited_by=(),
    )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """admin sieht alles. anna darf alle vier Anwendungen und ist auf Betrieb eingeschränkt;
    tina darf nur die Aufgaben; ohne hat keine der Anwendungen eines Bausteins."""
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }
    settings = load_settings(env)
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    users.create_user("admin", TEST_PASSWORD)
    apps = ["tasks", "certmanager", "licenses", "monitoring", "systems"]
    users.create_user("anna", OTHER, ROLE_USER, apps=apps)
    users.set_teams("anna", ("Betrieb",), restricted=True)
    users.create_user("tina", OTHER, ROLE_VIEWER, apps=["tasks"])
    users.create_user("ohne", OTHER, ROLE_USER, apps=["firewall"])
    with database.connect() as conn:
        ids = {r["username"]: r["id"] for r in conn.execute("SELECT id, username FROM users")}
    servers = {
        "srv-app-01": _system(database, "srv-app-01", "Betrieb"),
        "srv-net-01": _system(database, "srv-net-01", "Netz"),
    }
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: [])
    today = datetime.now(settings.display_timezone).date()
    return World(settings, database, today, ids, servers)


@pytest.fixture
def client(world: World):
    with make_client(world.settings) as test_client:
        yield test_client


def _as(client: TestClient, name: str) -> TestClient:
    client.cookies.clear()
    password = TEST_PASSWORD if name == "admin" else OTHER
    assert login(client, name, password).status_code == 303
    return client


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _widget(html: str, key: str) -> str:
    """Der Baustein auf der Startseite als Text; leer, wenn er nicht dasteht."""
    found = re.search(rf'<section class="hw [^"]*" id="baustein-{key}".*?</section>', html, re.S)
    return _text(found.group(0)) if found else ""


def _shown(html: str) -> list[str]:
    return re.findall(r'<section class="hw [^"]*" id="baustein-([a-z]+)"', html)


def _listed(client: TestClient) -> list[str]:
    """Bausteine in der Liste im Konto, in ihrer Reihenfolge."""
    return re.findall(r'<li id="baustein-([a-z]+)">', client.get("/account").text)


def _post(client: TestClient, action: str, **fields: str) -> str:
    """Drückt einen Knopf der Verwaltung wie der Browser; nennt Meldung und Sprungmarke."""
    page = client.get("/account").text
    assert f'action="/account/startseite/{action}"' in page
    answer = client.post(
        f"/account/startseite/{action}",
        data={"csrf_token": csrf_from(page), **fields},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    return answer.headers["location"].removeprefix("/account?msg=")


def _fill(world: World) -> None:
    """Je Baustein Einträge in Betrieb (annas Sachgebiet) und in Netz."""
    database, today = world.database, world.today
    tasks = TaskRepository(database)
    now = datetime.now(UTC)
    anna = world.ids["anna"]
    for title, due, priority in (
        ("Zertifikat erneuern", today - timedelta(days=2), "normal"),
        ("Lizenz verlängern", today, PRIORITY_HIGH),
        ("Runbook durchsehen", None, "normal"),
        ("Patchfenster vorbereiten", today + timedelta(days=40), "normal"),
        ("Regeln prüfen", today + timedelta(days=50), "normal"),
    ):
        tasks.create(
            TaskInput(title=title, team="Betrieb", assignee_id=anna, due_on=due, priority=priority),
            actor="admin",
            now=now,
        )
    tasks.create(
        TaskInput(title="Fremde Aufgabe", team="Betrieb", assignee_id=world.ids["tina"]),
        actor="admin",
        now=now,
    )
    _certificate(database, "betrieb.firma.example", today + timedelta(days=3), "Betrieb", 0x61)
    _certificate(database, "netz.firma.example", today + timedelta(days=4), "Netz", 0x62)
    _certificate(database, "spaeter.firma.example", today + timedelta(days=20), "Betrieb", 0x63)
    licenses = LicenseRepository(database)
    licenses.save_license(
        LicenseInput(product="Datenbank", ends_on=today + timedelta(days=10), team="Betrieb")
    )
    licenses.save_credential(
        CredentialInput(name="svc-backup", expires_on=today + timedelta(days=6), team="Betrieb")
    )
    plans = PlanRepository(database)
    plans.add(world.servers["srv-app-01"], _plan(today), created_by="admin")
    plans.add(world.servers["srv-net-01"], _plan(today, "Switch"), created_by="admin")
    owners = OwnerStore(database)
    owners.save(world.servers["srv-app-01"], owner_id=anna, deputy_id=None, note="", by="admin")
    owners.save(
        world.servers["srv-net-01"],
        owner_id=world.ids["admin"],
        deputy_id=None,
        note="",
        by="admin",
    )


def _alerts(world: World) -> list[Alert]:
    return [
        _alert("LaufwerkFastVoll", "srv-app-01", world.servers["srv-app-01"], "Betrieb"),
        _alert("ServerNichtDa", "srv-app-01", world.servers["srv-app-01"], "Betrieb", "critical"),
        _alert("SicherungAlt", "srv-net-01", world.servers["srv-net-01"], "Netz"),
        _alert("Watchdog", "", 0, ""),
    ]


# --- Vorgabe und Recht --------------------------------------------------------------------------


def test_default_shows_every_widget_in_fixed_order(client: TestClient) -> None:
    page = _as(client, "admin").get("/").text
    assert _shown(page) == KEYS == ["aufgaben", "ablauf", "alarme", "wartung"]
    assert 'id="fuer-mich">Für mich</h2>' in page
    assert '<a class="button" href="/account#bausteine">Bausteine anpassen</a>' in page
    assert "hw-full" not in page
    # Der Block steht über den Kacheln der Anwendungen.
    assert page.index('class="home-me"') < page.index('<ul class="tiles"')
    assert _listed(client) == KEYS


def test_a_widget_needs_the_right_to_its_application(client: TestClient) -> None:
    page = _as(client, "tina").get("/").text
    assert _shown(page) == ["aufgaben"]
    assert _listed(client) == ["aufgaben"]
    account = client.get("/account").text
    assert "Läuft bald ab" not in account
    assert 'action="/account/startseite/hinzufuegen"' not in account


def test_without_any_right_the_block_is_gone(client: TestClient) -> None:
    page = _as(client, "ohne").get("/").text
    assert "Für mich" not in page
    assert 'class="tile"' in page
    account = client.get("/account").text
    assert "Für dein Konto gibt es noch keinen Baustein." in account
    assert 'action="/account/startseite/' not in account


def test_the_right_is_checked_on_every_request(client: TestClient, world: World) -> None:
    _as(client, "anna")
    assert _post(client, "hoch", widget="wartung") == "home_saved#baustein-wartung"
    assert _shown(client.get("/").text) == ["aufgaben", "ablauf", "wartung", "alarme"]
    users = Repository(world.database)
    users.set_app_role("anna", "monitoring", "none")
    assert _shown(client.get("/").text) == ["aufgaben", "ablauf"]
    assert _listed(client) == ["aufgaben", "ablauf"]
    page = client.get("/account").text
    stale = client.post(
        "/account/startseite/hoch",
        data={"csrf_token": csrf_from(page), "widget": "wartung"},
        follow_redirects=False,
    )
    assert stale.headers["location"] == "/account?msg=home_invalid#bausteine"
    # Mit dem Recht steht der Baustein wieder an seinem Platz.
    users.set_app_role("anna", "monitoring", "viewer")
    assert _shown(client.get("/").text) == ["aufgaben", "ablauf", "wartung", "alarme"]


def test_a_disabled_application_takes_its_widget_along(world: World) -> None:
    settings = load_settings(
        {
            **base_env(world.settings.database_path.parent),
            "APPS_DISABLED": "tasks",
        }
    )
    with make_client(settings) as client:
        # Ohne eingerichtetes Monitoring-Bündel gibt es auch den Baustein der Alarme nicht.
        assert _shown(_as(client, "admin").get("/").text) == ["ablauf", "wartung"]


# --- Inhalt -------------------------------------------------------------------------------------


def test_my_tasks_counts_and_lists_the_most_urgent(client: TestClient, world: World) -> None:
    _fill(world)
    box = _widget(_as(client, "anna").get("/").text, "aufgaben")
    assert box.startswith("Meine Aufgaben 5 offene Aufgaben")
    assert "1 überfällig 1 heute" in box
    assert "überfällig Zertifikat erneuern fällig seit 2 Tagen · Offen · Sachgebiet Betrieb" in box
    assert "heute Lizenz verlängern Offen · Priorität hoch" in box
    # Drei Zeilen in halber Breite, der Rest als Zahl; fremde Aufgaben stehen nicht da.
    assert "und 2 weitere" in box
    assert "Runbook" not in box
    assert "Fremde Aufgabe" not in box
    assert box.endswith("Alle meine Aufgaben")
    page = client.get("/").text
    assert '<span class="hw-count hw-hot">5<span class="visually-hidden">' in page
    assert re.search(r'<a href="/tasks/\d+">Zertifikat erneuern</a>', page)


def test_full_width_shows_twice_as_many_rows(client: TestClient, world: World) -> None:
    _fill(world)
    _as(client, "anna")
    assert _post(client, "optionen", widget="aufgaben", width="full") == (
        "home_saved#baustein-aufgaben"
    )
    page = client.get("/").text
    assert 'class="hw tone-tasks hw-full" id="baustein-aufgaben"' in page
    box = _widget(page, "aufgaben")
    assert "Runbook durchsehen" in box
    assert "weitere" not in box
    assert 'value="full" selected' in client.get("/account").text


def test_expiring_follows_team_and_period(client: TestClient, world: World) -> None:
    _fill(world)
    box = _widget(_as(client, "anna").get("/").text, "ablauf")
    assert box.startswith("Läuft bald ab 3 Abläufe")
    assert "in 3 Tagen betrieb.firma.example Zertifikat · Sachgebiet Betrieb" in box
    assert "in 6 Tagen svc-backup Zugang · Sachgebiet Betrieb" in box
    assert "in 10 Tagen Datenbank Lizenz · Sachgebiet Betrieb" in box
    assert "netz.firma.example" not in box
    assert "spaeter" not in box
    assert box.endswith("Im Kalender ansehen nächste 14 Tage, meine Sachgebiete")
    assert 'href="/calendar?aus=wartung,aufgaben"' in client.get("/").text
    assert 'name="days"' in client.get("/account").text

    assert _post(client, "optionen", widget="ablauf", width="half", days="30") == (
        "home_saved#baustein-ablauf"
    )
    box = _widget(client.get("/").text, "ablauf")
    assert "in 20 Tagen spaeter.firma.example" in box
    assert "nächste 30 Tage" in box
    assert _post(client, "optionen", widget="ablauf", width="half", days="7") == (
        "home_saved#baustein-ablauf"
    )
    box = _widget(client.get("/").text, "ablauf")
    assert box.startswith("Läuft bald ab 2 Abläufe")
    assert "Datenbank" not in box

    # Ein Admin ohne Einschränkung sieht auch das andere Sachgebiet.
    everything = _widget(_as(client, "admin").get("/").text, "ablauf")
    assert "netz.firma.example" in everything
    assert "meine Sachgebiete" not in everything


def test_maintenance_of_today_follows_team(client: TestClient, world: World) -> None:
    _fill(world)
    box = _widget(_as(client, "anna").get("/").text, "wartung")
    assert box.startswith("Wartung heute 1 Wartungen heute")
    assert "srv-app-01 Wartungsfenster · Sachgebiet Betrieb" in box
    assert "22:00" in box
    assert "srv-net-01" not in box
    assert "srv-net-01" in _widget(_as(client, "admin").get("/").text, "wartung")


def test_alerts_of_my_servers(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill(world)
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: _alerts(world))
    box = _widget(_as(client, "anna").get("/").text, "alarme")
    assert box.startswith("Alarme meiner Server 2 offene Alarme")
    # Kritisch zuerst; der Server eines anderen und der Watchdog fehlen.
    assert box.index("kritisch srv-app-01: ServerNichtDa") < box.index("Warnung srv-app-01:")
    assert "srv-net-01" not in box
    assert "Watchdog" not in box
    assert re.search(r"Alle Alarme Stand \d\d:\d\d Uhr$", box)


def test_alerts_respect_the_team_restriction(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auch beim eigenen Server zählt für einen Eingeschränkten das Label des Sachgebiets,
    wie in der Anwendung Monitoring."""
    _fill(world)
    foreign = _alert("LaufwerkFastVoll", "srv-app-01", world.servers["srv-app-01"], "Netz")
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: [foreign])
    assert "Keine offenen Alarme." in _widget(_as(client, "anna").get("/").text, "alarme")


def test_acknowledged_alerts_are_not_open(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill(world)
    quiet = _alert("LaufwerkFastVoll", "srv-app-01", world.servers["srv-app-01"], "Betrieb")
    quiet = Alert(**{**quiet.__dict__, "silenced_by": ("abc",), "state": "suppressed"})
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: [quiet])
    assert "Keine offenen Alarme." in _widget(_as(client, "anna").get("/").text, "alarme")


# --- Leer ---------------------------------------------------------------------------------------


def test_empty_widgets_stay_and_say_so(client: TestClient, world: World) -> None:
    PlanRepository(world.database).add(
        Scope(SCOPE_ALL), _plan(world.today + timedelta(days=5), "Patchtag"), created_by="admin"
    )
    page = _as(client, "anna").get("/").text
    assert _shown(page) == KEYS
    tasks = _widget(page, "aufgaben")
    assert "0 offene Aufgaben" in tasks
    assert "Nichts fällig." in tasks
    expiring = _widget(page, "ablauf")
    assert "Nichts läuft ab. In den nächsten 14 Tagen ist nichts eingetragen." in expiring
    alerts = _widget(page, "alarme")
    assert "Keine offenen Alarme. Du bist bei keinem Server als verantwortliche Person" in alerts
    maintenance = _widget(page, "wartung")
    assert "Heute ist keine Wartung geplant. Nächste: " in maintenance
    assert "22:00" in maintenance
    assert "Alle Server" in maintenance
    assert '<span class="hw-count">0<span class="visually-hidden">' in page


def test_no_next_maintenance_is_said_too(client: TestClient) -> None:
    box = _widget(_as(client, "admin").get("/").text, "wartung")
    assert "Heute ist keine Wartung geplant. In den nächsten 90 Tagen ist auch keine" in box


# --- Fehlerfall und Zeitlimit -------------------------------------------------------------------


def test_alert_failure_shows_the_last_state_with_its_time(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill(world)
    monkeypatch.setattr(home_widgets, "ALERT_TTL", 0.0)
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: _alerts(world))
    with make_client(world.settings) as client:
        assert "2 offene Alarme" in _widget(_as(client, "anna").get("/").text, "alarme")

        def down(self: AlertmanagerClient) -> list[Alert]:
            raise BundleError("Alertmanager antwortet mit HTTP 503")

        monkeypatch.setattr(AlertmanagerClient, "alerts", down)
        box = _widget(client.get("/").text, "alarme")
    assert re.search(
        r"Alertmanager antwortet mit HTTP 503\. Gezeigt wird der Stand von \d\d:\d\d Uhr\.", box
    )
    assert "2 offene Alarme" in box
    assert "ServerNichtDa" in box
    assert re.search(r"Stand \d\d:\d\d Uhr$", box)


def test_alert_failure_without_a_state_is_not_an_empty_list(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zeitlimit: Der Baustein fragt mit 2 Sekunden; ein Fehler nennt nur den Typ."""
    asked: list[float] = []

    def slow(request: object, timeout: float) -> object:
        asked.append(timeout)
        raise TimeoutError("geheime Rohmeldung der Gegenstelle")

    monkeypatch.setattr(AlertmanagerClient, "alerts", REAL_ALERTS)
    monkeypatch.setattr(alertmanager, "open_without_redirect", slow)
    with make_client(world.settings) as client:
        page = _as(client, "anna").get("/")
        assert page.status_code == 200
        box = _widget(page.text, "alarme")
        again = client.get("/").text
    assert asked == [ALERT_TIMEOUT] == [2.0]  # der zweite Aufruf nimmt den gemerkten Fehlversuch
    assert "Die Alarme lassen sich gerade nicht lesen:" in box
    assert "Alertmanager nicht erreichbar (TimeoutError)" in box
    assert "geheime Rohmeldung" not in page.text + again
    assert "Keine offenen Alarme" not in box
    assert "offene Alarme" not in box
    # Die anderen Bausteine stehen trotzdem da.
    assert _shown(page.text) == KEYS


def test_a_failing_widget_does_not_break_the_page(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    def broken(self: TaskRepository, user_id: int) -> list:
        raise RuntimeError("geheime Rohmeldung")

    monkeypatch.setattr(TaskRepository, "for_assignee", broken)
    page = _as(client, "anna").get("/")
    assert page.status_code == 200
    assert _shown(page.text) == KEYS
    box = _widget(page.text, "aufgaben")
    assert "Dieser Baustein lässt sich gerade nicht laden (RuntimeError)." in box
    assert "geheime Rohmeldung" not in page.text
    assert "Nichts fällig" not in box
    assert "Baustein aufgaben scheitert (RuntimeError)" in caplog.text
    assert 'class="tile"' in page.text


def test_alert_board_caches_and_never_queues_behind_a_slow_read() -> None:
    now = [100.0]
    calls: list[int] = []
    result: list = [[_alert("A", "srv-app-01", 1, "Betrieb")]]

    def fetch() -> list[Alert]:
        calls.append(1)
        if isinstance(result[0], Exception):
            raise result[0]
        return result[0]

    board = AlertBoard(fetch, ttl=60.0, clock=lambda: now[0])
    first = board.state()
    assert [a.name for a in first.alerts] == ["A"]
    assert first.error == ""
    assert first.read_at
    now[0] += 59
    assert board.state() is first
    assert len(calls) == 1
    # Nach der Frist ein Fehlversuch: der Stand bleibt, die Uhrzeit auch, der Fehler steht dabei.
    now[0] += 2
    result[0] = BundleError("Alertmanager antwortet mit HTTP 503")
    failed = board.state()
    assert failed.alerts == first.alerts
    assert failed.read_at == first.read_at
    assert failed.error == "Alertmanager antwortet mit HTTP 503"
    # Auch der Fehlversuch wird gemerkt: nicht jeder Aufruf wartet auf das Zeitlimit.
    now[0] += 30
    assert board.state() is failed
    assert len(calls) == 2
    # Liest gerade ein anderer Thread, bekommt ein Aufruf sofort den bisherigen Stand.
    now[0] += 60
    entered, release = threading.Event(), threading.Event()

    def hanging() -> list[Alert]:
        entered.set()
        assert release.wait(10)
        return []

    slow = AlertBoard(hanging, ttl=60.0, clock=lambda: now[0])
    slow._state = failed  # ein Stand ist schon da, seine Frist ist um
    worker = threading.Thread(target=slow.state)
    worker.start()
    try:
        assert entered.wait(10)
        assert slow.state() is failed
    finally:
        release.set()
        worker.join(10)
    assert slow.state().alerts == ()


# --- Ordnen, Breite, Zeitraum, Entfernen, Hinzufügen --------------------------------------------


def test_move_up_and_down(client: TestClient) -> None:
    _as(client, "admin")
    assert _post(client, "runter", widget="aufgaben") == "home_saved#baustein-aufgaben"
    assert _listed(client) == ["ablauf", "aufgaben", "alarme", "wartung"]
    assert _shown(client.get("/").text) == ["ablauf", "aufgaben", "alarme", "wartung"]
    assert _post(client, "hoch", widget="wartung") == "home_saved#baustein-wartung"
    assert _post(client, "hoch", widget="wartung") == "home_saved#baustein-wartung"
    assert _listed(client) == ["ablauf", "wartung", "aufgaben", "alarme"]
    # Am Rand bleibt die Reihenfolge; der Knopf ist dort gesperrt.
    assert _post(client, "hoch", widget="ablauf") == "home_saved#baustein-ablauf"
    assert _listed(client) == ["ablauf", "wartung", "aufgaben", "alarme"]
    page = client.get("/account").text
    row = page.split('<li id="baustein-ablauf">')[1].split("</li>")[0]
    assert re.search(r'<button type="submit" class="button" disabled><span[^>]*>↑ </span>Hoch', row)
    assert 'Hoch<span class="visually-hidden">: „Läuft bald ab“ nach oben</span>' in row
    assert (
        "Die Bausteine deiner Startseite sind gespeichert."
        in client.get("/account?msg=home_saved").text
    )


def test_remove_add_and_reset(client: TestClient) -> None:
    _as(client, "admin")
    assert 'action="/account/startseite/vorgabe"' not in client.get("/account").text
    for key in KEYS:
        assert _post(client, "entfernen", widget=key) == "home_removed#bausteine"
    assert _listed(client) == []
    page = client.get("/").text
    assert _shown(page) == []
    assert "Du hast alle Bausteine entfernt." in page
    account = client.get("/account").text
    assert "Auf deiner Startseite steht gerade kein Baustein." in account
    assert [k for k in KEYS if f'<option value="{k}">' in account] == KEYS
    # Hinzugefügt wird ans Ende.
    assert _post(client, "hinzufuegen", widget="wartung") == "home_saved#baustein-wartung"
    assert _post(client, "hinzufuegen", widget="aufgaben") == "home_saved#baustein-aufgaben"
    assert _listed(client) == ["wartung", "aufgaben"]
    assert _post(client, "vorgabe") == "home_reset#bausteine"
    assert _listed(client) == KEYS


def test_invalid_input_changes_nothing(client: TestClient, world: World) -> None:
    _as(client, "admin")
    page = client.get("/account").text
    token = csrf_from(page)

    def send(action: str, **fields: str) -> str:
        answer = client.post(
            f"/account/startseite/{action}",
            data={"csrf_token": token, **fields},
            follow_redirects=False,
        )
        return answer.headers.get("location", str(answer.status_code))

    assert send("hoch", widget="gibt-es-nicht") == "/account?msg=home_invalid#bausteine"
    assert send("optionen", widget="aufgaben", width="riesig").startswith(
        "/account?msg=home_invalid"
    )
    assert send("optionen", widget="ablauf", width="half", days="365").startswith(
        "/account?msg=home_invalid"
    )
    # Ein Baustein, der schon dasteht, lässt sich nicht hinzufügen; ein entfernter nicht schieben.
    assert send("entfernen", widget="alarme") == "/account?msg=home_removed#bausteine"
    assert send("hoch", widget="alarme") == "/account?msg=home_invalid#bausteine"
    assert send("sonstwas", widget="aufgaben") == "404"
    assert _listed(client) == ["aufgaben", "ablauf", "wartung"]
    with world.database.connect() as conn:
        rows = conn.execute("SELECT widget, width, days, hidden FROM user_home_widgets").fetchall()
    assert sorted(tuple(r) for r in rows) == [
        ("ablauf", WIDTH_HALF, DEFAULT_DAYS, 0),
        ("alarme", WIDTH_HALF, DEFAULT_DAYS, 1),
        ("aufgaben", WIDTH_HALF, DEFAULT_DAYS, 0),
        ("wartung", WIDTH_HALF, DEFAULT_DAYS, 0),
    ]


def test_csrf_and_login_are_required(client: TestClient, world: World) -> None:
    anonymous = client.post(
        "/account/startseite/entfernen", data={"widget": "aufgaben"}, follow_redirects=False
    )
    assert anonymous.status_code == 303
    assert "/login" in anonymous.headers["location"]
    _as(client, "admin")
    for token in ("", "falsch"):
        answer = client.post(
            "/account/startseite/entfernen",
            data={"csrf_token": token, "widget": "aufgaben"},
            follow_redirects=False,
        )
        assert answer.status_code == 403
    with world.database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_home_widgets").fetchone()[0] == 0


def test_a_viewer_orders_his_own_start_page(client: TestClient) -> None:
    """Wie Design und Standardseite: auch mit der Rolle „Nur-Lesen“."""
    assert own_account_post("/account/startseite/hoch")
    assert not own_account_post("/account/startseite/")
    _as(client, "tina")
    assert _post(client, "optionen", widget="aufgaben", width="full") == (
        "home_saved#baustein-aufgaben"
    )
    assert "hw-full" in client.get("/").text


def test_each_user_has_his_own_layout(client: TestClient) -> None:
    _as(client, "admin")
    _post(client, "entfernen", widget="aufgaben")
    assert _shown(_as(client, "anna").get("/").text) == KEYS


def test_the_tab_keeps_the_start_page_fields(client: TestClient) -> None:
    page = _as(client, "admin").get("/account").text
    assert '<a id="tab-start" href="#start">Startseite</a>' in page
    panel = page.split('id="start" data-tab-panel')[1].split("data-tab-panel")[0]
    assert 'action="/account/start-page"' in panel
    assert 'name="start_app"' in panel
    assert '<section class="card" id="bausteine">' in panel
    assert panel.index("<h2>Standardseite</h2>") < panel.index("<h2>Bausteine der Startseite</h2>")
    design = page.split('id="darstellung" data-tab-panel')[1].split("data-tab-panel")[0]
    assert "startseite" not in design


def test_no_inline_script_or_style(client: TestClient, world: World) -> None:
    _fill(world)
    _as(client, "anna")
    for path in ("/", "/account"):
        page = client.get(path).text
        assert " style=" not in page
        assert "<style" not in page
        assert " onclick=" not in page
        assert not re.search(r"<script(?![^>]* src=)", page)


# --- Speicher -----------------------------------------------------------------------------------


def test_store_keeps_unknown_rows_and_offers_new_widgets(world: World) -> None:
    database = world.database
    user = world.ids["anna"]
    old = HomeLayoutStore(database, ["aufgaben", "ablauf"])
    assert not old.customized(user)
    old.move(user, "ablauf", ALL, up=True)
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO user_home_widgets (user_id, widget, position, updated_at)"
            " VALUES (?, 'kuenftig', 9, ?)",
            (user, STAMP),
        )
    # Ein Programm mit einem Baustein mehr: Er steht ausgeblendet am Ende, also zur Wahl.
    new = HomeLayoutStore(database, ["aufgaben", "ablauf", "wartung"])
    assert new.customized(user)
    assert [(p.key, p.hidden) for p in new.placements(user)] == [
        ("ablauf", False),
        ("aufgaben", False),
        ("wartung", True),
    ]
    new.add(user, "wartung", ALL)
    with pytest.raises(UnknownWidgetError):
        new.add(user, "kuenftig", ALL | {"kuenftig"})
    with pytest.raises(UnknownWidgetError):
        new.remove(user, "wartung", frozenset({"aufgaben"}))
    with pytest.raises(ValueError, match="unbekannte"):
        new.set_options(user, "aufgaben", ALL, width="breit", days=None)
    new.set_options(user, "ablauf", ALL, width=WIDTH_FULL, days=30)
    assert [(p.key, p.width, p.days) for p in new.placements(user)] == [
        ("ablauf", WIDTH_FULL, 30),
        ("aufgaben", WIDTH_HALF, DEFAULT_DAYS),
        ("wartung", WIDTH_HALF, DEFAULT_DAYS),
    ]
    with database.connect() as conn:
        kept = conn.execute(
            "SELECT COUNT(*) FROM user_home_widgets WHERE widget = 'kuenftig'"
        ).fetchone()[0]
    assert kept == 1


def test_moving_skips_widgets_the_user_cannot_see(world: World) -> None:
    store = HomeLayoutStore(world.database, KEYS)
    user = world.ids["anna"]
    visible = frozenset({"aufgaben", "wartung"})
    assert store.move(user, "wartung", visible, up=True)
    assert [p.key for p in store.placements(user)] == ["wartung", "ablauf", "alarme", "aufgaben"]
    assert not store.move(user, "wartung", visible, up=True)


def test_deleting_a_user_removes_his_layout(world: World) -> None:
    store = HomeLayoutStore(world.database, KEYS)
    store.remove(world.ids["tina"], "aufgaben", ALL)
    store.remove(world.ids["anna"], "aufgaben", ALL)
    Repository(world.database).delete_user("tina")
    with world.database.connect() as conn:
        owners = {r[0] for r in conn.execute("SELECT DISTINCT user_id FROM user_home_widgets")}
    assert owners == {world.ids["anna"]}


# --- Migration ----------------------------------------------------------------------------------


def test_migration_132_adds_the_table_and_keeps_users(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    repository = Repository(database)
    repository.create_user("anna", OTHER, ROLE_USER, apps=["tasks"])
    repository.create_user("ben", OTHER, ROLE_VIEWER, apps=["tasks", "systems"])
    repository.set_start_page("anna", "/tasks/")
    with closing(sqlite3.connect(path)) as conn, conn:
        # Zurück auf den Stand vor 132. Die Migrationen davor ändern diese Tabelle nicht.
        conn.execute("DROP TABLE user_home_widgets")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 131")
        before = conn.execute("SELECT id, username, role, start_page FROM users").fetchall()
        roles = conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0]
    assert len(before) == 2

    Database(path).migrate()

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 132
        assert conn.execute("SELECT id, username, role, start_page FROM users").fetchall() == before
        assert conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0] == roles == 3
        assert conn.execute("SELECT COUNT(*) FROM user_home_widgets").fetchone()[0] == 0
        columns = [row[1] for row in conn.execute("PRAGMA table_info(user_home_widgets)")]
    assert columns == ["user_id", "widget", "position", "width", "days", "hidden", "updated_at"]
    # Ohne Zeile gilt die Vorgabe; die erste Änderung schreibt alle Bausteine fest.
    store = HomeLayoutStore(Database(path), KEYS)
    assert [p.key for p in store.placements(1)] == KEYS
    store.remove(1, "alarme", ALL)
    with pytest.raises(sqlite3.IntegrityError), Database(path).transaction() as conn:
        conn.execute("UPDATE user_home_widgets SET days = 5 WHERE user_id = 1")

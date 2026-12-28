"""Seit 3.51.0: automatischer Start eines Dienstes, je Dienst und Server einstellbar.

Vorgabe ist „keiner“. Mit einer Einstellung startet das Portal einen Dienst, der bei einer
Abfrage steht, bis zu dreimal mit Wartezeit dazwischen, mit dem Konto der Inventarisierung.
Deshalb gibt es das nur an Windows-Servern, die das Portal selbst abfragt. Solange Versuche
offen sind, meldet die Prüfung „Dienst steht“ den Dienst nicht: Der Alarm kommt erst, wenn die
Versuche nichts gebracht haben.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems.autostart import AUDIT_ACTION, AutoStarter
from infraportal.systems.checks import Findings
from infraportal.systems.config import InventorySettings
from infraportal.systems.models import INVENTORY_AUTO, INVENTORY_EXTERN
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login
from .conftest import AUTH, OTHER, READ_TOKEN, REPORT, TOKEN, report
from .test_pruefungen import service

FQDN = "web01.firma.example"
INVENTORY_USER = "FIRMA\\svc-inventar"
INVENTORY_SECRET = "geheim-im-test-7713"
FORM = "/systems/systems/1/services/autostart"


@dataclass
class FakeServer:
    """Antwortet je Aufruf mit der nächsten Ausgabe; die letzte gilt für alle weiteren."""

    outputs: list[str] = field(default_factory=lambda: ["STATE Running"])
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
        return self.outputs[min(len(self.calls), len(self.outputs)) - 1]


def env(tmp_path: Path, **more: str) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "API_TOKEN": TOKEN,
        "API_READ_TOKEN": READ_TOKEN,
        "INVENTORY_ENABLED": "true",
        "INVENTORY_USER": INVENTORY_USER,
        "INVENTORY_PASSWORD": INVENTORY_SECRET,
        **more,
    }


@dataclass
class World:
    client: TestClient
    settings: Settings
    server: FakeServer
    starter: AutoStarter
    waits: list[float]

    def run(self) -> None:
        """Wie nach einer gespeicherten Abfrage; wartet, bis alle Folgen durch sind."""
        self.starter.after_store(1, FQDN)
        for thread in self.starter.threads:
            thread.join(timeout=10)
            assert not thread.is_alive()

    def findings(self) -> Findings:
        systems = self.client.app.state.systems.state  # type: ignore[attr-defined]
        system = systems.repository.get_system(1)
        return systems.checks.assess_one(system, utc_now())

    def rows(self) -> dict[str, tuple[int, int, int, str]]:
        with closing(sqlite3.connect(self.settings.database_path)) as conn:
            return {
                row[0]: row[1:]
                for row in conn.execute(
                    "SELECT name, attempts, wait_minutes, tries, last_result FROM service_autostart"
                )
            }

    def statuses(self) -> dict[str, str]:
        with closing(sqlite3.connect(self.settings.database_path)) as conn:
            return dict(conn.execute("SELECT name, status FROM system_services").fetchall())

    def audit(self) -> list[tuple[str, str, str]]:
        with closing(sqlite3.connect(self.settings.database_path)) as conn:
            return conn.execute(
                "SELECT actor, target, outcome FROM audit_log WHERE action = ? ORDER BY id",
                (AUDIT_ACTION,),
            ).fetchall()

    def set_status(self, name: str, status: str) -> None:
        with closing(sqlite3.connect(self.settings.database_path)) as conn, conn:
            conn.execute("UPDATE system_services SET status = ? WHERE name = ?", (status, name))

    def configure(self, name: str = "appdienst", attempts: str = "3", wait: str = "5"):
        token = csrf_from(self.client.get("/account").text)
        data = {"csrf_token": token, "name": name, "attempts": attempts, "wait": wait}
        return self.client.post(FORM, data=data, follow_redirects=False)


def build(settings: Settings, inventory: str = INVENTORY_AUTO) -> Iterator[World]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        services = [
            service("appdienst"),
            service("laeuft", status="Running"),
            service("aus", start_type="Disabled"),
        ]
        assert client.post(REPORT, json=report(services=services), headers=AUTH).status_code == 200
        SystemRepository(Database(settings.database_path)).set_inventory(1, inventory)
        starter: AutoStarter = client.app.state.systems.state.autostart  # type: ignore[attr-defined]
        server = FakeServer()
        starter.control.runner = server
        starter.control.resolve = lambda host, port: ["192.0.2.10"]
        waits: list[float] = []
        starter.wait = waits.append
        login(client)
        yield World(client, settings, server, starter, waits)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    yield from build(load_settings_api(env(tmp_path)))


def test_without_a_setting_nothing_is_started_and_the_check_reports(world: World) -> None:
    world.run()
    assert world.server.calls == []
    assert [s.name for s in world.findings().stopped_services] == ["appdienst"]
    page = world.client.get("/systems/systems/1").text
    assert "<th>Automatischer Start</th>" in page
    assert '<span class="muted">keiner</span>' in page


def test_the_alarm_waits_while_attempts_are_open_and_the_third_one_helps(world: World) -> None:
    assert (
        world.configure().headers["location"] == "/systems/systems/1?msg=autostart_saved#services"
    )
    assert world.rows() == {"appdienst": (3, 5, 0, "")}
    # Versuche offen: Die Prüfung meldet den Dienst nicht, die Seite nennt ihn getrennt.
    found = world.findings()
    assert found.stopped_services == ()
    assert [s.name for s in found.starting_services] == ["appdienst"]
    assert "Dienst steht (1)" not in world.client.get("/systems/").text
    page = world.client.get("/systems/systems/1").text
    assert "Automatischer Start läuft noch, deshalb nicht gemeldet: Appdienst" in page
    assert "bis zu 3 Versuche, Abstand 5 Min." in page

    world.server.outputs = ["TIMEOUT", "ERROR Abhängigkeit fehlt", "STATE Running"]
    world.run()
    # Mit dem Konto der Inventarisierung, dreimal, dazwischen je fünf Minuten.
    assert [call[:3] for call in world.server.calls] == [
        (FQDN, INVENTORY_USER, INVENTORY_SECRET)
    ] * 3
    assert world.waits == [300, 300]
    assert world.statuses()["appdienst"] == "Running"
    assert world.rows() == {"appdienst": (3, 5, 0, "gestartet")}
    assert world.findings().stopped_services == ()
    assert world.findings().starting_services == ()
    assert world.audit() == [
        (
            "Automatischer Start",
            f"{FQDN}: appdienst, Versuch 1 von 3: fehlgeschlagen"
            " (Der Dienst läuft nach 60 Sekunden noch nicht.)",
            "fehlgeschlagen",
        ),
        (
            "Automatischer Start",
            f"{FQDN}: appdienst, Versuch 2 von 3: fehlgeschlagen"
            " (Der Server meldet: Abhängigkeit fehlt)",
            "fehlgeschlagen",
        ),
        ("Automatischer Start", f"{FQDN}: appdienst, Versuch 3 von 3", "ok"),
    ]
    # Das Passwort der Inventarisierung steht in keinem Eintrag.
    assert all(INVENTORY_SECRET not in target for _actor, target, _outcome in world.audit())


def test_when_no_attempt_helps_the_check_reports_and_nothing_more_is_tried(world: World) -> None:
    world.configure(attempts="2", wait="10")
    world.server.outputs = ["TIMEOUT"]
    world.run()
    assert len(world.server.calls) == 2
    assert world.waits == [600]
    assert world.rows()["appdienst"][2] == 2
    # Jetzt kommt der Alarm.
    found = world.findings()
    assert [s.name for s in found.stopped_services] == ["appdienst"]
    assert found.starting_services == ()
    assert "Dienst steht (1)" in world.client.get("/systems/").text
    assert "2 von 2 verbraucht" in world.client.get("/systems/systems/1").text

    # Weitere Abfragen stoßen nichts mehr an, solange der Dienst steht.
    world.run()
    assert len(world.server.calls) == 2

    # Läuft er wieder (von Hand gestartet), stehen beim nächsten Ausfall alle Versuche bereit.
    world.set_status("appdienst", "Running")
    world.run()
    assert world.rows()["appdienst"][2] == 0
    world.set_status("appdienst", "Stopped")
    world.server.outputs = ["STATE Running"]
    world.run()
    assert len(world.server.calls) == 3
    assert world.statuses()["appdienst"] == "Running"


def test_a_single_attempt_needs_no_wait_and_disabled_services_are_left_alone(
    world: World,
) -> None:
    world.configure(attempts="1")
    world.configure(name="aus", attempts="3")
    world.run()
    assert [call[3].count("'appdienst'") for call in world.server.calls] == [1]
    assert world.waits == []
    # Der deaktivierte Dienst hält auch keinen Alarm zurück (er löst ohnehin keinen aus).
    assert world.starter.pending() == {}


def test_choosing_none_removes_the_setting(world: World) -> None:
    world.configure()
    assert world.configure(attempts="0").status_code == 303
    assert world.rows() == {}
    world.run()
    assert world.server.calls == []


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"attempts": "4"}, 400),
        ({"attempts": "-1"}, 400),
        ({"attempts": "x"}, 400),
        ({"wait": "0"}, 400),
        ({"wait": "61"}, 400),
        ({"wait": ""}, 400),
        ({"name": "gibt-es-nicht"}, 404),
    ],
)
def test_only_up_to_three_attempts_and_a_sane_wait(
    world: World, changes: dict[str, str], status: int
) -> None:
    assert world.configure(**changes).status_code == status
    assert world.rows() == {}


def test_read_only_users_see_the_setting_but_do_not_change_it(world: World) -> None:
    world.configure()
    Repository(Database(world.settings.database_path)).create_user(
        "mit", OTHER, ROLE_VIEWER, apps=["systems"]
    )
    world.client.cookies.clear()
    login(world.client, "mit", OTHER)
    page = world.client.get("/systems/systems/1").text
    assert "bis zu 3 Versuche" in page
    assert "services/autostart" not in page
    assert world.client.get(FORM, params={"name": "appdienst"}).status_code == 403
    assert world.configure(attempts="0").status_code == 403
    assert world.rows() == {"appdienst": (3, 5, 0, "")}


def test_servers_the_portal_does_not_query_have_no_automatic_start(tmp_path: Path) -> None:
    for world in build(load_settings_api(env(tmp_path)), INVENTORY_EXTERN):
        page = world.client.get("/systems/systems/1").text
        assert "Automatischer Start" not in page
        assert world.client.get(FORM, params={"name": "appdienst"}).status_code == 404
        assert world.configure().status_code == 404
        # Eine Einstellung aus der Zeit, als der Server noch „automatisch“ war, ruht: kein
        # Versuch, und der Alarm wird nicht zurückgehalten.
        world.starter.store.save(1, "appdienst", 3, 5)
        world.run()
        assert world.server.calls == []
        assert [s.name for s in world.findings().stopped_services] == ["appdienst"]


def test_with_the_query_switched_off_nothing_holds_the_alarm_back(tmp_path: Path) -> None:
    settings = load_settings_api(env(tmp_path, INVENTORY_ENABLED="false"))
    for world in build(settings):
        assert "Automatischer Start" not in world.client.get("/systems/systems/1").text
        assert world.configure().status_code == 404
        world.starter.store.save(1, "appdienst", 3, 5)
        world.run()
        assert world.server.calls == []
        assert [s.name for s in world.findings().stopped_services] == ["appdienst"]


def test_a_running_sequence_is_not_started_twice(world: World) -> None:
    world.configure()
    again: list[int] = []

    def wait(seconds: float) -> None:
        # Mitten in der Wartezeit kommt die nächste Abfrage.
        before = len(world.starter.threads)
        world.starter.after_store(1, FQDN)
        again.append(len(world.starter.threads) - before)

    world.starter.wait = wait
    world.server.outputs = ["TIMEOUT", "STATE Running"]
    world.run()
    assert again == [0]
    assert len(world.server.calls) == 2

"""Während einer Installation sind die Alarme des Servers stumm, aber nie länger als nötig."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database, to_db_timestamp
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient, BundleError
from infraportal.software.deploy import STATE_OK, JobFields, JobStore
from infraportal.web.install_maintenance import (
    HOLD,
    MAX_LENGTH,
    NEVER_DOWN,
    RESERVE,
    SETTLE,
    InstallMaintenance,
)

from ..conftest import base_env, load_settings_api, login
from .test_patch_installation import DB, WEB, FakeClient, installer_of, servers, start
from .test_software import TOKEN

START = datetime.now(UTC).replace(microsecond=0)


class Bundle:
    """Nachgebauter Alertmanager."""

    def __init__(self) -> None:
        self.created: list[tuple[dict[str, str], float, str, str]] = []
        self.expired: list[str] = []
        self.current: list[Alert] = []
        self.gone = False
        self.down = False

    def _check(self) -> None:
        if self.down:
            raise BundleError("Alertmanager antwortet nicht")

    def create_silence(self, matchers, *, hours, created_by, comment, starts_at=None, regex=()):
        self._check()
        assert not regex
        self.created.append((matchers, hours, created_by, comment))
        return f"s{len(self.created)}"

    def expire_silence(self, key: str) -> None:
        self._check()
        self.expired.append(key)

    def silence_ended(self, key: str) -> bool:
        self._check()
        return self.gone

    def alerts(self) -> list[Alert]:
        self._check()
        return self.current


def down_alert(server: str, minutes: int) -> Alert:
    """Alarm mit Beginn so viele Minuten nach dem Start der Installation."""
    return Alert(
        fingerprint="a",
        labels={"alertname": "ServerNichtErreichbar", "server": server},
        annotations={},
        starts_at=START + timedelta(minutes=minutes),
        state="suppressed",
        silenced_by=("s1",),
        inhibited_by=(),
    )


class Scene:
    """Ein Auftrag auf db01, eine gestellte Uhr und ein Server, der antwortet oder nicht."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.bundle = Bundle()
        self.up = True
        self.now = START
        self.jobs = JobStore(database)
        fields = JobFields(None, "PuTTY", "putty.msi", "0.85", "msi", "/qn")
        ids, _ = self.jobs.enqueue_fields(fields, [(1, DB, "", None)], "admin", "adm")
        self.job = ids[0]
        self.maintenance = self.build()

    def build(self, timeout: int = 30) -> InstallMaintenance:
        return InstallMaintenance(
            self.database,
            self.bundle,  # type: ignore[arg-type]
            timeout_minutes=timeout,
            reachable=lambda server: self.up,
            now=lambda: self.now,
        )

    def begin(self) -> None:
        self.jobs.begin(self.job)
        self.maintenance.begin(self.job, DB, "PuTTY 0.85", "admin")

    def finish(self) -> None:
        self.jobs.finish(self.job, STATE_OK, "", 0, "")
        # Das Ende auf der gestellten Uhr: START entsteht beim Laden des Moduls, in einem langen
        # Testlauf läge die echte Zeit sonst weit dahinter.
        with self.database.transaction() as conn:
            conn.execute(
                "UPDATE software_jobs SET finished_at = ? WHERE id = ?",
                (to_db_timestamp(self.now), self.job),
            )

    def tick(self, minutes: float) -> int:
        self.now = START + timedelta(minutes=minutes)
        return self.maintenance.run()


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    servers(database)
    return Scene(database)


def test_only_this_server_and_with_a_fixed_end(scene: Scene) -> None:
    scene.begin()
    ((matchers, hours, actor, comment),) = scene.bundle.created
    assert matchers == {"server": DB}
    assert hours == 1.5
    assert actor == "admin"
    assert comment.startswith("Wartung: Installation von PuTTY 0.85")
    scene.build(240).begin(99, WEB, "x", "admin")
    assert scene.bundle.created[1][1] == 2.0
    assert timedelta(minutes=30) + RESERVE < MAX_LENGTH


def test_ends_with_the_job(scene: Scene) -> None:
    scene.begin()
    assert scene.tick(5) == 1
    assert scene.bundle.expired == []
    scene.finish()
    assert scene.tick(6) == 0
    assert scene.bundle.expired == ["s1"]
    assert scene.tick(7) == 0
    assert scene.bundle.expired == ["s1"]


def test_waits_for_alerts_of_the_installation_but_not_forever(scene: Scene) -> None:
    scene.begin()
    scene.finish()
    # Schon vorher offen oder von einem anderen Server: kein Grund zu warten.
    scene.bundle.current = [down_alert(DB, 2)]
    assert scene.tick(5) == 1
    assert scene.tick(20) == 1
    scene.bundle.current = [down_alert(DB, -60), down_alert(WEB, 2)]
    assert scene.tick(21) == 0

    other = Scene(scene.database)
    other.begin()
    other.finish()
    other.bundle.current = [down_alert(DB, 2)]
    assert other.tick(5) == 1
    assert other.tick(HOLD / timedelta(minutes=1) + 1) == 0
    assert other.bundle.expired == ["s1"]


def test_after_a_restart_the_server_must_be_back(scene: Scene) -> None:
    scene.begin()
    scene.maintenance.restarting(scene.job)
    scene.finish()
    assert scene.tick(1) == 1  # Die Frist bis zum Neustart läuft noch, der Server antwortet.
    scene.up = False
    assert scene.tick(3) == 1
    # Neustart des Portals: Der Stand steht in der Datenbank.
    scene.maintenance = scene.build()
    scene.up = True
    assert scene.tick(8) == 1
    assert scene.tick(9) == 1
    assert scene.bundle.expired == []
    assert scene.tick(8 + SETTLE / timedelta(minutes=1)) == 0
    assert scene.bundle.expired == ["s1"]


def test_a_restart_nobody_saw_does_not_block(scene: Scene) -> None:
    scene.begin()
    scene.maintenance.restarting(scene.job)
    scene.finish()
    minutes = NEVER_DOWN / timedelta(minutes=1)
    assert scene.tick(minutes - 1) == 1
    assert scene.tick(minutes) == 1
    assert scene.tick(minutes + 6) == 0


def test_a_server_that_stays_down_is_reported_after_the_fixed_end(scene: Scene) -> None:
    scene.begin()
    scene.maintenance.restarting(scene.job)
    scene.finish()
    scene.up = False
    assert scene.tick(60) == 1
    # Ab hier ist die Stummschaltung im Alertmanager von selbst abgelaufen.
    assert scene.tick(90) == 0
    assert scene.bundle.expired == []


def test_a_job_interrupted_by_a_portal_restart_ends_too(scene: Scene) -> None:
    scene.begin()
    scene.jobs.abandon_running()
    assert scene.tick(5) == 0
    assert scene.bundle.expired == ["s1"]


def test_an_unreachable_alertmanager_neither_stops_the_job_nor_loses_the_end(
    scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    scene.bundle.down = True
    with caplog.at_level(logging.WARNING):
        scene.begin()
    assert "Alarme nicht stummgeschaltet (BundleError)" in caplog.text
    scene.bundle.down = False
    scene.begin()
    scene.finish()
    scene.bundle.down = True
    with pytest.raises(BundleError):
        scene.tick(5)
    scene.bundle.down = False
    assert scene.tick(6) == 0
    assert scene.bundle.expired == ["s1"]


def test_a_maintenance_lifted_by_hand_is_left_alone(scene: Scene) -> None:
    scene.begin()
    scene.finish()
    scene.bundle.gone = True
    assert scene.tick(5) == 0
    assert scene.bundle.expired == []


# --- Mit der Anwendung -------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from infraportal.web import create_app

    bundle = Bundle()
    for name in ("create_silence", "expire_silence", "silence_ended", "alerts"):
        method = getattr(bundle, name)
        monkeypatch.setattr(
            AlertmanagerClient, name, lambda self, *a, _m=method, **kw: _m(*a, **kw)
        )

    def build(value: str | None):
        env = {
            **base_env(tmp_path),
            "API_READ_TOKEN": TOKEN,
            "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
            "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
            "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
            "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
        }
        if value is not None:
            env["SOFTWARE_AUTO_MAINTENANCE"] = value
        settings = load_settings_api(env)
        return TestClient(create_app(settings, start_scheduler=False)), settings, bundle

    return build


def test_switched_on_each_server_gets_its_own_maintenance(portal) -> None:
    client, settings, bundle = portal("true")
    with client:
        database = Database(settings.database_path)
        servers(database)
        login(client)
        assert (
            "Alarme des jeweiligen Servers im Monitoring stumm"
            in client.get("/software/patches/5143580/install").text
        )
        fake = FakeClient("RESULT done")
        fake.answers = {DB: "RESULT reboot"}
        installer = installer_of(client)
        installer.target_factory = fake.factory
        start(client, "1", "2", restart="1")
        installer.wait(1)
        assert [m for m, *_ in bundle.created] == [{"server": WEB}, {"server": DB}]
        with database.connect() as conn:
            rows = conn.execute(
                "SELECT server, restart_at IS NOT NULL AS restarts FROM install_maintenance"
                " ORDER BY job_id"
            ).fetchall()
            noted = conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action = 'Wartung für Installation'"
            ).fetchone()[0]
        assert [tuple(r) for r in rows] == [(WEB, 0), (DB, 1)]
        assert noted == 2


def test_off_by_default(portal) -> None:
    client, settings, bundle = portal(None)
    with client:
        servers(Database(settings.database_path))
        login(client)
        assert "Monitoring stumm" not in client.get("/software/patches/5143580/install").text
        installer = installer_of(client)
        installer.target_factory = FakeClient().factory
        start(client, "1")
        installer.wait(1)
        assert installer.jobs.get(1).state == STATE_OK
        assert bundle.created == []

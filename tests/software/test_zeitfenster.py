"""Software: Installationsfenster je Umgebung und Zeitpunkt des Starts (seit 3.45.0).

Die Fenster werden relativ zur aktuellen Uhrzeit gebaut, damit die Tests zu jeder Tageszeit
dasselbe prüfen: ein Fenster, das in drei Stunden öffnet, und eines, das in fünf Tagen öffnet.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.repository import ROLE_USER, Repository
from infraportal.software.deploy import STATE_OK, STATE_QUEUED, STATE_SKIPPED
from infraportal.software.windows import DAYS
from infraportal.web.app import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login
from .test_installation import SECRET, FakeTarget, add_product, installer_of
from .test_software import (  # noqa: F401 - Fixtures
    TOKEN,
    fake_installers,
    inventory,
    share,
)

BERLIN = ZoneInfo("Europe/Berlin")
OTHER = "Ein-anderes-Passwort-2026!"


def rule(hours_from_now: float, length_hours: float = 1) -> str:
    """Regel, die in ``hours_from_now`` Stunden öffnet, z. B. „Mi 14:05-15:05“."""
    begin = (datetime.now(BERLIN) + timedelta(hours=hours_from_now)).replace(
        second=0, microsecond=0
    )
    end = begin + timedelta(hours=length_hours)
    return f"{DAYS[begin.weekday()]} {begin:%H:%M}-{end:%H:%M}"


def windows() -> str:
    """Erst beim Anlegen der Einstellungen gerechnet: Beim Import gerechnet lag das Fenster
    im vollen Testlauf schon Minuten zurück, wenn der Test lief."""
    return f"Produktion: {rule(3)}\nTest: jederzeit\nArchiv: {rule(5 * 24)}"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "SOFTWARE_INSTALL_WINDOWS": windows()}
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


SERVERS = {
    "app01.firma.example": "Produktion",
    "app02.firma.example": "Test",
    "app03.firma.example": "Archiv",
}


def servers(db: Database) -> None:
    """Drei Server mit Meldung und Umgebung (Nummern 1, 2, 3 in dieser Reihenfolge)."""
    now = to_db_timestamp(utc_now())
    for name in SERVERS:
        inventory(db, name)
    with closing(sqlite3.connect(db.path)) as conn, conn:
        for system_id, (name, environment) in enumerate(SERVERS.items(), start=1):
            conn.execute(
                "INSERT INTO servers (name, created_at, updated_at, system_id, environment)"
                " VALUES (?, ?, ?, ?, ?)",
                (name, now, now, system_id, environment),
            )


def post(client: TestClient, product_id: int, systems: list[str], **fields: str):
    form = client.get(f"/software/products/{product_id}/install")
    return client.post(
        f"/software/products/{product_id}/install",
        data={
            "system": systems,
            "account": "FIRMA\\adm-test",
            "password": SECRET,
            "csrf_token": csrf_from(form.text),
            **fields,
        },
        follow_redirects=False,
    )


def prepared(client: TestClient, settings: Settings, share: Path):  # noqa: F811
    db = Database(settings.database_path)
    servers(db)
    product_id = add_product(db, settings, "PuTTY", share / "putty")
    login(client)
    target = FakeTarget()
    installer = installer_of(client)
    installer.target_factory = target.factory
    installer.wait_step = 0.05
    return db, product_id, target, installer


def audit(settings: Settings, action: str) -> list[str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT target FROM audit_log WHERE action = ? ORDER BY id", (action,)
        ).fetchall()
    return [row[0] for row in rows]


def settle(installer, job_id: int, state: str) -> None:
    for _ in range(100):
        job = installer.jobs.get(job_id)
        if job is not None and job.state == state:
            return
        time.sleep(0.02)
    raise AssertionError(f"Auftrag {job_id} nicht {state}")


def test_next_window_runs_open_servers_now_and_waits_for_the_others(
    client: TestClient,
    settings: Settings,
    share: Path,  # noqa: F811
) -> None:
    _, product_id, target, installer = prepared(client, settings, share)
    page = client.get(f"/software/products/{product_id}/install").text
    assert "Produktion: Fenster ab" in page
    assert "Test: jederzeit" in page
    assert 'value="now"' in page  # Admin

    done = post(client, product_id, ["1", "2"])
    assert done.status_code == 303
    # Der offene Server kommt zuerst dran, auch wenn er als zweiter gewählt wurde.
    jobs = installer.jobs.batch(1)
    assert [job.system for job in jobs] == ["app02.firma.example", "app01.firma.example"]
    settle(installer, jobs[0].id, STATE_OK)
    waiting = installer.jobs.get(jobs[1].id)
    assert waiting.state == STATE_QUEUED
    assert waiting.planned is not None
    assert timedelta(hours=2, minutes=58) < waiting.planned - utc_now() <= timedelta(hours=3)
    assert target.hosts == ["app02.firma.example"]

    detail = client.get(f"/software/jobs/{jobs[1].id}").text
    assert "Start frühestens" in detail
    assert '<meta http-equiv="refresh" content="60">' in detail
    assert "Alle wartenden dieses Starts abbrechen" in detail
    assert (
        "(Konto FIRMA\\adm-test, im nächsten Fenster, 1 sofort, übrige ab "
        in (audit(settings, "Software-Installation starten")[0])
    )

    # Abbrechen: Der Lauf endet, das Passwort ist damit aus dem Speicher.
    token = csrf_from(detail)
    cancelled = client.post(
        f"/software/jobs/{jobs[1].id}/cancel",
        data={"csrf_token": token, "scope": "batch"},
        follow_redirects=False,
    )
    assert cancelled.status_code == 303
    installer.wait(jobs[1].id, 2)
    job = installer.jobs.get(jobs[1].id)
    assert (job.state, job.message) == (STATE_SKIPPED, "Abgebrochen von admin.")
    assert target.hosts == ["app02.firma.example"]
    assert audit(settings, "Software-Installation abbrechen") == [
        "PuTTY 0.85: 1 wartende (app01.firma.example)"
    ]


def test_fixed_time_must_lie_in_every_window(
    client: TestClient,
    settings: Settings,
    share: Path,  # noqa: F811
) -> None:
    _, product_id, target, installer = prepared(client, settings, share)
    inside = (datetime.now(BERLIN) + timedelta(hours=3, minutes=30)).strftime("%Y-%m-%dT%H:%M")
    outside = (datetime.now(BERLIN) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")

    refused = post(client, product_id, ["1"], when="at", at=outside)
    assert refused.status_code == 400
    assert "außerhalb des Fensters von app01.firma.example" in refused.text
    assert post(client, product_id, ["1"], when="at", at="").status_code == 400
    too_late = (datetime.now(BERLIN) + timedelta(hours=80)).strftime("%Y-%m-%dT%H:%M")
    assert "72 Stunden" in post(client, product_id, ["2"], when="at", at=too_late).text

    accepted = post(client, product_id, ["1", "2"], when="at", at=inside)
    assert accepted.status_code == 303
    jobs = installer.jobs.batch(1)
    assert {job.schedule for job in jobs} == {"at"}
    assert all(job.planned is not None for job in jobs)
    assert target.hosts == []
    installer.cancel([job.id for job in jobs], "admin")
    installer.wait(jobs[0].id, 2)


def test_window_beyond_72_hours_is_refused(
    client: TestClient,
    settings: Settings,
    share: Path,  # noqa: F811
) -> None:
    _, product_id, _, installer = prepared(client, settings, share)
    refused = post(client, product_id, ["3"])
    assert refused.status_code == 400
    assert "Das Fenster öffnet nicht innerhalb von 72 Stunden: app03.firma.example." in (
        refused.text
    )
    assert installer.jobs.recent() == []


def test_now_is_for_admins_and_logged_outside_the_window(
    client: TestClient,
    settings: Settings,
    share: Path,  # noqa: F811
) -> None:
    db, product_id, target, installer = prepared(client, settings, share)
    done = post(client, product_id, ["1"], when="now")
    assert done.status_code == 303
    installer.wait(1, 2)
    assert target.hosts == ["app01.firma.example"]
    assert installer.jobs.get(1).state == STATE_OK
    assert audit(settings, "Software-Installation starten") == [
        "PuTTY 0.85 auf app01.firma.example (Konto FIRMA\\adm-test, sofort, außerhalb des"
        " Fensters: app01.firma.example)"
    ]

    Repository(db).create_user("mit", OTHER, ROLE_USER, apps=["software"])
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/account").text)})
    login(client, "mit", OTHER)
    page = client.get(f"/software/products/{product_id}/install").text
    assert 'value="now"' not in page
    refused = post(client, product_id, ["2"], when="now")
    assert refused.status_code == 400
    assert "„Sofort“ dürfen nur Admins wählen." in refused.text


def test_window_closed_at_start_time_waits_and_gives_up_after_72_hours(
    client: TestClient,
    settings: Settings,
    share: Path,  # noqa: F811
) -> None:
    _, product_id, target, installer = prepared(client, settings, share)
    product = installer._repository.get_product(product_id)
    job_ids, busy = installer.start(
        product,
        product.latest,
        "/qn /norestart",
        [(2, "app02.firma.example")],
        actor="admin",
        ip="",
        account="FIRMA\\adm-test",
        password=SECRET,
        schedule="window",
        not_before=[None],
        # Beim Start ist das Fenster zu und öffnet erst nach der Frist.
        recheck=lambda system_id, now: now + timedelta(hours=100),
    )
    assert busy == []
    installer.wait(job_ids[0], 2)
    job = installer.jobs.get(job_ids[0])
    assert job.state == STATE_SKIPPED
    assert "nicht innerhalb von 72 Stunden" in job.message
    assert target.hosts == []

"""Seit 3.63.0: Änderungen an einer AD-Gruppe als geklärt markieren.

Geklärt gilt bis zur jüngsten Änderung im Fenster der Warnung. Die Warnung endet, die nächste
Änderung meldet sich wieder; die Listen der Anwendung zeigen weiter alles.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import timedelta

from fastapi.testclient import TestClient

from infraportal.adwatch.repository import WatchRepository
from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.integrations.ldap.directory import AdUser
from infraportal.monitoring.metrics import AdGroupWatch, ad_group_families
from infraportal.repository import ROLE_VIEWER, Repository

from ..conftest import background_done, csrf_from, login, name_person
from .test_ad_waechter import (  # noqa: F401 - client, fake und settings sind Fixtures
    ANNA,
    CARL,
    OTHER,
    FakeDirectory,
    change_once,
    client,
    fake,
    settings,
)

CLEAR = "/adwatch/geklaert"
GROUP = {"domain": "firma.test", "group": "GRUPPE-ADMINS"}


def repository_of(config: Settings) -> WatchRepository:
    return WatchRepository(Database(config.database_path))


def open_now(config: Settings) -> dict[int, tuple[int, object]]:
    return repository_of(config).open_changes(utc_now() - timedelta(hours=24))


def audit(config: Settings) -> list[str]:
    with closing(sqlite3.connect(config.database_path)) as conn:
        rows = conn.execute(
            "SELECT action FROM audit_log WHERE action LIKE 'AD-Gruppe: Änderungen%' ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def backdate_changes(config: Settings, seconds: int) -> None:
    """Bisherige Änderungen um ``seconds`` zurückdatieren.

    Zeitstempel sind sekundengenau, und „geklärt“ gilt bis einschließlich der jüngsten Änderung.
    Ohne Abstand fiel die spätere Änderung im Test gelegentlich in dieselbe Sekunde und galt als
    schon geklärt (sonst gelegentlich rot). Im Betrieb liegt zwischen zwei
    Prüfläufen immer Zeit.
    """
    with closing(sqlite3.connect(config.database_path)) as conn, conn:
        conn.execute(
            "UPDATE adwatch_changes SET at = strftime('%Y-%m-%dT%H:%M:%SZ', at, ?)",
            (f"-{seconds} seconds",),
        )


def test_changes_are_cleared_and_the_next_change_counts_again(
    client: TestClient,  # noqa: F811
    fake: FakeDirectory,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    token = change_once(client, fake)
    backdate_changes(settings, 60)
    (group_id,) = open_now(settings)
    assert open_now(settings)[group_id][0] == 2
    page = client.get("/adwatch/").text
    assert "2 offen" in page
    assert 'action="/adwatch/geklaert"' in page
    answer = client.post(
        CLEAR,
        data={"csrf_token": token, **GROUP, "reason": "Auftrag  4711"},
        follow_redirects=False,
    )
    assert "msg=cleared" in answer.headers["location"]
    assert open_now(settings) == {}
    page = client.get("/adwatch/").text
    assert "geklärt von admin" in page
    shown = name_person(settings.database_path, "admin", "Muster, Kim")
    assert f"geklärt von {shown}" in client.get("/adwatch/").text
    assert "Auftrag 4711" in page
    assert "Wieder öffnen" in page
    # Die Liste der Änderungen zeigt weiter alles.
    assert repository_of(settings).change_counts(utc_now() - timedelta(days=1))[group_id] == (1, 1)
    # Eine spätere Änderung meldet sich wieder.
    fake.members_of[("firma.test", "gruppe-admins")].append(AdUser("emil", "Ernst, Emil"))
    client.post("/adwatch/pruefen", data={"csrf_token": token})
    background_done(client, "adwatch")
    assert open_now(settings)[group_id][0] == 1
    assert audit(settings) == ["AD-Gruppe: Änderungen als geklärt markieren"]


def test_reopen_and_nothing_to_clear(
    client: TestClient,  # noqa: F811
    fake: FakeDirectory,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    token = change_once(client, fake)
    backup = {"csrf_token": token, "domain": "firma.test", "group": "gruppe-backup"}
    answer = client.post(CLEAR, data=backup, follow_redirects=False)
    assert "msg=nothing" in answer.headers["location"]
    unknown = {"csrf_token": token, "domain": "firma.test", "group": "Gruppe-Fremd"}
    assert client.post(CLEAR, data=unknown).status_code == 404
    client.post(CLEAR, data={"csrf_token": token, **GROUP})
    assert open_now(settings) == {}
    answer = client.post(
        CLEAR, data={"csrf_token": token, **GROUP, "reopen": "1"}, follow_redirects=False
    )
    assert "msg=reopened" in answer.headers["location"]
    assert len(open_now(settings)) == 1
    assert audit(settings) == [
        "AD-Gruppe: Änderungen als geklärt markieren",
        "AD-Gruppe: Änderungen wieder öffnen",
    ]


def test_read_only_may_not_clear(
    client: TestClient,  # noqa: F811
    fake: FakeDirectory,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    token = change_once(client, fake)
    client.post("/logout", data={"csrf_token": token})
    Repository(Database(settings.database_path)).create_user(
        "liest", OTHER, ROLE_VIEWER, apps=["adwatch"]
    )
    assert login(client, "liest", OTHER).status_code == 303
    page = client.get("/adwatch/").text
    assert "2 offen" in page
    assert 'action="/adwatch/geklaert"' not in page
    token = csrf_from(client.get("/account").text)
    assert client.post(CLEAR, data={"csrf_token": token, **GROUP}).status_code == 403


def test_the_metric_carries_the_latest_change_only_while_it_counts() -> None:
    moment = utc_now().replace(microsecond=0)
    families = {
        f.name: f
        for f in ad_group_families(
            [
                AdGroupWatch("firma.test", "Gruppe-Admins", 2, False, last_change=moment),
                AdGroupWatch("firma.test", "Gruppe-Backup", 0, False),
            ]
        )
    }
    (sample,) = families["portal_ad_group_last_change_timestamp_seconds"].samples
    assert sample == ({"domain": "firma.test", "group": "Gruppe-Admins"}, int(moment.timestamp()))


def test_clearing_writes_exactly_one_audit_entry(
    client: TestClient,  # noqa: F811
    fake: FakeDirectory,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    """Der fachliche Eintrag ersetzt „POST Pfad“ der zentralen Prüfung, statt daneben zu stehen."""
    token = change_once(client, fake)
    backdate_changes(settings, 60)
    with closing(sqlite3.connect(settings.database_path)) as conn:
        (before,) = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()
    client.post(CLEAR, data={"csrf_token": token, **GROUP, "reason": ""}, follow_redirects=False)
    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT actor, ip, action, outcome FROM audit_log WHERE id > ? ORDER BY id", (before,)
        ).fetchall()
    assert rows == [("admin", "testclient", "AD-Gruppe: Änderungen als geklärt markieren", "ok")]

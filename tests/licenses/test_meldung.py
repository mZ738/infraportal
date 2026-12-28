"""Seit 3.42.0: Lizenzzahlen per API melden (Migration 59, Anlage, Update, Verlauf, veraltet)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.licenses.api import ReportError, parse_report
from infraportal.licenses.config import LicenseSettings
from infraportal.licenses.evaluate import evaluate
from infraportal.licenses.metrics import license_families
from infraportal.licenses.models import REPORT_OK, REPORT_STALE, LicenseInput, ReportedLicense
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import LICENSE_REPORT_STALE, RuleInputs, rule_file

from ..conftest import base_env, csrf_from, load_settings_api, login, make_client
from .test_web import license_form

TOKEN = "t" * 40
READ = "r" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
READ_AUTH = {"Authorization": f"Bearer {READ}"}
NOW = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
TODAY = date(2026, 12, 4)


def report(*entries: dict, source: str = "Beispielprogramm") -> dict:
    return {
        "source": source,
        "entries": list(entries)
        or [{"key": "M1", "name": "Mandant 1", "purchased": 50, "used": 20}],
    }


def repo(tmp_path: Path) -> LicenseRepository:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return LicenseRepository(database)


@pytest.fixture
def api_client(tmp_path: Path):
    settings = load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": READ})
    with make_client(settings) as client:
        yield client, settings


def test_migration_59_keeps_licenses_as_manual(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:58]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 58")
        conn.execute(
            "INSERT INTO licenses (product, purchased, used, created_at, updated_at)"
            " VALUES ('Editor', 10, 4, ?, ?)",
            (stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 59
    (item,) = LicenseRepository(database).licenses()
    assert (item.source, item.source_key, item.reported_at, item.reported) == ("", "", None, False)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM push_checks").fetchone()[0] == 0


def test_first_report_creates_then_only_numbers_change(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    first = [ReportedLicense("M1", "Mandant 1", 50, 20), ReportedLicense("M2", "Mandant 2", 10, 3)]
    assert repository.apply_report("Programm", first, NOW) == (2, 0)
    m1 = next(item for item in repository.licenses() if item.source_key == "M1")
    assert (m1.product, m1.purchased, m1.used, m1.source) == ("Mandant 1", 50, 20, "Programm")
    assert m1.reported
    assert m1.reported_at == NOW
    # Im Portal gepflegt: Produkt und Zuständige bleiben, die Zahlen gehören der Meldung.
    repository.save_license(
        LicenseInput(product="Umbenannt", responsible="Team A", purchased=999, used=999), m1.id
    )
    m1 = repository.license(m1.id)
    assert m1 is not None
    assert (m1.product, m1.responsible, m1.purchased, m1.used) == ("Umbenannt", "Team A", 50, 20)
    later = NOW + timedelta(hours=6)
    again = [ReportedLicense("M1", "Neuer Name", None, 25)]
    assert repository.apply_report("Programm", again, later) == (0, 1)
    m1 = repository.license(m1.id)
    assert m1 is not None
    # null = nicht ermittelt: gekauft bleibt; der Name aus der Meldung ändert nichts mehr.
    assert (m1.product, m1.purchased, m1.used, m1.reported_at) == ("Umbenannt", 50, 25, later)
    history = repository.usage_history(m1.id)
    assert [(p.purchased, p.used) for p in history] == [(50, 25), (50, 20)]
    # Gleiche Zahlen: kein neuer Punkt. Gleicher Schlüssel, andere Herkunft: eigene Lizenz.
    repository.apply_report("Programm", again, later + timedelta(hours=1))
    assert len(repository.usage_history(m1.id)) == 2
    assert repository.apply_report("Anderes", [ReportedLicense("M1", "x", 1, 1)], later) == (1, 0)


def test_stale_after_the_setting(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.apply_report("Programm", [ReportedLicense("M1", "Mandant 1", 50, 49)], NOW)
    repository.save_license(LicenseInput(product="Von Hand", purchased=5, used=1))
    settings = LicenseSettings(report_stale_minutes=60)
    fresh = evaluate(repository, settings, TODAY, NOW + timedelta(minutes=59))
    reports = {view.item.product: view.report for view in fresh.licenses}
    assert reports == {"Mandant 1": REPORT_OK, "Von Hand": ""}
    assert fresh.stale_licenses == []
    late = evaluate(repository, settings, TODAY, NOW + timedelta(minutes=61))
    assert [view.item.product for view in late.stale_licenses] == ["Mandant 1"]
    # Veraltet ändert die Stufe nicht (die gilt Ablauf und Auslastung).
    assert late.stale_licenses[0].level == "warning"  # 98 % genutzt
    never = evaluate(
        repository, LicenseSettings(report_stale_minutes=0), TODAY, NOW + timedelta(days=30)
    )
    assert never.stale_licenses == []
    assert late.stale_licenses[0].report == REPORT_STALE


def test_metrics_only_for_stale_reports(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.apply_report("Programm", [ReportedLicense("M1", "Mandant 1", 50, 20)], NOW)
    repository.apply_report(
        "Programm", [ReportedLicense("M2", "Mandant 2", 50, 20)], NOW + timedelta(days=1)
    )
    settings = LicenseSettings(report_stale_minutes=1440)
    now = NOW + timedelta(days=1, hours=1)
    text = "\n".join(
        family.render()
        for family in license_families(evaluate(repository, settings, TODAY, now), now)
    )
    assert 'portal_licenses_reports{state="ok"} 1' in text
    assert 'portal_licenses_reports{state="stale"} 1' in text
    stale = [
        line for line in text.splitlines() if line.startswith("portal_licenses_report_stale_hours{")
    ]
    assert len(stale) == 1
    assert 'name="Mandant 1"' in stale[0]
    assert 'source="Programm"' in stale[0]
    assert stale[0].endswith(" 25")
    rules = {
        r["alert"]: r
        for g in rule_file(
            RuleInputs(
                settings=MonitoringSettings(),
                base_url=None,
                forecast_warn_days=14,
                systems=False,
                certificates=False,
                endpoints=False,
                licenses=True,
            )
        )["groups"]
        for r in g["rules"]
    }
    assert rules[LICENSE_REPORT_STALE]["expr"] == "portal_licenses_report_stale_hours"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"source": ""}, "source"),
        ({"entries": []}, "entries"),
        ({"entries": [{"name": "ohne Schlüssel"}]}, "entries[0].key"),
        ({"entries": [{"key": "A", "used": -1}]}, "entries[0].used"),
        ({"entries": [{"key": "A", "used": True}]}, "entries[0].used"),
        ({"entries": [{"key": "A", "purchased": "5"}]}, "entries[0].purchased"),
        ({"entries": [{"key": "A"}, {"key": "A"}]}, "entries[1].key"),
        ({"entries": [{"key": "A", "figures": [1]}]}, "entries[0].figures"),
        ({"entries": [{"key": "A", "figures": {"Konten": "31"}}]}, "entries[0].figures.Konten"),
        ({"entries": [{"key": "A", "figures": {"Konten": -1}}]}, "entries[0].figures.Konten"),
        ({"entries": [{"key": "A", "figures": {"x" * 61: 1}}]}, "entries[0].figures"),
        (
            {"entries": [{"key": "A", "figures": {str(n): n for n in range(11)}}]},
            "entries[0].figures",
        ),
        ({"entries": [{"key": "A\x01"}]}, "entries[0].key"),
    ],
)
def test_report_names_the_wrong_field(change: dict, message: str) -> None:
    with pytest.raises(ReportError, match=message.replace("[", r"\[").replace("]", r"\]")):
        parse_report({**report(), **change})


def test_name_defaults_to_the_key() -> None:
    _, (entry,) = parse_report({"source": "P", "entries": [{"key": " M 1 ", "used": 3}]})
    assert (entry.key, entry.name, entry.purchased, entry.used) == ("M 1", "M 1", None, 3)


def test_api_creates_updates_and_audits(api_client) -> None:
    client, settings = api_client
    answer = client.post("/api/v1/licenses/report", json=report(), headers=AUTH)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"added": 1, "updated": 0}
    again = client.post(
        "/api/v1/licenses/report",
        json=report({"key": "M1", "name": "Mandant 1", "purchased": 50, "used": 21}),
        headers=AUTH,
    )
    assert again.json() == {"added": 0, "updated": 1}
    (item,) = LicenseRepository(Database(settings.database_path)).licenses()
    assert (item.product, item.used, item.source) == ("Mandant 1", 21, "Beispielprogramm")
    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT actor, action, target FROM audit_log WHERE action = 'Lizenzen melden'"
        ).fetchall()
    assert rows == [
        ("API-Token: test-voll", "Lizenzen melden", "Beispielprogramm: 1 neu, 0 aktualisiert"),
        ("API-Token: test-voll", "Lizenzen melden", "Beispielprogramm: 0 neu, 1 aktualisiert"),
    ]


def test_api_refuses_bad_tokens_and_reports(api_client) -> None:
    client, _ = api_client
    assert client.post("/api/v1/licenses/report", json=report()).status_code == 401
    assert (
        client.post("/api/v1/licenses/report", json=report(), headers=READ_AUTH).status_code == 403
    )
    bad = client.post("/api/v1/licenses/report", json={"source": "P"}, headers=AUTH)
    assert bad.status_code == 422
    assert "entries" in bad.json()["detail"]
    assert client.post("/api/v1/licenses/report", content=b"{", headers=AUTH).status_code == 422
    huge = b"{" + b" " * (1024 * 1024) + b"}"
    assert client.post("/api/v1/licenses/report", content=huge, headers=AUTH).status_code == 413
    # Windows PowerShell 5.1 schreibt mit BOM.
    body = '﻿{"source": "P", "entries": [{"key": "A", "used": 1}]}'.encode()
    assert client.post("/api/v1/licenses/report", content=body, headers=AUTH).status_code == 200


def test_api_is_gone_without_the_app(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN, "APPS_DISABLED": "licenses"}
    settings = load_settings_api(env)
    with make_client(settings) as client:
        assert (
            client.post("/api/v1/licenses/report", json=report(), headers=AUTH).status_code == 404
        )


def test_form_locks_the_reported_numbers(api_client) -> None:
    client, settings = api_client
    client.post("/api/v1/licenses/report", json=report(), headers=AUTH)
    assert login(client).status_code == 303
    (item,) = LicenseRepository(Database(settings.database_path)).licenses()
    page = client.get(f"/licenses/licenses/{item.id}").text
    assert "Beispielprogramm" in page
    assert "<code>M1</code>" in page
    assert 'name="purchased" value="50" maxlength="12" readonly' in page
    assert 'name="used" value="20" maxlength="12" readonly' in page
    saved = client.post(
        f"/licenses/licenses/{item.id}",
        data=license_form(client, product="Mandant 1", purchased="1", used="1", responsible="Team"),
        follow_redirects=False,
    )
    assert saved.status_code == 303
    item = LicenseRepository(Database(settings.database_path)).license(item.id)
    assert item is not None
    assert (item.purchased, item.used, item.responsible) == (50, 20, "Team")
    listing = client.get("/licenses/licenses").text
    assert "gemeldet: Beispielprogramm" in listing
    # Löschen bleibt möglich, mit Hinweis.
    confirm = client.get(f"/licenses/licenses/{item.id}/delete").text
    assert "legt die nächste" in confirm
    token = csrf_from(client.get("/account").text)
    gone = client.post(
        f"/licenses/licenses/{item.id}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert gone.status_code == 303
    assert LicenseRepository(Database(settings.database_path)).licenses() == []


def test_overview_lists_stale_reports(api_client) -> None:
    client, settings = api_client
    client.post("/api/v1/licenses/report", json=report(), headers=AUTH)
    with Database(settings.database_path).transaction() as conn:
        conn.execute("UPDATE licenses SET reported_at = '2026-01-01T00:00:00Z'")
    assert login(client).status_code == 303
    page = client.get("/licenses/").text
    assert 'id="meldungen"' in page
    assert "Meldung veraltet" in page
    assert "Mandant 1" in page
    assert "Meldung veraltet" in client.get("/licenses/licenses").text


def test_migration_74_adds_figures_and_keeps_licenses(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:73]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 73")
        conn.execute(
            "INSERT INTO licenses (product, purchased, used, created_at, updated_at)"
            " VALUES ('Editor', 10, 4, ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO license_usage_history (license_id, recorded_at, purchased, used)"
            " VALUES (1, ?, 10, 4)",
            (stamp,),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 74
    repository = LicenseRepository(database)
    (item,) = repository.licenses()
    assert (item.product, item.purchased, item.used) == ("Editor", 10, 4)
    assert len(repository.usage_history(item.id)) == 1
    assert repository.figure_history(item.id) == []


def test_figures_get_a_point_only_when_the_value_changes(tmp_path: Path) -> None:
    """Seit 3.50.0: weitere Kennzahlen einer gemeldeten Lizenz, mit Verlauf."""
    repository = repo(tmp_path)

    def send(moment: datetime, **figures: int) -> None:
        entry = ReportedLicense("M1", "Mandant 1", 50, 20, figures=tuple(figures.items()))
        repository.apply_report("Beispielprogramm", [entry], now=moment)

    send(NOW, Konten=31, Abteilungen=4)
    send(NOW + timedelta(hours=1), Konten=31, Abteilungen=4)
    send(NOW + timedelta(hours=2), Konten=33)
    (item,) = repository.licenses()
    points = repository.figure_history(item.id)
    assert [(point.name, point.value) for point in points] == [
        ("Konten", 33),
        ("Abteilungen", 4),
        ("Konten", 31),
    ]
    assert points[0].at == NOW + timedelta(hours=2)
    # Die Zahlen der Lizenz und ihr Verlauf bleiben davon unberührt.
    assert (item.purchased, item.used) == (50, 20)
    assert len(repository.usage_history(item.id)) == 1
    # Aufräumen lässt je Kennzahl den letzten Punkt vor der Grenze stehen.
    assert repository.prune_usage_history(1, now=NOW + timedelta(days=3)) == 1
    assert [(point.name, point.value) for point in repository.figure_history(item.id)] == [
        ("Konten", 33),
        ("Abteilungen", 4),
    ]
    assert repository.delete_license(item.id)
    with closing(sqlite3.connect(tmp_path / "portal.sqlite3")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM license_figures").fetchone()[0] == 0


def test_api_takes_figures_and_the_page_shows_them(api_client) -> None:
    client, settings = api_client
    entry = {"key": "M1", "name": "Mandant 1", "purchased": 50, "used": 20}
    first = {**entry, "figures": {"Konten": 31, "<b>Plätze</b>": 2, "leer": None}}
    assert client.post("/api/v1/licenses/report", json=report(first), headers=AUTH).json() == {
        "added": 1,
        "updated": 0,
    }
    assert login(client).status_code == 303
    (item,) = LicenseRepository(Database(settings.database_path)).licenses()
    page = client.get(f"/licenses/licenses/{item.id}").text
    assert "Weitere Kennzahlen" in page
    assert '<td data-label="Kennzahl"><div>Konten</div></td>' in page
    assert '<td data-label="Wert" class="num"><div>31</div></td>' in page
    assert "&lt;b&gt;Plätze&lt;/b&gt;" in page
    assert "<b>Plätze</b>" not in page
    assert "leer" not in page.split('id="figures"')[1].split("</section>")[0]
    assert "<h3>Verlauf</h3>" not in page
    # Die Liste zeigt die aktuellen Werte unter dem Produktnamen, maskiert und nach Name.
    listing = client.get("/licenses/licenses").text
    assert "&lt;b&gt;Plätze&lt;/b&gt; 2 · Konten 31" in listing
    assert "<b>Plätze</b>" not in listing

    second = {**entry, "figures": {"Konten": 33}}
    client.post("/api/v1/licenses/report", json=report(second), headers=AUTH)
    page = client.get(f"/licenses/licenses/{item.id}").text
    assert "<h3>Verlauf</h3>" in page
    assert '<td data-label="Wert" class="num"><div>33</div></td>' in page
    assert "Konten 33" in client.get("/licenses/licenses").text
    # Ohne Kennzahlen bleibt die Seite, wie sie war.
    client.post("/api/v1/licenses/report", json=report({"key": "M2", "used": 1}), headers=AUTH)
    other = max(LicenseRepository(Database(settings.database_path)).licenses(), key=lambda x: x.id)
    assert "Weitere Kennzahlen" not in client.get(f"/licenses/licenses/{other.id}").text

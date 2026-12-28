"""Seit 3.43.0: Lizenzpools - Migration 60, Bewertung, Verlauf, Messwerte, Regeln, Seiten."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, to_db_timestamp
from infraportal.fielderrors import FormError
from infraportal.licenses import forms
from infraportal.licenses.config import LicenseSettings
from infraportal.licenses.evaluate import LEVEL_CRITICAL, LEVEL_OK, LEVEL_WARNING, evaluate
from infraportal.licenses.metrics import license_families
from infraportal.licenses.models import (
    LicenseInput,
    PoolInput,
    ReportedLicense,
    UsagePoint,
    merge_history,
)
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import (
    LICENSE_NEARLY_FULL,
    LICENSE_POOL_MISMATCH,
    RuleInputs,
    rule_file,
)
from infraportal.repository import ROLE_VIEWER, Repository

from ..conftest import base_env, csrf_from, login, make_client

TODAY = date(2026, 12, 4)
OTHER = "Ein-anderes-Passwort-2026!"


def repo(tmp_path: Path) -> LicenseRepository:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return LicenseRepository(database)


def test_migration_60_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:59]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 59")
        conn.execute(
            "INSERT INTO licenses (product, purchased, used, source, source_key, created_at,"
            " updated_at) VALUES ('Mandant A', 100, 40, 'Beispielprogramm', 'A', ?, ?),"
            " ('Editor', 10, 4, '', '', ?, ?)",
            (stamp, stamp, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO license_usage_history (license_id, recorded_at, purchased, used)"
            " VALUES (1, ?, 100, 40)",
            (stamp,),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 60
    repository = LicenseRepository(database)
    items = repository.licenses()
    assert len(items) == 2
    assert all(item.pool_id is None for item in items)
    assert repository.pools() == []
    assert len(repository.usage_history(1)) == 1
    number = repository.save_pool(PoolInput(name="Kontingent", member_ids=(1, 2)))
    assert repository.pool(number).member_ids == (2, 1)  # nach Produkt sortiert
    assert {item.pool_id for item in repository.licenses()} == {number}
    # Pool löschen: Die Lizenzen bleiben, ohne Pool.
    assert repository.delete_pool(number)
    assert [item.pool_id for item in repository.licenses()] == [None, None]
    assert repository.pool(number) is None


def test_pool_adds_up_used_and_takes_over_usage_alarms(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    a = repository.save_license(LicenseInput(product="Mandant A", purchased=100, used=60))
    b = repository.save_license(LicenseInput(product="Mandant B", purchased=100, used=35))
    c = repository.save_license(
        LicenseInput(product="Mandant C", purchased=100, ends_on=TODAY + timedelta(days=5))
    )
    number = repository.save_pool(PoolInput(name="Kontingent", member_ids=(a, b, c)))
    result = evaluate(repository, LicenseSettings(), TODAY)
    pool = result.pools[0]
    assert (pool.purchased, pool.used) == (100, 95)
    assert pool.usage.percent == 95
    assert pool.usage.level == LEVEL_WARNING
    assert not pool.mismatch
    assert [item.id for item in pool.without_used] == [c]
    # Mitglieder: keine eigene Auslastung, der Ablauf meldet weiter.
    assert result.usage_licenses == []
    assert result.usage_pools == [pool]
    member_c = next(view for view in result.licenses if view.item.id == c)
    assert member_c.due.level == LEVEL_CRITICAL
    assert result.pool_of(a) is pool
    # Eigene Schwelle des Pools.
    repository.save_pool(
        PoolInput(name="Kontingent", usage_warn_percent=99, member_ids=(a, b, c)), number
    )
    assert evaluate(repository, LicenseSettings(), TODAY).pools[0].level == LEVEL_OK
    # Überbucht: mehr genutzt als gekauft, zusammengezählt.
    repository.save_license(
        LicenseInput(product="Mandant B", purchased=100, used=50, pool_id=number), b
    )
    result = evaluate(repository, LicenseSettings(), TODAY)
    assert result.pools[0].usage.level == LEVEL_CRITICAL
    assert result.overbooked == 1


def test_differing_purchased_takes_the_highest_and_warns(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    a = repository.save_license(LicenseInput(product="A", purchased=100, used=10))
    b = repository.save_license(LicenseInput(product="B", purchased=120, used=10))
    empty = repository.save_license(LicenseInput(product="Ohne", used=3))
    repository.save_pool(PoolInput(name="Kontingent", member_ids=(a, b, empty)))
    pool = evaluate(repository, LicenseSettings(), TODAY).pools[0]
    assert pool.mismatch
    assert pool.purchased == 120
    assert pool.used == 23
    assert pool.usage.level == LEVEL_OK
    assert pool.level == LEVEL_WARNING


def test_a_license_belongs_to_one_pool_at_most(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    a = repository.save_license(LicenseInput(product="A", purchased=10, used=1))
    first = repository.save_pool(PoolInput(name="Erster", member_ids=(a,)))
    second = repository.save_pool(PoolInput(name="Zweiter", member_ids=(a,)))
    assert repository.pool(first).member_ids == ()
    assert repository.pool(second).member_ids == (a,)
    # Das Lizenzformular setzt den Pool ebenso; die Meldung per API lässt ihn stehen.
    repository.save_license(LicenseInput(product="A", purchased=10, used=1, pool_id=first), a)
    assert repository.license(a).pool_id == first
    reported = repository.save_license(LicenseInput(product="Gemeldet"))
    with repository.database.transaction() as conn:
        conn.execute(
            "UPDATE licenses SET source = 'Beispielprogramm', source_key = 'M1' WHERE id = ?",
            (reported,),
        )
    repository.save_pool(PoolInput(name="Zweiter", member_ids=(reported,)), second)
    repository.apply_report("Beispielprogramm", [ReportedLicense("M1", "Gemeldet", 50, 20)])
    assert repository.license(reported).pool_id == second
    assert repository.license(reported).used == 20


def test_merge_history_takes_the_last_state_of_each_member() -> None:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    one = [UsagePoint(start + timedelta(days=5), 100, 30), UsagePoint(start, 100, 10)]
    two = [
        UsagePoint(start + timedelta(days=5), 120, 5),  # gleicher Zeitpunkt wie oben
        UsagePoint(start + timedelta(days=2), 100, None),
    ]
    merged = merge_history([one, two])
    assert [(p.at - start).days for p in merged] == [5, 0]  # Tag 2 ändert nichts
    assert [(p.purchased, p.used) for p in merged] == [(120, 35), (100, 10)]
    assert merge_history([]) == []


def test_pool_history_from_the_repository(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    a = repository.save_license(LicenseInput(product="A", purchased=10, used=1))
    b = repository.save_license(LicenseInput(product="B", purchased=10, used=2))
    now = datetime(2026, 12, 4, tzinfo=UTC)
    with repository.database.transaction() as conn:
        conn.execute("DELETE FROM license_usage_history")
        for number, days, used in ((a, 10, 1), (b, 8, 2), (a, 2, 4)):
            conn.execute(
                "INSERT INTO license_usage_history (license_id, recorded_at, purchased, used)"
                " VALUES (?, ?, 10, ?)",
                (number, to_db_timestamp(now - timedelta(days=days)), used),
            )
    number = repository.save_pool(PoolInput(name="P", member_ids=(a, b)))
    assert [p.used for p in repository.pool_history(number)] == [6, 3, 1]
    assert repository.pool_history(999) == []


def test_metrics_and_rules_for_pools(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    a = repository.save_license(LicenseInput(product="A", purchased=100, used=70))
    b = repository.save_license(LicenseInput(product="B", purchased=110, used=30))
    alone = repository.save_license(LicenseInput(product="Allein", purchased=10, used=10))
    repository.save_pool(PoolInput(name="Kontingent", responsible="Team", member_ids=(a, b)))
    families = {
        family.name: family.render()
        for family in license_families(evaluate(repository, LicenseSettings(), TODAY))
    }
    assert (
        'portal_licenses_used{id="pool-1",kind="pool",name="Kontingent"} 100'
        in (families["portal_licenses_used"])
    )
    assert (
        'portal_licenses_purchased{id="pool-1",kind="pool",name="Kontingent"} 110'
        in (families["portal_licenses_purchased"])
    )
    # Die Lizenzen behalten ihre Reihen ohne kind.
    assert f'portal_licenses_used{{id="{a}",name="A"}} 70' in families["portal_licenses_used"]
    usage = families["portal_licenses_usage_percent"]
    assert 'id="pool-1"' in usage
    assert 'kind="pool"' in usage
    assert f'id="{alone}"' in usage  # 100 % genutzt, Warnung
    assert f'id="{a}"' not in usage
    assert (
        'name="Kontingent",pool="pool-1",responsible="Team"} 1'
        in families["portal_licenses_pool_mismatch"]
    )
    assert (
        'portal_licenses_entries{kind="pool",level="warning"} 1'
        in (families["portal_licenses_entries"])
    )
    inputs = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.example.test",
        forecast_warn_days=14,
        systems=False,
        certificates=False,
        endpoints=False,
        licenses=True,
    )
    rules = {
        rule["alert"]: rule
        for group in rule_file(inputs)["groups"]
        for rule in group["rules"]
        if group["name"] == "portal-lizenzen"
    }
    assert rules[LICENSE_POOL_MISMATCH]["expr"] == "portal_licenses_pool_mismatch == 1"
    assert "Lizenzpool" in rules[LICENSE_NEARLY_FULL]["annotations"]["summary"]
    assert 'eq $labels.kind "pool"' in rules[LICENSE_NEARLY_FULL]["annotations"]["summary"]


@pytest.mark.parametrize(
    ("values", "members", "field"),
    [
        ({"name": ""}, [], "name"),
        ({"name": "P", "usage_warn_percent": "0"}, [], "usage_warn_percent"),
        ({"name": "P", "usage_warn_percent": "101"}, [], "usage_warn_percent"),
        ({"name": "P"}, ["99"], "members"),
        ({"name": "P"}, ["1x"], "members"),
        ({"name": "x" * 201}, [], "name"),
    ],
)
def test_pool_form_validation(values: dict[str, str], members: list[str], field: str) -> None:
    with pytest.raises(FormError) as info:
        forms.parse_pool(values, members, {1, 2})
    assert field in info.value.errors


def test_pool_form_parses_and_keeps_order() -> None:
    data = forms.parse_pool(
        {"name": " Kontingent ", "usage_warn_percent": "80", "team": "Betrieb"},
        ["2", "1", "2"],
        {1, 2},
    )
    assert (data.name, data.usage_warn_percent, data.member_ids) == ("Kontingent", 80, (2, 1))


# -- Seiten -------------------------------------------------------------------------------------


@pytest.fixture
def app_client(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, settings


def pool_form(client: TestClient, members: list[int], **fields) -> dict[str, object]:
    data = {
        "csrf_token": csrf_from(client.get("/account").text),
        "name": "Kontingent",
        "responsible": "Team Fachanwendung",
        "team": "Betrieb",
        "note": "",
        "usage_warn_percent": "",
    }
    data.update(fields)
    return {**data, "member": [str(number) for number in members]}


def audit(settings) -> list[str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT action FROM audit_log WHERE action LIKE 'Lizenzpool%' ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def test_pool_pages_create_edit_delete(app_client) -> None:
    client, settings = app_client
    assert login(client).status_code == 303
    repository = LicenseRepository(Database(settings.database_path))
    a = repository.save_license(LicenseInput(product="Mandant A", purchased=100, used=60))
    b = repository.save_license(LicenseInput(product="Mandant B", purchased=120, used=50))
    assert "Noch kein Pool" in client.get("/licenses/pools").text
    assert client.get("/licenses/pools/new").status_code == 200
    answer = client.post(
        "/licenses/pools/new",
        data=pool_form(client, [a, b]),
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    pool = repository.pools()[0]
    assert pool.member_ids == (a, b)
    page = client.get(f"/licenses/pools/{pool.id}").text
    assert "Lizenzpool Kontingent" in page
    assert "verschiedene Werte" in page  # 100 und 120
    assert "weicht ab" in page
    assert "Nutzung im Verlauf" in page
    assert "110 %" not in page
    assert "Kontingent" in client.get("/licenses/pools").text
    lic = client.get(f"/licenses/licenses/{a}").text
    assert "Gehört zum Lizenzpool" in lic
    assert f'value="{pool.id}" selected' in lic
    assert "Pool: Kontingent" in client.get("/licenses/licenses").text
    assert "Kontingent" in client.get("/licenses/").text  # Auslastung: Pool auf Warnung
    csv = client.get("/licenses/pools.csv")
    assert csv.status_code == 200
    assert "Kontingent" in csv.text
    assert "Pool" in client.get("/licenses/licenses.csv").text.splitlines()[0]
    # Bearbeiten: eine Lizenz heraus.
    answer = client.post(
        f"/licenses/pools/{pool.id}",
        data=(pool_form(client, [a], usage_warn_percent="50")),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert repository.pool(pool.id).member_ids == (a,)
    assert repository.pool(pool.id).usage_warn_percent == 50
    # Fehler: unbekannte Lizenz.
    bad = client.post(f"/licenses/pools/{pool.id}", data=(pool_form(client, [999])))
    assert bad.status_code == 400
    assert "Unbekannte Lizenz" in bad.text
    # Löschen mit Bestätigungsseite.
    confirm = client.get(f"/licenses/pools/{pool.id}/delete").text
    assert "bleiben erhalten" in confirm
    # Derselbe Knopf wie auf den Löschseiten der anderen Anwendungen (bis 4.11.0 „Löschen“).
    assert '<button type="submit" class="button danger solid">Endgültig löschen</button>' in confirm
    assert f'action="/licenses/pools/{pool.id}/delete" class="actions">' in confirm
    token = csrf_from(client.get("/account").text)
    answer = client.post(
        f"/licenses/pools/{pool.id}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    assert repository.pools() == []
    assert repository.license(a).pool_id is None
    assert client.get(f"/licenses/pools/{pool.id}").status_code == 404
    assert audit(settings) == [
        "Lizenzpool anlegen",
        "Lizenzpools exportieren",
        "Lizenzpool ändern",
        "Lizenzpool löschen",
    ]


def test_license_form_sets_and_checks_the_pool(app_client) -> None:
    from .test_web import license_form

    client, settings = app_client
    assert login(client).status_code == 303
    repository = LicenseRepository(Database(settings.database_path))
    pool = repository.save_pool(PoolInput(name="Kontingent"))
    answer = client.post(
        "/licenses/licenses/new", data=license_form(client, pool=str(pool)), follow_redirects=False
    )
    assert answer.status_code == 303
    assert repository.licenses()[0].pool_id == pool
    bad = client.post("/licenses/licenses/new", data=license_form(client, pool="4711"))
    assert bad.status_code == 400
    assert "vorhandenen Pool" in bad.text


def test_viewer_sees_pools_but_cannot_change(app_client) -> None:
    client, settings = app_client
    database = Database(settings.database_path)
    database.migrate()
    repository = LicenseRepository(database)
    number = repository.save_pool(PoolInput(name="Kontingent"))
    Repository(database).create_user("leser", OTHER, ROLE_VIEWER, apps=["licenses"])
    assert login(client, "leser", OTHER).status_code == 303
    assert client.get("/licenses/pools").status_code == 200
    assert "Pool anlegen" not in client.get("/licenses/pools").text
    page = client.get(f"/licenses/pools/{number}")
    assert page.status_code == 200
    assert "Speichern" not in page.text
    assert client.get("/licenses/pools.csv").status_code == 200
    assert client.get("/licenses/pools/new").status_code == 403
    assert client.get(f"/licenses/pools/{number}/delete").status_code == 403
    for path in (
        "/licenses/pools/new",
        f"/licenses/pools/{number}",
        f"/licenses/pools/{number}/delete",
    ):
        assert client.post(path, data=(pool_form(client, []))).status_code == 403, path
    assert repository.pool(number).name == "Kontingent"


def test_wrong_csrf_token_is_refused(app_client) -> None:
    client, _ = app_client
    assert login(client).status_code == 303
    data = pool_form(client, [])
    data["csrf_token"] = "falsch"
    assert client.post("/licenses/pools/new", data=data).status_code == 403


# -- Sachgebiet (seit 3.45.0 Pflicht, Pool und Lizenzen passen zusammen) ------------------------


def test_team_is_required_for_pool_license_and_credential() -> None:
    with pytest.raises(FormError) as pool:
        forms.parse_pool({"name": "P"}, [], {1})
    assert pool.value.errors["team"] == "Bitte das Sachgebiet angeben"
    with pytest.raises(FormError) as license_:
        forms.parse_license({"product": "P", "kind": "other"}, (60, 14), lambda raw, errors: ())
    assert license_.value.errors["team"] == "Bitte das Sachgebiet angeben"
    with pytest.raises(FormError) as credential:
        forms.parse_credential(
            {"name": "N", "kind": "token"}, None, (60, 14), lambda raw, errors: ()
        )
    assert credential.value.errors["team"] == "Bitte das Sachgebiet angeben"


def test_license_must_match_the_team_of_its_pool() -> None:
    pools = {7: ("Kontingent", "Betrieb")}
    values = {"product": "P", "kind": "other", "pool": "7", "team": "Fachbereich"}
    with pytest.raises(FormError) as info:
        forms.parse_license(values, (60, 14), lambda raw, errors: (), pools, pools)
    assert info.value.errors["team"] == "Der Pool „Kontingent“ hat das Sachgebiet „Betrieb“"
    same = forms.parse_license(
        {**values, "team": "betrieb"}, (60, 14), lambda raw, errors: (), pools, pools
    )
    assert (same.pool_id, same.team) == (7, "betrieb")


def test_pool_refuses_members_of_another_team_but_keeps_those_without() -> None:
    teams = {1: ("Editor Pro", "Fachbereich"), 2: ("Viewer", ""), 3: ("Suite", "Betrieb")}
    values = {"name": "Kontingent", "team": "Betrieb"}
    with pytest.raises(FormError) as info:
        forms.parse_pool(values, ["1", "2", "3"], teams, teams)
    assert info.value.errors["members"] == "Anderes Sachgebiet als der Pool: Editor Pro"
    assert forms.parse_pool(values, ["2", "3"], teams, teams).member_ids == (2, 3)


def test_pool_page_has_tabs_and_the_form_follows_the_grid(app_client) -> None:
    """Kopf mit Kennzahlen, Reiter, Formular im Raster."""
    client, settings = app_client
    assert login(client).status_code == 303
    new = client.get("/licenses/pools/new").text
    assert "<h1>Pool anlegen</h1>" in new
    assert "data-tabs" not in new
    assert '<div class="form-grid">' in new
    assert '<div class="actions form-bar">' in new
    # Jede Zelle endet mit ihrem Feld: Hinweis und Fehler stehen im Feldnamen darüber.
    assert new.index('id="field-name"') < new.index('id="field-usage_warn_percent"')
    assert '<div class="grid-2">' not in new
    database = Database(settings.database_path)
    number = LicenseRepository(database).save_pool(PoolInput(name="Kontingent", team="Betrieb"))
    page = client.get(f"/licenses/pools/{number}").text
    keys = ["lizenzen", "verlauf", "angaben"]
    positions = [page.index(f'<a id="tab-{key}" href="#{key}"') for key in keys]
    assert positions == sorted(positions)
    for key in keys:
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    assert 'href="#lizenzen" data-tab-selected>Lizenzen <span class="tab-count">0</span>' in page
    assert page.index('<h1 id="pool-state">') < page.index('<nav class="page-tabs"')
    saved = client.get(f"/licenses/pools/{number}?msg=saved").text
    assert 'href="#angaben" data-tab-selected' in saved
    bad = client.post(f"/licenses/pools/{number}", data=pool_form(client, [], name=""))
    assert bad.status_code == 400
    assert 'href="#angaben" data-tab-selected' in bad.text
    assert bad.text.count("data-tab-selected") == 1

"""Seit 3.44.0: Sachgebiet an Lizenzen, Pools und Zugängen; Labels für persönliche Abonnements."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

from infraportal.config import LICENSES_APP, load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.integrations.prometheus.exposition import Family
from infraportal.licenses.config import LicenseSettings
from infraportal.licenses.evaluate import evaluate
from infraportal.licenses.metrics import license_families
from infraportal.licenses.models import CredentialInput, LicenseInput, PoolInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.probes import ProbeTarget, file_sd
from infraportal.monitoring.rules import AREA_TITLES, LICENSE_EXPIRES, RuleInputs, rule_file
from infraportal.suggestions import SuggestionStore

from ..conftest import base_env, csrf_from, login, make_client
from ..licenses.test_web import license_form

TODAY = date(2026, 12, 4)


def repo(tmp_path: Path) -> LicenseRepository:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return LicenseRepository(database)


@pytest.fixture
def app_client(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, settings


def test_migration_61_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:60]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 60")
        conn.execute(
            "INSERT INTO license_pools (name, responsible, note, created_at, updated_at)"
            " VALUES ('Kontingent', 'Team', '', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO licenses (product, purchased, used, pool_id, created_at, updated_at)"
            " VALUES ('Editor', 10, 4, 1, ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO credentials (name, kind, created_at, updated_at)"
            " VALUES ('svc_backup', 'service', ?, ?)",
            (stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 61
    repository = LicenseRepository(database)
    assert [(item.product, item.team) for item in repository.licenses()] == [("Editor", "")]
    assert [(pool.name, pool.team) for pool in repository.pools()] == [("Kontingent", "")]
    assert [(item.name, item.team) for item in repository.credentials()] == [("svc_backup", "")]


def test_team_round_trip_in_the_repository(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    number = repository.save_license(LicenseInput(product="Editor", team="Arbeitsplatz"))
    pool = repository.save_pool(PoolInput(name="Kontingent", team="Fachanwendung"))
    credential = repository.save_credential(CredentialInput(name="svc_a", team="Betrieb"))
    assert repository.license(number).team == "Arbeitsplatz"
    assert repository.pool(pool).team == "Fachanwendung"
    assert repository.credential(credential).team == "Betrieb"
    repository.save_license(LicenseInput(product="Editor", team=""), number)
    assert repository.license(number).team == ""


def test_form_list_filter_and_csv(app_client) -> None:
    client, _settings = app_client
    assert login(client).status_code == 303
    for product, team in (("Editor Pro", "Arbeitsplatz"), ("Archiv", "Fachanwendung")):
        answer = client.post(
            "/licenses/licenses/new",
            data=license_form(client, product=product, team=team),
            follow_redirects=False,
        )
        assert answer.status_code == 303
    page = client.get("/licenses/licenses").text
    assert "<th" in page
    assert "Sachgebiet" in page
    assert '<option value="Arbeitsplatz"' in page
    filtered = client.get("/licenses/licenses", params={"team": "Arbeitsplatz"}).text
    assert "Editor Pro" in filtered
    assert "Archiv" not in filtered
    # Ein unbekanntes Sachgebiet filtert nicht, statt alles auszublenden.
    unknown = client.get("/licenses/licenses", params={"team": "Gibt es nicht"}).text
    assert "Editor Pro" in unknown
    assert "Archiv" in unknown
    csv = client.get("/licenses/licenses.csv", params={"team": "Fachanwendung"})
    lines = csv.content.decode("utf-8-sig").splitlines()
    # Seit 3.46.0 folgen Mandant und Lizenznummer hinter dem Sachgebiet.
    assert lines[0].endswith(";Sachgebiet;Mandant;Lizenznummer")
    assert len(lines) == 2
    assert lines[1].endswith(";Fachanwendung;;")


def test_credential_form_keeps_the_team(app_client) -> None:
    client, settings = app_client
    assert login(client).status_code == 303
    answer = client.post(
        "/licenses/credentials/new",
        data={
            "csrf_token": csrf_from(client.get("/account").text),
            "name": "Token Backup",
            "kind": "apikey",
            "service": "Backup",
            "expires_on": "2027-12-10",
            "owner": "Ops",
            "team": "Betrieb",
            "note": "",
            "warn_days": "",
            "critical_days": "",
            "systems": "",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    repository = LicenseRepository(Database(settings.database_path))
    assert [item.team for item in repository.credentials()] == ["Betrieb"]
    filtered = client.get("/licenses/credentials", params={"team": "Betrieb"}).text
    assert "Token Backup" in filtered


def test_renaming_a_team_reaches_the_licenses(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    number = repository.save_license(LicenseInput(product="Editor", team="Alt"))
    pool = repository.save_pool(PoolInput(name="Kontingent", team="Alt"))
    credential = repository.save_credential(CredentialInput(name="svc_a", team="Alt"))
    store = SuggestionStore(Database(tmp_path / "portal.sqlite3"), [LICENSES_APP])
    store.add("team", ["Alt"])
    assert store.rename("team", "Alt", "Neu", apply_to_records=True) == 3
    assert repository.license(number).team == "Neu"
    assert repository.pool(pool).team == "Neu"
    assert repository.credential(credential).team == "Neu"


def test_metrics_carry_team_and_pool_only_when_set(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    soon = TODAY + timedelta(days=10)
    with_team = repository.save_license(
        LicenseInput(product="Editor", ends_on=soon, team="Arbeitsplatz")
    )
    without = repository.save_license(LicenseInput(product="Archiv", ends_on=soon))
    pool = repository.save_pool(PoolInput(name="Kontingent", member_ids=(with_team,)))
    families = {
        family.name: family.render()
        for family in license_families(evaluate(repository, LicenseSettings(), TODAY))
    }
    expiry = families["portal_licenses_expiry_days"].splitlines()
    mine = next(line for line in expiry if f'id="{with_team}"' in line)
    other = next(line for line in expiry if f'id="{without}"' in line)
    assert 'sachgebiet="Arbeitsplatz"' in mine
    assert f'pool="pool-{pool}"' in mine
    assert "sachgebiet=" not in other
    assert "pool=" not in other


def test_empty_optional_labels_are_dropped_others_kept() -> None:
    family = Family("demo", "Demo")
    family.add(1, name="", sachgebiet="", pool="")
    assert 'demo{name=""} 1' in family.render()


def test_rules_carry_the_area() -> None:
    inputs = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.example.test",
        forecast_warn_days=14,
        systems=True,
        certificates=True,
        endpoints=False,
        probes=True,
        vulnerability_fetch_days=3,
        ad_groups=True,
        automic=True,
        licenses=True,
        licenses_failures=3,
    )
    groups = {group["name"]: group["rules"] for group in rule_file(inputs)["groups"]}
    assert all("bereich" not in rule["labels"] for rule in groups["portal-betrieb"])
    areas = {
        rule["alert"]: rule["labels"].get("bereich")
        for name, rules in groups.items()
        if name != "portal-betrieb"
        for rule in rules
    }
    assert set(areas.values()) - {None} <= set(AREA_TITLES)
    assert areas[LICENSE_EXPIRES] == "lizenzen"
    assert areas["DefenderBefund"] == "sicherheit"
    assert areas["PrueferNichtErreichbar"] is None
    assert {"lizenzen", "zertifikate", "server", "ad", "automic", "push"} <= set(areas.values())


def test_probe_targets_carry_the_team() -> None:
    target = ProbeTarget(
        address="app01.example.test:443",
        module="tcp_connect",
        server="app01",
        server_id=1,
        check="port",
        name="Port 443",
        team="Betrieb",
    )
    plain = ProbeTarget(
        address="app02.example.test:443",
        module="tcp_connect",
        server="app02",
        server_id=2,
        check="port",
        name="Port 443",
    )
    entries = file_sd([target, plain])
    assert entries[0]["labels"]["sachgebiet"] == "Betrieb"
    assert "sachgebiet" not in entries[1]["labels"]

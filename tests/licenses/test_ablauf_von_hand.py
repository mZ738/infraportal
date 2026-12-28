"""Seit 3.41.1: Ablauf des PAT im Eintrag; Datum als TT.MM.JJJJ; Automic-Token übernommen.

Ein von Hand angelegter Ablauf muss sich ausfüllen lassen. Bearbeitbar ist der Ablauf,
solange die API nicht gefragt wird: mit Schalter aus oder ohne Adresse von Azure DevOps Services.
"""

from __future__ import annotations

import dataclasses
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.licenses.models import FoundCredential
from infraportal.licenses.repository import LicenseRepository
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.runtime_settings import SettingsStore

from ..conftest import base_env, csrf_from, login, make_client

PAT = "p" * 52
CLOUD = AzureDevOpsConfig(url="https://dev.azure.com/beispiel-org", pat=PAT)
ONPREM = AzureDevOpsConfig(url="https://devops.firma.example/Sammlung", pat=PAT)
OTHER = "Ein-anderes-Passwort-2026!"


@pytest.fixture
def app_client(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, settings


def sync_of(client: TestClient):
    return client.app.state.licenses.state.sync


def entry(settings, source: str, key: str, name: str) -> int:
    repository = LicenseRepository(Database(settings.database_path))
    repository.apply_source(
        source,
        [FoundCredential(source, key, name, "token", name, None, detail="Ablauf unbekannt")],
        complete=True,
        now=utc_now(),
    )
    return next(item.id for item in repository.credentials() if item.source == source)


def post(client: TestClient, credential_id: int, expires: str) -> object:
    page = client.get(f"/licenses/credentials/{credential_id}").text
    return client.post(
        f"/licenses/credentials/{credential_id}",
        data={
            "csrf_token": csrf_from(page),
            "name": "egal",
            "kind": "token",
            "service": "egal",
            "expires_on": expires,
            "owner": "Team Betrieb",
            "team": "Betrieb",
            "note": "",
            "warn_days": "",
            "critical_days": "",
            "systems": "",
        },
        follow_redirects=False,
    )


def expiry_input(page: str) -> str:
    match = re.search(r'<input[^>]*id="field-expires_on"[^>]*>', page)
    assert match is not None
    return match.group(0)


def stored(settings, key: str) -> str | None:
    return SettingsStore(Database(settings.database_path)).values().get(key)


def audit_targets(settings) -> list[str]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute("SELECT target FROM audit_log WHERE action = 'Ablauf ändern'")
        return [row[0] for row in rows]


@pytest.mark.parametrize(
    ("config", "lookup"),
    [(CLOUD, False), (ONPREM, True)],
    ids=["schalter-aus-cloud", "schalter-an-onprem"],
)
def test_pat_expiry_is_editable_while_the_api_is_not_asked(
    app_client, config: AzureDevOpsConfig, lookup: bool
) -> None:
    client, settings = app_client
    sync = sync_of(client)
    sync.azure_devops = config
    sync.settings = dataclasses.replace(sync.settings, azdo_lookup=lookup)
    number = entry(settings, "azdo", "pat", "PAT der Azure-DevOps-Anbindung")
    assert login(client).status_code == 303
    page = client.get(f"/licenses/credentials/{number}").text
    assert "readonly" not in expiry_input(page)
    assert 'placeholder="TT.MM.JJJJ"' in expiry_input(page)
    assert post(client, number, "31.03.2027").status_code == 303
    # Dieselbe Angabe wie die Einstellung; der nächste Abruf setzt sie nicht zurück.
    assert stored(settings, "LICENSES_AZDO_PAT_EXPIRES") == "31.03.2027"
    assert sync.settings.azdo_pat_expires == date(2027, 3, 31)
    item = LicenseRepository(Database(settings.database_path)).credential(number)
    assert item.expires_on == date(2027, 3, 31)
    assert item.owner == "Team Betrieb"
    assert "31.03.2027" in client.get("/licenses/credentials").text
    assert 'value="31.03.2027"' in client.get(f"/licenses/credentials/{number}").text
    assert audit_targets(settings) == ["PAT der Azure-DevOps-Anbindung: 31.03.2027"]
    # Leeres Feld entfernt das Datum (und die Einstellung).
    assert post(client, number, "").status_code == 303
    assert stored(settings, "LICENSES_AZDO_PAT_EXPIRES") is None
    assert LicenseRepository(Database(settings.database_path)).credential(number).expires_on is None
    assert audit_targets(settings)[-1] == "PAT der Azure-DevOps-Anbindung: entfernt"


def test_pat_expiry_from_the_api_stays_locked(app_client) -> None:
    client, settings = app_client
    sync = sync_of(client)
    sync.azure_devops = CLOUD
    sync.settings = dataclasses.replace(sync.settings, azdo_lookup=True)
    number = entry(settings, "azdo", "pat", "PAT der Azure-DevOps-Anbindung")
    assert login(client).status_code == 303
    page = client.get(f"/licenses/credentials/{number}").text
    assert "readonly" in expiry_input(page)
    assert "wird aus Azure DevOps gelesen" in page
    assert "focus=LICENSES_AZDO_LOOKUP" in page
    assert post(client, number, "31.03.2027").status_code == 303
    assert stored(settings, "LICENSES_AZDO_PAT_EXPIRES") is None
    assert LicenseRepository(Database(settings.database_path)).credential(number).expires_on is None


def test_ad_expiry_stays_locked_and_bad_dates_are_named(app_client) -> None:
    client, settings = app_client
    number = entry(settings, "ad", "firma.example\\svc_a", "svc_a")
    assert login(client).status_code == 303
    assert "readonly" in expiry_input(client.get(f"/licenses/credentials/{number}").text)
    sync_of(client).azure_devops = ONPREM
    pat = entry(settings, "azdo", "pat", "PAT der Azure-DevOps-Anbindung")
    answer = post(client, pat, "31.13.2027")
    assert answer.status_code == 400
    assert "Datum als TT.MM.JJJJ" in answer.text
    assert stored(settings, "LICENSES_AZDO_PAT_EXPIRES") is None
    # JJJJ-MM-TT wird angenommen und als TT.MM.JJJJ gespeichert.
    assert post(client, pat, "2027-02-01").status_code == 303
    assert stored(settings, "LICENSES_AZDO_PAT_EXPIRES") == "01.02.2027"


def test_viewer_cannot_set_the_expiry(app_client) -> None:
    client, settings = app_client
    sync_of(client).azure_devops = ONPREM
    number = entry(settings, "azdo", "pat", "PAT der Azure-DevOps-Anbindung")
    database = Database(settings.database_path)
    Repository(database).create_user("leser", OTHER, ROLE_VIEWER, apps=["licenses"])
    assert login(client, "leser", OTHER).status_code == 303
    assert "readonly" in expiry_input(client.get(f"/licenses/credentials/{number}").text)
    answer = client.post(
        f"/licenses/credentials/{number}",
        data={"csrf_token": csrf_from(client.get("/account").text), "expires_on": "01.01.2030"},
    )
    assert answer.status_code == 403
    assert stored(settings, "LICENSES_AZDO_PAT_EXPIRES") is None


# --- Übernahme des Automic-Tokens: Er wird ein normaler manueller Eintrag ---------------------


def old_state(tmp_path: Path, *, value: str | None, with_entry: bool) -> Database:
    """Stand von 3.41.0: Einstellung „Token läuft ab am“ und/oder Zugang mit Herkunft Automic."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        if value is not None:
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at, updated_by)"
                " VALUES ('LICENSES_AUTOMIC_EXPIRES', ?, '2026-12-03T10:00:00Z', 'admin')",
                (value,),
            )
        if with_entry:
            conn.execute(
                "INSERT INTO systems (name, first_report_at, last_report_at)"
                " VALUES ('app01', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
            )
            cursor = conn.execute(
                "INSERT INTO credentials (name, kind, service, owner, expires_on, source,"
                " source_key, detail, note, warn_days, created_at, updated_at) VALUES"
                " ('Token der Automic-Anbindung', 'token', 'Automic', 'Team Batch', '2027-03-01',"
                " 'automic', 'token', 'Ablauf von Hand eingetragen', 'Bemerkung', 30,"
                " '2026-12-03T10:00:00Z', '2026-12-03T10:00:00Z')"
            )
            conn.execute(
                "INSERT INTO credential_systems (credential_id, system_id)"
                " SELECT ?, id FROM systems WHERE name = 'app01'",
                (cursor.lastrowid,),
            )
            conn.execute(
                "INSERT INTO license_fetches (source, started_at, finished_at, ok, rows, message)"
                " VALUES ('automic', '2026-12-03T10:00:00Z', '2026-12-03T10:00:00Z', 1, 1, 'x')"
            )
    return database


def raw_setting(database: Database) -> str | None:
    with database.connect() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'LICENSES_AUTOMIC_EXPIRES'"
        ).fetchone()
    return row["value"] if row else None


def fetch_sources(database: Database) -> list[str]:
    with database.connect() as conn:
        return [row["source"] for row in conn.execute("SELECT source FROM license_fetches")]


def test_an_automic_entry_becomes_a_manual_one(tmp_path: Path) -> None:
    database = old_state(tmp_path, value="01.03.2027", with_entry=True)
    repository = LicenseRepository(database)
    assert repository.adopt_automic_token() != ""
    (item,) = repository.credentials()
    assert (item.source, item.name, item.kind, item.service) == (
        "manual",
        "Token der Automic-Anbindung",
        "token",
        "Automic",
    )
    assert item.expires_on == date(2027, 3, 1)
    assert (item.owner, item.note, item.warn_days) == ("Team Batch", "Bemerkung", 30)
    assert [ref.name for ref in item.systems] == ["app01"]
    assert not item.automatic
    assert raw_setting(database) is None
    assert "automic" not in fetch_sources(database)
    # Ein zweiter Lauf ändert nichts mehr.
    assert repository.adopt_automic_token() == ""
    assert len(repository.credentials()) == 1


def test_only_a_date_gives_a_new_manual_entry(tmp_path: Path) -> None:
    database = old_state(tmp_path, value="2027-04-15", with_entry=False)
    repository = LicenseRepository(database)
    assert repository.adopt_automic_token() != ""
    (item,) = repository.credentials()
    assert (item.source, item.name, item.expires_on) == (
        "manual",
        "Token der Automic-Anbindung",
        date(2027, 4, 15),
    )
    assert raw_setting(database) is None
    assert repository.adopt_automic_token() == ""
    assert len(repository.credentials()) == 1


def test_an_entry_without_setting_and_nothing_at_all(tmp_path: Path) -> None:
    database = old_state(tmp_path, value=None, with_entry=True)
    repository = LicenseRepository(database)
    repository.adopt_automic_token()
    (item,) = repository.credentials()
    assert item.source == "manual"
    assert item.expires_on == date(2027, 3, 1)  # bleibt, wenn keine Einstellung da ist
    empty = old_state(tmp_path / "leer", value=None, with_entry=False)
    assert LicenseRepository(empty).adopt_automic_token() == ""
    assert LicenseRepository(empty).credentials() == []


def test_the_portal_adopts_on_start_and_ignores_an_old_env_value(tmp_path: Path) -> None:
    database = old_state(tmp_path, value="01.03.2027", with_entry=True)
    env = {**base_env(tmp_path), "LICENSES_AUTOMIC_EXPIRES": "2027-03-01"}
    settings = load_settings(env)  # kein ConfigError
    with make_client(settings) as client:
        assert login(client).status_code == 303
        page = client.get("/licenses/credentials").text
        assert "Token der Automic-Anbindung" in page
        assert "01.03.2027" in page
        assert "Token läuft ab am" not in client.get("/admin/settings?app=licenses").text
    (item,) = LicenseRepository(database).credentials()
    assert item.source == "manual"
    assert raw_setting(database) is None


def test_license_dates_as_german_and_iso(app_client) -> None:
    client, settings = app_client
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    base = {
        "csrf_token": token,
        "product": "Editor Pro",
        "vendor": "",
        "kind": "subscription",
        "purchased": "",
        "used": "",
        "contract": "",
        "notice": "",
        "responsible": "",
        "team": "Betrieb",
        "note": "",
        "warn_days": "",
        "critical_days": "",
        "systems": "",
    }
    answer = client.post(
        "/licenses/licenses/new",
        data={**base, "starts_on": "1.2.2026", "ends_on": "2027-01-31"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    item = LicenseRepository(Database(settings.database_path)).licenses()[0]
    assert (item.starts_on, item.ends_on) == (date(2026, 2, 1), date(2027, 1, 31))
    page = client.get(f"/licenses/licenses/{item.id}").text
    assert 'value="01.02.2026"' in page
    assert 'value="31.01.2027"' in page
    assert 'type="date"' not in page
    bad = client.post(
        "/licenses/licenses/new", data={**base, "starts_on": "31.02.2026", "ends_on": ""}
    )
    assert bad.status_code == 400
    assert "Datum als TT.MM.JJJJ" in bad.text

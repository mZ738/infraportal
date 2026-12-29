"""Seit 3.41.1: Ablauf des PAT im Eintrag; Datum als TT.MM.JJJJ.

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

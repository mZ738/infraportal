"""Seit 3.41.0: Abruf der Quellen - AD-Konten und das PAT der Azure-DevOps-Anbindung.

Azure DevOps Server (on-premises): Für eine solche
Anbindung ruft das Portal nie eine Adresse des Cloud-Dienstes auf; es gilt der von Hand
eingetragene Ablauf.
"""

from __future__ import annotations

from datetime import UTC, date
from pathlib import Path

import pytest

from infraportal.db import Database
from infraportal.integrations.azuredevops.config import AzureDevOpsConfig
from infraportal.integrations.azuredevops.licensing import (
    STATE_AMBIGUOUS,
    STATE_DENIED,
    STATE_FOUND,
    STATE_UNSUPPORTED,
    organization,
    pat_expiry,
)
from infraportal.licenses.config import LicenseSettings
from infraportal.licenses.models import CredentialInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.licenses.sync import PAT_NAME, LicenseSync

from .fake import DOMAIN, NOW, FakeAzdo, FakeDirectory, account, days

PAT = "p" * 52
CLOUD = AzureDevOpsConfig(url="https://dev.azure.com/beispiel-org", pat=PAT)
ONPREM = AzureDevOpsConfig(url="https://devops.firma.example/Sammlung", pat=PAT)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def sync_for(database: Database, **kwargs) -> LicenseSync:
    settings = kwargs.pop("settings", LicenseSettings())
    return LicenseSync(database, settings, timezone=UTC, **kwargs)


def test_organization_only_for_the_cloud_service() -> None:
    assert organization("https://dev.azure.com/beispiel-org") == "beispiel-org"
    assert organization("https://dev.azure.com/beispiel-org/Projekt") == "beispiel-org"
    assert organization("https://beispiel.visualstudio.com") == "beispiel"
    assert organization("https://devops.firma.example/Sammlung") is None
    assert organization("http://dev.azure.com/beispiel-org") is None


def test_pat_from_the_cloud_api() -> None:
    fake = FakeAzdo()
    result = pat_expiry(CLOUD, transport=fake)
    assert result.state == STATE_FOUND
    assert result.valid_to.date() == date(2027, 1, 20)
    url, headers = fake.calls[0]
    assert url.startswith("https://vssps.dev.azure.com/beispiel-org/_apis/tokens/pats?")
    assert headers["Authorization"].startswith("Basic ")
    assert PAT not in url


def test_on_premises_never_calls_the_cloud() -> None:
    fake = FakeAzdo()
    result = pat_expiry(ONPREM, transport=fake)
    assert result.state == STATE_UNSUPPORTED
    assert "on-premises" in result.message
    assert fake.calls == []


@pytest.mark.parametrize("status", [401, 403])
def test_refused_pat_is_a_hint(status: int) -> None:
    result = pat_expiry(CLOUD, transport=FakeAzdo(status=status))
    assert result.state == STATE_DENIED
    assert f"HTTP {status}" in result.message
    assert PAT not in result.message


def test_several_tokens_are_not_guessed() -> None:
    tokens = [
        {"displayName": "a", "validTo": "2027-01-20T10:00:00Z"},
        {"displayName": "b", "validTo": "2027-03-01T10:00:00Z"},
    ]
    result = pat_expiry(CLOUD, transport=FakeAzdo(tokens=tokens))
    assert result.state == STATE_AMBIGUOUS
    assert result.valid_to is None


def pat_entry(database: Database):
    found = [c for c in LicenseRepository(database).credentials() if c.name == PAT_NAME]
    assert len(found) == 1
    return found[0]


def test_sync_takes_the_cloud_expiry(database: Database) -> None:
    sync = sync_for(database, azure_devops=CLOUD, transport=FakeAzdo())
    ok, _ = sync.run(NOW)
    assert ok
    entry = pat_entry(database)
    assert entry.expires_on == date(2027, 1, 20)
    assert entry.source == "azdo"
    assert "API" in entry.detail


def test_sync_on_premises_uses_the_manual_date_without_a_call(database: Database) -> None:
    fake = FakeAzdo()
    settings = LicenseSettings(azdo_pat_expires=date(2027, 2, 1))
    ok, summary = sync_for(database, settings=settings, azure_devops=ONPREM, transport=fake).run(
        NOW
    )
    assert ok
    assert fake.calls == []
    entry = pat_entry(database)
    assert entry.expires_on == date(2027, 2, 1)
    assert "von Hand" in entry.detail
    assert "on-premises" in summary


def test_sync_on_premises_without_date_says_so(database: Database) -> None:
    sync_for(database, azure_devops=ONPREM, transport=FakeAzdo()).run(NOW)
    entry = pat_entry(database)
    assert entry.expires_on is None
    assert entry.detail.startswith("Ablauf unbekannt")


def test_refused_cloud_falls_back_to_the_manual_date(database: Database) -> None:
    settings = LicenseSettings(azdo_pat_expires=date(2027, 2, 1))
    ok, _ = sync_for(
        database, settings=settings, azure_devops=CLOUD, transport=FakeAzdo(status=401)
    ).run(NOW)
    assert ok  # eine Ablehnung ist kein gescheiterter Abruf
    assert pat_entry(database).expires_on == date(2027, 2, 1)


def test_ad_sync_keeps_manual_fields_and_marks_missing(database: Database) -> None:
    directory = FakeDirectory()
    directory.add(account("svc_a", password_expires=days(20)))
    directory.add(account("svc_b", password_expires=days(30)))
    settings = LicenseSettings(ad_ous=((DOMAIN, ("Dienste", "Konten")),))
    sync = sync_for(database, settings=settings, searchers=directory.open)
    ok, summary = sync.run(NOW)
    assert ok, summary
    repository = LicenseRepository(database)
    first = {c.name: c for c in repository.credentials()}
    assert first["svc_a"].expires_on == days(20).date()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO systems (name, first_report_at, last_report_at)"
            " VALUES ('app01', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
        )
    server = repository.systems()[0].id
    repository.save_credential(
        CredentialInput(
            name="ignoriert",
            owner="Team Betrieb",
            note="läuft auf app01",
            warn_days=30,
            critical_days=7,
            system_ids=(server,),
        ),
        first["svc_a"].id,
    )
    # Nächster Abruf: svc_a hat ein neues Datum, svc_b ist weg.
    del directory.objects[next(k for k in directory.objects if k.startswith("cn=svc_b"))]
    directory.objects[next(k for k in directory.objects if k.startswith("cn=svc_a"))][
        "msds-userpasswordexpirytimecomputed"
    ] = [account("x", password_expires=days(60))[1]["msds-userpasswordexpirytimecomputed"][0]]
    ok, summary = sync.run(NOW)
    assert ok
    assert "1 nicht mehr gefunden" in summary
    after = {c.name: c for c in repository.credentials()}
    assert after["svc_a"].name == "svc_a"
    assert after["svc_a"].expires_on == days(60).date()
    assert after["svc_a"].owner == "Team Betrieb"
    assert after["svc_a"].note == "läuft auf app01"
    assert (after["svc_a"].warn_days, after["svc_a"].critical_days) == (30, 7)
    assert [ref.name for ref in after["svc_a"].systems] == ["app01"]
    assert after["svc_b"].missing


def test_failed_ad_keeps_the_state_and_counts(database: Database) -> None:
    directory = FakeDirectory()
    directory.add(account("svc_a", password_expires=days(20)))
    settings = LicenseSettings(ad_ous=((DOMAIN, ("Dienste", "Konten")),))
    sync = sync_for(database, settings=settings, searchers=directory.open)
    assert sync.run(NOW)[0]
    directory.fail = True
    for _ in range(3):
        ok, summary = sync.run(NOW)
        assert not ok
        assert "nicht erreichbar" in summary
    repository = LicenseRepository(database)
    assert repository.failures_in_a_row()["ad"] == 3
    assert not repository.credentials()[0].missing


def test_without_any_source_nothing_runs(database: Database) -> None:
    sync = sync_for(database)
    assert not sync.configured
    assert not sync.due(NOW)
    assert sync.run(NOW)[0] is False


def test_connection_accounts_run_without_any_selection(database: Database) -> None:
    directory = FakeDirectory()
    directory.add(account("svc_ldap", upn="svc_ldap@firma.example", password_expires=days(30)))
    sync = sync_for(
        database,
        searchers=directory.open,
        connections=(("AD-Zugang", "svc_ldap@firma.example"),),
        home_domains=(DOMAIN,),
    )
    assert sync.ad_ready
    ok, summary = sync.run(NOW)
    assert ok, summary
    entry = LicenseRepository(database).credentials()[0]
    assert entry.name == "svc_ldap"
    assert "Anbindung AD-Zugang" in entry.service
    # Ausgeschaltet: keine Konten der Anbindungen, also auch keine AD-Quelle.
    off = sync_for(
        database,
        settings=LicenseSettings(ad_connections=False),
        searchers=directory.open,
        connections=(("AD-Zugang", "svc_ldap@firma.example"),),
    )
    assert not off.ad_ready

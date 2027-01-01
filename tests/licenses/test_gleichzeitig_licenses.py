"""Gleichzeitiges Bearbeiten: Lizenzpools und Zugänge."""

from __future__ import annotations

import dataclasses
import sqlite3
from contextlib import closing
from datetime import date

from infraportal.db import Database
from infraportal.licenses.models import CredentialInput, LicenseInput, PoolInput
from infraportal.licenses.repository import LicenseRepository

from ..conftest import login
from ..formulare import conflicting_saves, page_form
from .test_ablauf_von_hand import ONPREM, app_client, entry, sync_of  # noqa: F401 - Fixture


def _repository(settings) -> LicenseRepository:
    return LicenseRepository(Database(settings.database_path))


def _count(settings, action: str) -> int:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = ?", (action,)
        ).fetchone()[0]


def test_pool_fields_and_members(app_client) -> None:  # noqa: F811
    client, settings = app_client
    repository = _repository(settings)
    a, b = (
        repository.save_license(LicenseInput(product=name, team="Betrieb"))
        for name in ("Editor", "Viewer")
    )
    pool = repository.save_pool(PoolInput(name="Kontingent", team="Betrieb", member_ids=(a,)))
    assert login(client).status_code == 303
    url = f"/licenses/pools/{pool}"
    form = page_form(client.get(url).text, "usage_warn_percent")
    theirs = {**form, "member": [str(b), str(a)]}
    assert client.post(url, data=theirs, follow_redirects=False).status_code == 303

    refused = client.post(url, data={**form, "note": "von mir"})
    assert refused.status_code == 409
    assert '<span class="stored-value">Editor, Viewer</span>' in refused.text
    for number in (a, b):
        assert f'name="member" value="{number}" checked' in refused.text
    assert repository.pool(pool).note == ""
    assert _count(settings, "Lizenzpool ändern") == 1

    again = {**page_form(refused.text, "usage_warn_percent"), "member": [str(a), str(b)]}
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    stored = repository.pool(pool)
    assert (stored.note, set(stored.member_ids)) == ("von mir", {a, b})


def test_credential(app_client) -> None:  # noqa: F811
    client, settings = app_client
    number = _repository(settings).save_credential(
        CredentialInput(name="Token A", kind="token", team="Betrieb")
    )
    assert login(client).status_code == 303
    url = f"/licenses/credentials/{number}"
    page = conflicting_saves(client, url, ("expires_on", "31.03.2027"), ("owner", "Team Netz"))
    assert _count(settings, "Zugang ändern") == 1
    again = page_form(page, "owner")
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    stored = _repository(settings).credential(number)
    assert (stored.owner, stored.expires_on) == ("Team Netz", date(2027, 3, 31))


def test_credential_from_a_source(app_client) -> None:  # noqa: F811
    client, settings = app_client
    sync = sync_of(client)
    sync.azure_devops = ONPREM
    number = entry(settings, "azdo", "pat", "PAT der Azure-DevOps-Anbindung")
    assert login(client).status_code == 303
    url = f"/licenses/credentials/{number}"
    first = {**page_form(client.get(url).text, "owner"), "team": "Betrieb"}
    assert "kind" not in first
    saved = client.post(url, data={**first, "expires_on": "31.03.2027"}, follow_redirects=False)
    assert saved.status_code == 303
    # Der Ablauf gehört zum Formular, solange man ihn hier pflegt ...
    refused = client.post(url, data={**first, "note": "von mir"})
    assert refused.status_code == 409
    assert "31.03.2027" in refused.text
    assert 'value="token" selected' in refused.text
    assert sync.settings.azdo_pat_expires == date(2027, 3, 31)
    # ... und nicht mehr, sobald ihn die Quelle liefert: Dann ist er gesperrt.
    sync.settings = dataclasses.replace(sync.settings, azdo_lookup=True)
    sync.azure_devops = dataclasses.replace(ONPREM, url="https://dev.azure.com/beispiel")
    second = page_form(client.get(url).text, "owner")
    _repository(settings).set_expiry(number, date(2028, 1, 1), "")
    answer = client.post(url, data={**second, "note": "von mir"}, follow_redirects=False)
    assert answer.status_code == 303
    stored = _repository(settings).credential(number)
    assert (stored.note, stored.expires_on) == ("von mir", date(2028, 1, 1))

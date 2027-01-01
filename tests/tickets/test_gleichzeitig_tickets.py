"""Gleichzeitiges Bearbeiten einer Formularvorlage."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER
from infraportal.tickets.formtemplates import TemplateInput

from ..formulare import conflicting_saves, page_form
from .test_formularvorlagen import store
from .test_tickets import as_user, azure, client, settings  # noqa: F401 - Fixtures


def test_both_changes_are_kept(client: TestClient, settings: Settings) -> None:  # noqa: F811
    number = store(settings).save(None, TemplateInput("Server", title="Alt"), actor="admin")
    as_user(client, settings, "erika", ROLE_USER)
    url = f"/tickets/templates/{number}"
    page = conflicting_saves(client, url, ("due_days", "14"), ("title", "Neu"))
    assert "Fällig in Tagen" in page
    assert store(settings).get(number).title == "Alt"
    with Database(settings.database_path).connect() as conn:
        changes = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'Formularvorlage ändern'"
        ).fetchone()[0]
    assert changes == 1
    again = page_form(page, "due_days")
    assert client.post(url, data=again, follow_redirects=False).status_code == 303
    stored = store(settings).get(number)
    assert (stored.title, stored.due_days) == ("Neu", 14)


def test_ticked_tenants_follow_the_stored_ones(client: TestClient, settings: Settings) -> None:  # noqa: F811
    number = store(settings).save(
        None, TemplateInput("Server", title="Alt", tenants=("Mandant A",)), actor="admin"
    )
    as_user(client, settings, "erika", ROLE_USER)
    url = f"/tickets/templates/{number}"
    form = page_form(client.get(url).text, "due_days")
    theirs = {**form, "tenants": ["Mandant B", "Mandant A"]}
    assert client.post(url, data=theirs, follow_redirects=False).status_code == 303
    refused = client.post(url, data={**form, "title": "Neu"})
    assert refused.status_code == 409
    for name in ("Mandant A", "Mandant B"):
        assert f'value="{name}" checked' in refused.text
    # Selbst geändert: Die eigene Auswahl bleibt, der gespeicherte Stand steht dabei.
    form.pop("tenants")
    own = client.post(url, data=form)
    assert own.status_code == 409
    assert 'value="Mandant A" checked' not in own.text
    assert '<span class="stored-value">Mandant A, Mandant B</span>' in own.text
    assert set(store(settings).get(number).tenants) == {"Mandant A", "Mandant B"}

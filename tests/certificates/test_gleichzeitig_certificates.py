"""Gleichzeitiges Bearbeiten der Angaben zu einem Zertifikat."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ..formulare import conflicting_saves, page_form
from .conftest import CertBundle, upload

URL = "/certificates/1/edit"


def stored(client: TestClient) -> dict[str, str]:
    return page_form(client.get(URL).text, "notes")


def test_second_save_is_refused_and_keeps_both_changes(
    logged_in: TestClient, bundle: CertBundle
) -> None:
    assert upload(logged_in, bundle.leaf_pem).status_code == 303
    # Ohne Haken fehlt das Feld im Formular, conflicting_saves fände es nicht.
    opened = stored(logged_in)
    saved = logged_in.post(URL, data={**opened, "external_dependency": "1"}, follow_redirects=False)
    assert saved.status_code == 303
    refused = logged_in.post(URL, data={**opened, "notes": "von mir"}, follow_redirects=False)
    assert refused.status_code == 409
    page = refused.text
    assert 'Externe Abhängigkeit</a>: <span class="stored-value">ja</span>' in page
    assert stored(logged_in)["notes"] == ""
    again = page_form(page, "notes")
    assert (again["external_dependency"], again["notes"]) == ("1", "von mir")
    assert logged_in.post(URL, data=again, follow_redirects=False).status_code == 303
    now = stored(logged_in)
    assert (now["external_dependency"], now["notes"]) == ("1", "von mir")
    database = logged_in.app.state.systems.state.repository.database  # type: ignore[attr-defined]
    with database.connect() as conn:
        found = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'Zertifikat ändern'"
        ).fetchone()
    assert found[0] == 2


def test_ticket_is_compared_too(logged_in: TestClient, bundle: CertBundle) -> None:
    upload(logged_in, bundle.leaf_pem)
    page = conflicting_saves(logged_in, URL, ("ticket_id", "4711"), ("ticket_id", "4712"))
    assert 'Ticket</a>, gespeichert ist: <span class="stored-value">4711</span>' in page
    assert page_form(page, "ticket_id")["ticket_id"] == "4712"
    assert stored(logged_in)["ticket_id"] == "4711"


def test_an_input_error_keeps_the_guard(logged_in: TestClient, bundle: CertBundle) -> None:
    upload(logged_in, bundle.leaf_pem)
    opened = stored(logged_in)
    logged_in.post(URL, data={**opened, "purpose": "Mail"})
    bad = logged_in.post(URL, data={**opened, "label": "x" * 300})
    assert bad.status_code == 400
    fixed = {**page_form(bad.text, "label"), "label": "kurz"}
    assert fixed["form_seen"] == opened["form_seen"]
    refused = logged_in.post(URL, data=fixed)
    assert refused.status_code == 409
    assert stored(logged_in)["purpose"] == "Mail"

"""Seitenaufbau: Angaben bearbeiten, Prüfdialog nach dem Hochladen, CSR-Vorlage.

Die Felder beider Zertifikatsformulare stehen in ``_metadata_fields.html`` an einer Stelle:
oben das, was das Inventar braucht, unter „Weitere Angaben“ Mandant, Ticket, externe
Abhängigkeit und Workflow. Der Bereich ist offen, sobald dort etwas eingetragen ist.
"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from infraportal.certificates.repository import METADATA_COLUMNS

from ..kern.test_formularaufbau import BAR, CLOSED, OPEN, check_layout, field_order
from .conftest import CertBundle, csrf_from, preview, upload

TOP = ("label", "team", "owner", "renewal", "system", "applications", "products", "purpose")
TOP += ("kind", "status", "notes")


def _detail_id(response) -> int:
    match = re.match(r"/certificates/(\d+)\?", response.headers["location"])
    assert match, response.headers.get("location")
    return int(match.group(1))


def test_edit_form_folds_the_rare_fields(logged_in: TestClient, bundle: CertBundle) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    page = logged_in.get(f"/certificates/{cert_id}/edit").text
    check_layout(page)
    assert CLOSED in page
    field_order(page, *TOP, "|", "tenants", "ticket_id", "external_dependency", "workflow")

    saved = logged_in.post(
        f"/certificates/{cert_id}/edit",
        data={
            **dict.fromkeys(METADATA_COLUMNS, ""),
            "csrf_token": csrf_from(page),
            "team": "Betrieb",
            "workflow": "Erst der Dienst, dann der Proxy.",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    # Mit einem Wert unter „Weitere Angaben“ ist der Bereich offen.
    assert OPEN in logged_in.get(f"/certificates/{cert_id}/edit").text


def test_edit_form_opens_the_rare_fields_on_an_error(
    logged_in: TestClient, bundle: CertBundle
) -> None:
    cert_id = _detail_id(upload(logged_in, bundle.leaf_pem))
    page = logged_in.get(f"/certificates/{cert_id}/edit").text
    answer = logged_in.post(
        f"/certificates/{cert_id}/edit",
        data={
            **dict.fromkeys(METADATA_COLUMNS, ""),
            "csrf_token": csrf_from(page),
            "team": "Betrieb",
            "ticket_id": "keine Zahl",
        },
    )
    assert answer.status_code == 400
    assert 'id="field-ticket_id-error"' in answer.text
    assert OPEN in answer.text


def test_review_dialog_shares_the_layout(logged_in: TestClient, bundle: CertBundle) -> None:
    location = preview(logged_in, bundle.leaf_pem).headers["location"]
    page = logged_in.get(location).text
    assert '<div class="form-grid">' in page
    assert CLOSED in page
    field_order(page, *TOP, "|", "tenants", "external_dependency", "workflow")
    # Das Ticket gibt es nur beim Bearbeiten.
    assert 'id="field-ticket_id"' not in page
    # Die Leiste steht außerhalb des Formulars (Abbrechen ist ein eigenes Formular) und trägt
    # den Knopf über form=.
    assert page.count(BAR) == 1
    bar = page[page.index(BAR) :]
    assert '<button type="submit" form="review-form" class="button primary">' in bar


def test_csr_form_folds_subject_and_template(logged_in: TestClient) -> None:
    page = logged_in.get("/csr").text
    check_layout(page)
    assert '<details class="form-more" id="weitere-angaben">' in page
    more = page.index('<details class="form-more"')
    for name in ("cn", "sans", "key", "usage"):
        assert page.index(f'id="csr-{name}"') < more, name
    for name in ("o", "ou", "l", "st", "c", "template"):
        assert page.index(f'id="csr-{name}"') > more, name
    # Ein Wert im Bereich öffnet ihn, auch bevor die Vorlage erstellt ist.
    assert OPEN in logged_in.get("/csr", params={"o": "Beispiel GmbH"}).text
    assert OPEN in logged_in.get("/csr", params={"exportable": "1"}).text

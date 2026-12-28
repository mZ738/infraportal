"""Seitenaufbau: Punkt anlegen und bearbeiten zweispaltig mit „Weitere Angaben“."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal.sappackages.repository import PackageRepository

from ..kern.test_formularaufbau import CLOSED, OPEN, check_layout, field_order
from .test_web import APP, fields, store  # noqa: F401  (store ist eine Fixture)

TOP = ("checklist", "system", "title", "status", "assignee", "due_on", "ticket", "description")


def test_form_folds_tenant_and_task(client: TestClient, store: PackageRepository) -> None:  # noqa: F811
    page = client.get(f"{APP}/new?list=hr").text
    check_layout(page)
    assert CLOSED in page
    field_order(page, *TOP, "|", "tenants", "task")


def test_rare_fields_open_with_a_value_or_an_error(
    client: TestClient,
    store: PackageRepository,  # noqa: F811
) -> None:
    wrong = client.post(f"{APP}/new", data=fields(client, f"{APP}/new", title="Import", task="999"))
    assert wrong.status_code == 400
    assert 'id="field-task-error"' in wrong.text
    assert OPEN in wrong.text

    made = client.post(
        f"{APP}/new",
        data=fields(client, f"{APP}/new", title="Import", tenants="100"),
        follow_redirects=False,
    )
    assert made.status_code == 303
    (item,) = store.items("hr", "P01")
    assert OPEN in client.get(f"{APP}/{item.id}").text

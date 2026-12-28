"""Seit 3.46.0: Sammelbearbeitung in der Übersicht der Zertifikate (Stufe 4)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from infraportal.config import Settings

from .conftest import PrefixedClient, Repository, csrf_from, make_bundle, upload


def seed(client: PrefixedClient) -> None:
    upload(client, make_bundle("alpha.firma.example", serial=31).leaf_pem, tenants="A")
    upload(client, make_bundle("beta.firma.example", serial=32).leaf_pem, applications="Q01")
    upload(client, make_bundle("gamma.firma.example", serial=33).leaf_pem, kind="Intern")


def ids(repository: Repository) -> dict[str, int]:
    return {cert.display_name: cert.id for cert in repository.list_certificates()}


def post(client: PrefixedClient, chosen, **data: str):
    form: dict[str, object] = {"csrf_token": csrf_from(client.get("/").text), **data}
    if chosen:
        form["id"] = [str(number) for number in chosen]
    return client.post("/bulk", data=form, follow_redirects=False)


def confirm(client: PrefixedClient, chosen, **data: str):
    preview = post(client, chosen, **data)
    assert preview.status_code == 200, preview.text[:2000]
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    return post(client, chosen, **data, step="apply", signature=signature)


def test_list_has_bar_and_checkboxes(logged_in: PrefixedClient) -> None:
    seed(logged_in)
    page = logged_in.get("/").text
    assert 'id="bulk"' in page
    assert 'data-select="rows"' in page
    assert "Statt der Haken alle 3 Einträge" in page
    assert "Treffer des Filters" not in page
    filtered = logged_in.get("/?q=a").text
    assert "Treffer des Filters" in filtered


def test_tenants_added_to_chosen(logged_in: PrefixedClient, repository: Repository) -> None:
    seed(logged_in)
    known = ids(repository)
    chosen = [known["alpha.firma.example"], known["beta.firma.example"]]
    done = confirm(logged_in, chosen, field="tenants", mode="add", value="B")
    assert done.headers["location"] == "/?msg=bulk_saved"
    tenants = {c.display_name: c.metadata.tenants for c in repository.list_certificates()}
    assert tenants == {
        "alpha.firma.example": "A, B",
        "beta.firma.example": "B",
        "gamma.firma.example": "",
    }


def test_all_hits_of_filter_and_audit(
    logged_in: PrefixedClient, repository: Repository, settings: Settings
) -> None:
    seed(logged_in)
    form = {"all": "1", "f_kind": "Intern", "field": "status", "value": "Geprüft"}
    done = confirm(logged_in, [], **form)
    assert done.headers["location"] == "/?kind=Intern&msg=bulk_saved"
    status = {c.display_name: c.metadata.status for c in repository.list_certificates()}
    assert status["gamma.firma.example"] == "Geprüft"
    assert status["alpha.firma.example"] == ""
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Zertifikate: Sammeländerung'"
        ).fetchall()
    assert audit == [("Status: Geprüft (1): gamma.firma.example",)]


def test_team_cannot_be_cleared_and_values_are_checked(logged_in: PrefixedClient) -> None:
    seed(logged_in)
    empty = post(logged_in, [], all="1", field="team", value="")
    assert empty.status_code == 400
    assert "lässt sich nicht leeren" in empty.text
    long = post(logged_in, [], all="1", field="tenants", mode="add", value="x" * 201)
    assert long.status_code == 400

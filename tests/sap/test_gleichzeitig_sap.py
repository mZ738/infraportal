"""Gleichzeitiges Bearbeiten in der Anwendung SAP."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ..formulare import conflicting_saves, page_form
from .test_sap import AUTH, as_admin, client, report, settings  # noqa: F401

PAGE = "/sap/systems/H01"


def test_system_form_refuses_and_takes_over(client: TestClient) -> None:  # noqa: F811
    client.post("/api/v1/sap/report", json=report(), headers=AUTH)
    as_admin(client)
    first = {**page_form(client.get(PAGE).text, "environment"), "team": "Team A"}
    assert client.post(f"{PAGE}/edit", data=first, follow_redirects=False).status_code == 303

    page = conflicting_saves(
        client,
        PAGE,
        ("environment", "Produktion"),
        ("description", "ERP"),
        post=f"{PAGE}/edit",
    )
    assert 'href="#angaben" data-tab-selected' in page
    again = page_form(page, "environment")
    assert (again["environment"], again["description"]) == ("Produktion", "ERP")
    stored = page_form(client.get(PAGE).text, "environment")
    assert (stored["environment"], stored["description"]) == ("Produktion", "")
    assert client.post(f"{PAGE}/edit", data=again, follow_redirects=False).status_code == 303
    stored = page_form(client.get(PAGE).text, "environment")
    assert (stored["environment"], stored["description"]) == ("Produktion", "ERP")


def test_input_error_keeps_the_protection(client: TestClient) -> None:  # noqa: F811
    client.post("/api/v1/sap/report", json=report(), headers=AUTH)
    as_admin(client)
    opened = page_form(client.get(PAGE).text, "environment")
    bad = client.post(f"{PAGE}/edit", data={**opened, "team": ""})
    assert bad.status_code == 400
    assert page_form(bad.text, "environment")["form_seen"] == opened["form_seen"]

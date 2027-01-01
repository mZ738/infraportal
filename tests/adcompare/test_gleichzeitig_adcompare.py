"""Gleichzeitiges Bearbeiten einer AD-Sollvorlage."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ..formulare import conflicting_saves, page_form
from .test_ad_sollvorlagen import add_target, portal, work_items  # noqa: F401 - Fixtures


def test_both_changes_are_kept(portal: TestClient) -> None:  # noqa: F811
    add_target(portal)
    url = "/adcompare/vorlagen/1"
    page = conflicting_saves(
        portal, url, ("groups", "team-11-a\r\nteam-11-b"), ("description", "von mir")
    )
    assert 'href="#target-groups"' in page
    stored = page_form(portal.get(url).text, "groups")
    assert (stored["groups"], stored["description"]) == ("team-11-a\nteam-11-b", "Benutzer")
    again = page_form(page, "groups")
    assert portal.post(url, data=again, follow_redirects=False).status_code == 303
    stored = page_form(portal.get(url).text, "groups")
    assert (stored["groups"], stored["description"]) == ("team-11-a\nteam-11-b", "von mir")


def test_an_input_error_keeps_the_state_of_the_first_visit(portal: TestClient) -> None:  # noqa: F811
    add_target(portal)
    url = "/adcompare/vorlagen/1"
    first = page_form(portal.get(url).text, "groups")
    wrong = portal.post(url, data={**first, "groups": " "})
    assert wrong.status_code == 400
    assert "Bitte mindestens eine Gruppe eintragen" in wrong.text
    assert page_form(wrong.text, "groups")["form_seen"] == first["form_seen"]

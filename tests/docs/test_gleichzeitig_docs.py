"""Gleichzeitiges Bearbeiten in der Dokumentation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.repository import DocRepository
from infraportal.docs.store import Store, StoreError
from infraportal.docs.workflow import CHANGE_ACCEPTED, WorkflowRepository
from infraportal.repository import Repository

from ..formulare import page_form
from .test_dokumente import DOC, PARTS, World, as_user
from .test_dokumente import world as world
from .test_pflege import always_sync as always_sync
from .test_pflege import plan, propose, with_approval

FOLDER = "/docs/view/Betrieb/Notfall"


def send(client: TestClient, url: str, form: dict[str, str]) -> str:
    done = client.post(url, data=form, follow_redirects=False)
    assert done.status_code == 303, done.status_code
    return done.headers["location"]


def test_tags_are_not_overwritten(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    url = f"/docs/tags/{plan(client, w).id}"
    opened = page_form(client.get(DOC).text, "tags")
    assert send(client, url, {**opened, "tags": "strom, usv"}).endswith("msg=tags")
    answer = send(client, url, {**opened, "tags": "notfall"})
    assert answer.endswith("msg=tags-changed")
    assert plan(client, w).tags == ("strom", "usv")
    page = client.get(answer).text
    assert "Nicht gespeichert: Die Schlagwörter wurden inzwischen geändert" in page
    again = page_form(page, "tags")
    assert again["tags"] == "strom, usv"
    again["tags"] += ", notfall"
    assert send(client, url, again).endswith("msg=tags")
    assert plan(client, w).tags == ("strom", "usv", "notfall")


def test_folder_settings_are_not_overwritten(world: tuple[TestClient, World]) -> None:
    client, w = world
    Repository(w.database).set_teams("anna", ("Betrieb",), restricted=False, leads=("Betrieb",))
    as_user(client, "anna")
    opened = page_form(client.get(FOLDER).text, "approval")
    url = "/docs/settings"
    assert send(client, url, {**opened, "approval": "1"}).endswith("msg=settings")
    answer = send(client, url, {**opened, "review_months": "6"})
    assert answer.endswith("msg=settings-changed")
    docs = DocRepository(w.database)
    own = docs.own_folder_settings(("Betrieb", "Notfall"))
    assert (own.approval, own.review_months) == (True, None)
    page = client.get(answer).text
    assert "Nicht gespeichert: Die Einstellungen des Ordners wurden inzwischen geändert" in page
    again = page_form(page, "approval")
    assert again["approval"] == "1"
    assert send(client, url, {**again, "review_months": "6"}).endswith("msg=settings")
    own = docs.own_folder_settings(("Betrieb", "Notfall"))
    assert (own.approval, own.review_months) == (True, 6)


def request_of_emil(client: TestClient, w: World) -> str:
    """Ein offener Antrag; angemeldet ist danach die Leitung."""
    with_approval(w)
    token = as_user(client, "emil")
    plan(client, w)
    propose(client, w, token, "# Wiederanlauf\n\nVorschlag\n")
    as_user(client, "anna")
    return f"/docs/change/{WorkflowRepository(w.database).open_changes()[0].id}"


def test_a_request_is_only_accepted_on_the_text_that_was_shown(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    url = request_of_emil(client, w)
    opened = page_form(client.get(url).text, "digest")
    w.store.save(PARTS, "# Wiederanlauf\n\nvon anna\n", "anna")
    refused = client.post(url, data={**opened, "action": "accept", "note": "passt"})
    assert refused.status_code == 409
    assert "Nicht angenommen: Das Dokument wurde geändert" in refused.text
    assert "von anna" in refused.text, "der Vergleich zeigt den neuen Stand"
    flow = WorkflowRepository(w.database)
    assert len(flow.open_changes()) == 1
    assert w.store.read(PARTS).text == "# Wiederanlauf\n\nvon anna\n"
    again = page_form(refused.text, "digest")
    assert again["note"] == "passt"
    assert send(client, url, {**again, "action": "accept"}).endswith("msg=accepted")
    assert w.store.read(PARTS).text == "# Wiederanlauf\n\nVorschlag\n"
    assert flow.open_changes() == []


def test_a_request_without_the_shown_state_is_refused(world: tuple[TestClient, World]) -> None:
    client, w = world
    url = request_of_emil(client, w)
    form = page_form(client.get(url).text, "digest")
    del form["digest"]
    assert client.post(url, data={**form, "action": "accept"}).status_code == 409
    assert len(WorkflowRepository(w.database).open_changes()) == 1


def test_a_request_stays_open_when_writing_fails(
    world: tuple[TestClient, World], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, w = world
    url = request_of_emil(client, w)
    form = {**page_form(client.get(url).text, "digest"), "action": "accept"}

    def fail(*_args: object, **_more: object) -> bool:
        raise StoreError("Das Dokument konnte nicht geschrieben werden (OSError).")

    flow = WorkflowRepository(w.database)
    with monkeypatch.context() as patched:
        patched.setattr(Store, "save", fail)
        refused = client.post(url, data=form)
    assert refused.status_code == 409
    assert "Nicht angenommen: Das Dokument konnte nicht geschrieben werden" in refused.text
    change = flow.open_changes()[0]
    assert send(client, url, form).endswith("msg=accepted")
    done = flow.change(change.id)
    assert done is not None
    assert done.status == CHANGE_ACCEPTED

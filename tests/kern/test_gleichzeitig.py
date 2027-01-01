"""Gleichzeitiges Bearbeiten: Kein Formular überschreibt still, was seit dem Öffnen dazukam."""

from __future__ import annotations

from pathlib import Path

import pytest

from infraportal import edits
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.repository import Repository, Session

from ..conftest import base_env, login, make_client
from ..formulare import conflicting_saves, page_form
from ..licenses.test_web import license_form

FIELDS = {
    "title": "Titel",
    "state": edits.Field("Status", {"o": "offen", "z": "zu"}),
    "text": "Text",
}


class Entry:
    def __init__(self, tmp_path: Path) -> None:
        self.database = Database(tmp_path / "portal.sqlite3")
        self.database.migrate()
        user = Repository(self.database).create_user("erika", "Ein-Passwort-2026!", "user")
        self.session = Session.__new__(Session)
        object.__setattr__(self.session, "user", user)
        self.stored = {"title": "alt", "state": "o", "text": "eins\nzwei"}

    def save(self, sent: dict[str, str], *, merge: bool = False) -> frozenset[str]:
        with edits.guard(
            self.database, "x/1", lambda: self.stored, sent, FIELDS, self.session, merge=merge
        ) as guarded:
            names = guarded.mine if merge else FIELDS
            self.stored = {**self.stored, **{name: sent[name] for name in names}}
        return guarded.mine


@pytest.fixture
def entry(tmp_path: Path) -> Entry:
    return Entry(tmp_path)


def test_unchanged_entry_is_saved_and_line_endings_do_not_count(entry: Entry) -> None:
    sent = {**edits.marked(entry.stored), "title": "neu", "text": "eins\r\nzwei"}
    assert entry.save(sent) == {"title"}
    assert entry.stored["title"] == "neu"


def test_a_field_changed_elsewhere_is_taken_over_and_the_next_save_keeps_it(entry: Entry) -> None:
    first, second = edits.marked(entry.stored), edits.marked(entry.stored)
    entry.save({**second, "state": "z"})
    with pytest.raises(edits.EditConflictError) as caught:
        entry.save({**first, "title": "meiner"})
    conflict = caught.value
    assert conflict.status_code == 409
    assert [(d.title, d.stored) for d in conflict.taken] == [("Status", "zu")]
    assert conflict.both == ()
    assert conflict.by == "erika"
    assert conflict.at is not None
    assert entry.stored["title"] == "alt"
    entry.save(conflict.values)
    assert entry.stored == {"title": "meiner", "state": "z", "text": "eins\nzwei"}


def test_a_field_changed_by_both_keeps_the_own_input_and_shows_the_stored(entry: Entry) -> None:
    first, second = edits.marked(entry.stored), edits.marked(entry.stored)
    entry.save({**second, "title": "ihrer"})
    with pytest.raises(edits.EditConflictError) as caught:
        entry.save({**first, "title": "meiner"})
    assert [d.stored for d in caught.value.both] == ["ihrer"]
    assert list(caught.value.errors) == ["title"]
    assert caught.value.values["title"] == "meiner"


def test_the_same_input_twice_is_no_conflict(entry: Entry) -> None:
    first, second = edits.marked(entry.stored), edits.marked(entry.stored)
    entry.save({**second, "title": "gleich"})
    entry.save({**first, "title": "gleich"})
    assert entry.stored["title"] == "gleich"


def test_a_change_on_another_way_names_nobody(entry: Entry) -> None:
    first = edits.marked(entry.stored)
    entry.save({**first, "title": "über das Formular"})
    entry.stored["state"] = "z"
    with pytest.raises(edits.EditConflictError) as caught:
        entry.save({**first, "text": "drei"})
    assert (caught.value.by, caught.value.at) == ("", None)


def test_merge_writes_only_own_fields_and_refuses_the_same_field(entry: Entry) -> None:
    first, second = edits.marked(entry.stored), edits.marked(entry.stored)
    assert entry.save({**second, "state": "z"}, merge=True) == {"state"}
    assert entry.save({**first, "title": "meiner"}, merge=True) == {"title"}
    assert entry.stored == {"title": "meiner", "state": "z", "text": "eins\nzwei"}
    with pytest.raises(edits.EditConflictError):
        entry.save({**first, "title": "noch einer"}, merge=True)


def test_license_form_refuses_and_takes_over(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        assert login(client).status_code == 303
        client.post("/licenses/licenses/new", data=license_form(client))
        page = conflicting_saves(
            client, "/licenses/licenses/1", ("contract", "V-999"), ("note", "von mir")
        )
        assert "Vertragsnummer" in page
        assert "V-999" in page
        again = page_form(page, "note")
        assert (again["contract"], again["note"]) == ("V-999", "von mir")
        assert (
            client.post("/licenses/licenses/1", data=again, follow_redirects=False).status_code
            == 303
        )
        stored = page_form(client.get("/licenses/licenses/1").text, "note")
        assert (stored["contract"], stored["note"]) == ("V-999", "von mir")

"""Erwähnungen mit „@“ in Kommentaren: Auflösung, Anzeige, Sofortnachricht und Vorschläge."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.db import utc_now
from infraportal.tasks.mentions import find, handles, resolve
from infraportal.tasks.models import Person
from infraportal.tasks.notify import KIND_MENTION, Message, Prefs, PrefsStore
from infraportal.web import apps as web_apps

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, give_receiver, let_admin_in


class Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[int, Message]] = []

    def __call__(self, user_id: int, message: Message) -> bool:
        self.calls.append((user_id, message))
        return True


@pytest.fixture
def portal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, World, Sent]]:
    sent = Sent()
    monkeypatch.setattr(web_apps, "task_sender", lambda *_: sent)
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        world = build_world(settings)
        let_admin_in(world)
        name_as(world, "anna", "Anna Beispiel")
        name_as(world, "bert", "Bert Muster")
        for name in ("anna", "bert", "carla"):
            give_receiver(world, name)
        yield client, world, sent


def name_as(world: World, username: str, label: str) -> None:
    with world.database.transaction() as conn:
        conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (label, world.ids[username]))


def comment(client: TestClient, token: str, task_id: int, text: str) -> str:
    answer = client.post(
        f"/tasks/{task_id}/comments",
        data={"csrf_token": token, "text": text},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text[:300]
    return str(answer.headers["location"]).partition("msg=")[2]


def person(number: int, username: str, label: str = "") -> Person:
    return Person(number, username, label, True, True, False, ("Betrieb",))


# --- Auflösung ------------------------------------------------------------------------------------

PEOPLE = [
    person(1, "anna", "Anna Beispiel"),
    person(2, "anna.b", "Anna"),
    person(3, "bert", "Bert Muster"),
    person(4, "bmuster", "Bert Muster"),
    person(5, "EXAMPLE\\dora", "Dörte Groß"),
    person(6, "emil"),
]


def named(text: str) -> list[tuple[str, int]]:
    return [(text[m.start : m.start + m.length], m.user_id) for m in find(text, PEOPLE)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("@Anna Beispiel bitte ansehen", [("@Anna Beispiel", 1)]),
        ("(@anna   beispiel)", [("@anna   beispiel", 1)]),
        # Benutzername vor gleichlautendem Anzeigenamen, und nie mitten in einem längeren Namen.
        ("@Anna, bitte", [("@Anna", 1)]),
        ("@anna.b.", [("@anna.b", 2)]),
        ("@annabell @anna-lena @anna.c", []),
        ("Danke @anna.", [("@anna", 1)]),
        # Zwei Personen heißen gleich: Der Anzeigename meint niemanden, der Benutzername schon.
        ("@Bert Muster", []),
        ("@bert, @bmuster", [("@bert", 3), ("@bmuster", 4)]),
        ("@DÖRTE GROß und @example\\DORA", [("@DÖRTE GROß", 5), ("@example\\DORA", 5)]),
        ("post@anna oder x@emil.example", []),
        ("@emil@example.org", []),
        ("@@emil", []),
        ("@emil\n@emil", [("@emil", 6), ("@emil", 6)]),
        ("@", []),
        ("@niemand", []),
    ],
)
def test_find(text: str, expected: list[tuple[str, int]]) -> None:
    assert named(text) == expected


def test_handles_are_unique_and_resolve_back() -> None:
    names = handles(PEOPLE)
    assert names == {
        1: "Anna Beispiel",
        2: "anna.b",
        3: "bert",
        4: "bmuster",
        5: "Dörte Groß",
        6: "emil",
    }
    for number, name in names.items():
        assert resolve(name, PEOPLE) == number
        assert [m.user_id for m in find(f"@{name} ", PEOPLE)] == [number]
    assert resolve("Bert Muster", PEOPLE) is None
    assert resolve("", PEOPLE) is None


# --- Oberfläche und Nachricht ---------------------------------------------------------------------


def test_mentioned_person_gets_one_message_without_the_text(portal) -> None:
    client, w, sent = portal
    task_id = add_task(w, "Zertifikat erneuern", due_on=date(2030, 1, 8), priority="hoch")
    token = as_user(client, "anna")
    text = "@Bert Muster und @bert: Kennwort liegt <b>bereit</b>, siehe #tasks/1"
    assert comment(client, token, task_id, text) == "comment_added"
    ((user_id, message),) = sent.calls
    assert (user_id, message.kind, message.owner) == (w.ids["bert"], KIND_MENTION, "bert")
    assert message.title == "In einem Kommentar erwähnt: Zertifikat erneuern"
    assert message.intro == "Anna Beispiel hat dich in einem Kommentar zu einer Aufgabe erwähnt."
    plain = message.text()
    assert "Fällig am 08.01.2030, Priorität hoch" in plain
    assert f"/tasks/{task_id}#kommentare" in plain or "#kommentare" not in plain
    assert "Kennwort" not in plain
    # Angezeigt wird der Anzeigename; der Rest bleibt maskiert, der Verweis ein Link.
    page = client.get(f"/tasks/{task_id}").text
    assert page.count('<span class="mention">@Bert Muster</span>') == 2
    assert "Kennwort liegt &lt;b&gt;bereit&lt;/b&gt;" in page
    assert '<a class="task-ref" href="/tasks/1"' in page
    # Ansehen und eine Umbenennung verschicken nichts; der neue Name erscheint.
    name_as(w, "bert", "Bert <Neu>")
    assert '<span class="mention">@Bert &lt;Neu&gt;</span>' in client.get(f"/tasks/{task_id}").text
    assert len(sent.calls) == 1
    with closing(sqlite3.connect(w.settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Aufgabe: kommentieren'"
        ).fetchall()
    assert audit == [(f"#{task_id}",)]


def test_nobody_mentions_himself_or_someone_who_cannot_see_the_task(portal) -> None:
    client, w, sent = portal
    task_id = add_task(w, "A")
    token = as_user(client, "anna")
    # carla gehört nicht zum Team, dora war nie angemeldet, emil ist gesperrt.
    assert comment(client, token, task_id, "@anna @carla @dora @emil") == "comment_added"
    assert sent.calls == []
    page = client.get(f"/tasks/{task_id}").text
    assert '<span class="mention">@Anna Beispiel</span> @carla @dora @emil' in page


def test_person_without_a_target_is_reported(portal) -> None:
    client, w, sent = portal
    task_id = add_task(w, "A")
    token = as_user(client, "anna")
    assert comment(client, token, task_id, "@admin @bert") == "comment_silent"
    assert [uid for uid, _ in sent.calls] == [w.ids["bert"]]
    page = client.get(f"/tasks/{task_id}?msg=comment_silent").text
    assert "Mindestens eine erwähnte Person erhält keine Benachrichtigung." in page
    # Der Schalter „Sofort“ gilt auch hier.
    PrefsStore(w.database).set(w.ids["bert"], Prefs(assign=False))
    assert comment(client, token, task_id, "@bert") == "comment_silent"
    assert len(sent.calls) == 1


def test_viewer_who_works_on_the_task_may_mention(portal) -> None:
    client, w, sent = portal
    task_id = add_task(w, "A", assignee_id=w.ids["bert"])
    token = as_user(client, "bert")
    assert comment(client, token, task_id, "@Anna Beispiel fertig") == "comment_added"
    assert [uid for uid, _ in sent.calls] == [w.ids["anna"]]


def test_failed_delivery_keeps_the_comment(portal, monkeypatch: pytest.MonkeyPatch) -> None:
    client, w, sent = portal

    def broken(self: Sent, user_id: int, message: Message) -> bool:
        raise RuntimeError("Gegenstelle weg")

    monkeypatch.setattr(Sent, "__call__", broken)
    task_id = add_task(w, "A")
    assert comment(client, as_user(client, "anna"), task_id, "@bert") == "comment_added"
    assert len(w.tasks.comments(task_id)) == 1
    assert sent.calls == []


def test_suggestions_in_the_page(portal) -> None:
    client, w, _ = portal
    task_id = add_task(w, "A", assignee_id=w.ids["anna"])
    as_user(client, "anna")
    page = client.get(f"/tasks/{task_id}").text
    assert 'required data-mentions="mention-people"' in page
    assert (
        '<li data-token="Bert Muster" data-name="Bert Muster" data-detail="">'
        '<span class="mono">@Bert Muster</span>' in page
    )
    assert (
        'data-token="admin" data-name="admin" data-detail="erhält keine Benachrichtigung"' in page
    )
    # Man selbst und nicht wählbare Personen stehen nicht zur Wahl.
    for name in ("Anna Beispiel", "carla", "dora", "emil"):
        assert f'data-token="{name}"' not in page
    assert "/-/static/refs.js" in page
    # Wer nur liest, sieht keine Auswahl.
    as_user(client, "bert")
    assert 'id="mention-people"' not in client.get(f"/tasks/{task_id}").text


# --- Datenbank ------------------------------------------------------------------------------------


def test_mentions_follow_comment_user_and_team(portal) -> None:
    _, w, _ = portal
    ids = {team: add_task(w, team, team=team) for team in ("Betrieb", "Netz")}
    people = [p for p in w.tasks.people("tasks") if p.username == "anna"]
    for task_id in ids.values():
        w.tasks.add_comment(
            task_id, author_id=w.ids["admin"], author_name="admin", text="@anna",
            now=utc_now(), mentions=find("@anna", people),
        )  # fmt: skip

    def count() -> int:
        with w.database.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM task_comment_mentions").fetchone()[0]

    assert count() == 2
    token = teamscope.activate(("Netz",))
    try:
        assert count() == 1
    finally:
        teamscope.reset(token)
    (first,) = w.tasks.comments(ids["Betrieb"])
    w.tasks.delete_comment(ids["Betrieb"], first.id)
    assert count() == 1
    with w.database.transaction() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (w.ids["anna"],))
    assert count() == 0
    assert [c.text for c in w.tasks.comments(ids["Netz"])] == ["@anna"]

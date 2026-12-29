"""Kein eingeschaltetes Standardziel: Jede Seite der Anwendung
Aufgaben trägt den Hinweis, aus dem ``static/gate.js`` ein Pop-up macht, das sich nicht
schließen lässt. Die beiden anderen Fälle (Monitoring aus, beide Schalter aus) bleiben Hinweise."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import infraportal.tasks
from infraportal.config import load_settings
from infraportal.tasks.notify import Prefs, PrefsStore

from ..conftest import base_env, make_client
from .helpers import World, add_task, as_user, build_world, give_receiver

PACKAGE = Path(infraportal.tasks.__file__).parent
GATE = 'id="ziel-fehlt"'
SCRIPT = "/-/static/gate.js"
SHARED = Path(infraportal.__file__).parent
SETUP = '<a class="button primary" href="/account/notifications#ziele" data-target-gate-first>'
HOME = '<a class="button" href="/">Zur Startseite</a>'
SILENCED = "weil du Tagesübersicht und Sofortnachricht unter Mein Konto abgeschaltet hast"
OFF = "Benachrichtigungen aus: Anwendung Monitoring ist abgeschaltet"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[TestClient, World]]:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, build_world(settings)


def pages(w: World) -> list[str]:
    """Jede Art von Seite der Anwendung, auch Bestätigungs- und Fehlerseiten."""
    task = add_task(w, "Zertifikat erneuern", assignee_id=w.ids["anna"])
    return [
        "/tasks/",
        "/tasks/?view=kanban",
        "/tasks/board",
        "/tasks/board?view=kanban",
        "/tasks/timeline",
        "/tasks/calendar",
        "/tasks/load?team=Betrieb",
        "/tasks/archive",
        "/tasks/templates",
        "/tasks/templates/tasks/new",
        "/tasks/templates/checklists/new",
        "/tasks/new",
        f"/tasks/{task}",
        f"/tasks/{task}/edit",
        f"/tasks/{task}/delete",
        f"/tasks/{task}/template",
        f"/tasks/{task}/checklist/template",
        "/tasks/999999",  # Fehlerseite 404
        "/tasks/gibt/es/nicht",  # Fehlerseite ohne passende Route
    ]


def test_every_page_carries_the_gate_without_a_default_target(world) -> None:
    client, w = world
    as_user(client, "anna")
    seen = set()
    for path in pages(w):
        answer = client.get(path)
        seen.add(answer.status_code)
        page = answer.text
        assert page.count(GATE) == 1, path
        assert page.count("data-target-gate>") == 1, path
        assert SETUP in page, path
        assert HOME in page, path
        assert "Du erhältst keine Benachrichtigung zu deinen Aufgaben" in page, path
        assert re.search(rf'<script src="{SCRIPT}(\?v=[0-9a-f]+)?" defer></script>', page), path
        # Oben auf der Seite, vor dem Inhalt; den <dialog> legt erst das Skript an.
        assert page.index(GATE) < page.index("<h1"), path
        assert "<dialog" not in page, path
        # Content-Security-Policy: kein Inline-Skript, kein Inline-Style.
        assert not re.search(r"<script(?![^>]*\bsrc=)", page), path
        assert " style=" not in page, path
        assert " onclick=" not in page, path
    assert seen == {200, 403, 404}  # 403: Auslastung ohne Leitung, auch das ist eine Seite


def test_read_only_role_gets_the_gate_too(world) -> None:
    client, _ = world
    as_user(client, "bert")
    for path in ("/tasks/", "/tasks/board", "/tasks/999999"):
        page = client.get(path).text
        assert GATE in page, path
        assert SETUP in page, path
        assert HOME in page, path


def test_no_gate_with_an_enabled_default_target(world) -> None:
    client, w = world
    give_receiver(w, "anna")
    as_user(client, "anna")
    for path in pages(w):
        page = client.get(path).text
        assert GATE not in page, path
        assert "gate.js" not in page, path
        assert "Du erhältst keine Benachrichtigung" not in page, path
    # Ein abgeschaltetes Ziel zählt nicht.
    with w.database.transaction() as conn:
        conn.execute("UPDATE user_receivers SET enabled = 0")
    assert GATE in client.get("/tasks/board").text


def test_both_switches_off_stays_a_notice_on_my_tasks_only(world) -> None:
    client, w = world
    give_receiver(w, "anna")
    PrefsStore(w.database).set(w.ids["anna"], Prefs(daily=False, assign=False))
    as_user(client, "anna")
    mine = client.get("/tasks/").text
    assert SILENCED in mine
    assert 'href="/account/notifications#aufgaben"' in mine
    for path in pages(w):
        page = client.get(path).text
        assert GATE not in page, path
        assert "gate.js" not in page, path
        assert (SILENCED in page) == (path in ("/tasks/", "/tasks/?view=kanban")), path


def test_monitoring_off_stays_a_notice_without_gate(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "APPS_DISABLED": "monitoring"})
    with make_client(settings) as client:
        w = build_world(settings)
        as_user(client, "anna")
        for path in pages(w):
            page = client.get(path).text
            assert GATE not in page, path
            assert "gate.js" not in page, path
            assert (OFF in page) == (
                path.startswith(("/tasks/?", "/tasks/board")) or path == "/tasks/"
            ), path


def test_gate_is_included_once_in_the_base_template() -> None:
    templates = PACKAGE / "templates"
    base = (templates / "base.html").read_text(encoding="utf-8")
    assert '{% block app_notice %}{% include "_target_gate.html" %}{% endblock %}' in base
    for path in sorted(templates.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        if path.name == "base.html":
            continue
        assert 'include "_target_gate.html"' not in text, path.name
        if path.name.startswith("_"):
            continue
        assert text.startswith('{% extends "base.html" %}'), path.name
        assert "block app_notice" not in text, path.name
        assert "gate.js" not in text, path.name


def test_script_opens_a_modal_dialog_that_cannot_be_dismissed(world) -> None:
    client, _ = world
    as_user(client, "anna")
    answer = client.get(SCRIPT)
    assert answer.status_code == 200
    assert "javascript" in answer.headers["content-type"]
    script = (SHARED / "static" / "gate.js").read_text(encoding="utf-8")
    assert answer.text.replace("\r\n", "\n") == script.replace("\r\n", "\n")
    code = "\n".join(line for line in script.splitlines() if not line.strip().startswith("//"))
    assert 'document.createElement("dialog")' in code
    assert "showModal()" in code
    # Esc (Ereignis cancel) schließt nicht, und ein Schließen durch den Browser öffnet wieder.
    assert re.search(
        r'addEventListener\("cancel", function \(event\) \{\s*event\.preventDefault', code
    )
    assert 'addEventListener("close", open)' in code
    # Kein Weg hinaus außer den beiden Links: kein Schließen-Knopf, kein Klick daneben.
    assert ".close(" not in code
    assert '"click"' not in code
    assert "[data-target-gate-first]" in code
    assert ".focus()" in code
    assert "innerHTML" not in code
    assert "eval(" not in code


def test_dialog_is_styled_for_narrow_screens_and_focus() -> None:
    css = (SHARED / "static" / "base.css").read_text(encoding="utf-8")
    assert "dialog.target-gate-dialog::backdrop" in css
    assert "width: min(34rem, calc(100% - 24px))" in css
    assert ".target-gate-dialog a:focus-visible" in css
    assert ".target-gate-actions { display: flex; flex-wrap: wrap;" in css

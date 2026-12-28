"""Makros, die mehrere Anwendungen teilen: Bestätigung „Löschen“ und Hilfe zu #-Verweisen.

Bis 4.11.0 trug jede der sechs Seiten ``confirm_delete.html`` ihr eigenes Formular; das der
Lizenzen wich ab (Knopf „Löschen“ ohne ``solid``). ``ref_help`` gab es dreimal: in
``templates/_refs.html`` und als Kopie in Aufgaben und Dokumentation.
"""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

import infraportal

PACKAGE = Path(infraportal.__file__).parent
SHARED = PACKAGE / "templates"
TARGETS = [("systems", "Server", "Server / Systeme"), ("tasks", "Aufgabe", "Aufgaben")]


def render(source: str, **context: object) -> str:
    env = Environment(loader=FileSystemLoader(SHARED), autoescape=True)
    return env.from_string(source).render(**context)


def test_every_delete_page_uses_the_shared_form() -> None:
    pages = sorted(PACKAGE.glob("*/templates/confirm_delete.html"))
    assert len(pages) == 6
    for page in pages:
        text = page.read_text(encoding="utf-8")
        assert '{% from "_confirm.html" import delete_actions with context %}' in text, page
        assert text.count("{{ delete_actions(") == 1, page
        assert "<form" not in text, page
        assert "<button" not in text, page


def test_the_shared_delete_form() -> None:
    html = render(
        '{% from "_confirm.html" import delete_actions with context %}'
        '{{ delete_actions("/app/1/delete", "/app/1?a=1&b=2") }}',
        csrf_token="tok<en",
    )
    assert html == (
        '<form method="post" action="/app/1/delete" class="actions">\n'
        '    <input type="hidden" name="csrf_token" value="tok&lt;en">\n'
        '    <button type="submit" class="button danger solid">Endgültig löschen</button>\n'
        '    <a class="button" href="/app/1?a=1&amp;b=2">Abbrechen</a>\n'
        "  </form>"
    )


def test_ref_help_exists_once() -> None:
    found = [
        path.relative_to(PACKAGE).as_posix()
        for path in sorted(PACKAGE.rglob("*.html"))
        if "macro ref_help" in path.read_text(encoding="utf-8")
    ]
    assert found == ["templates/_refs.html"]


def test_ref_help_takes_the_list_of_the_page_or_asks_the_portal() -> None:
    """Aufgaben und Dokumentation geben ihre Liste mit; dort heißt sie im Kontext ``ref_targets``
    wie sonst die Funktion des Portals. Beide Wege ergeben dasselbe HTML."""
    macro = '{% from "_refs.html" import ref_help with context %}'
    own = render(macro + "{{ ref_help(ref_targets) }}", ref_targets=TARGETS)
    asked = render(
        macro + "{{ ref_help() }}", ref_targets=lambda request: TARGETS, request=object()
    )
    assert own == asked
    assert own.count("<li data-prefix=") == 2
    assert 'data-prefix="systems" data-label="Server" data-app="Server / Systeme"' in own
    assert render(macro + "{{ ref_help(ref_targets) }}", ref_targets=[]) == ""

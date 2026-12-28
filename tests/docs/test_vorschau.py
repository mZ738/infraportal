"""Seit 3.52.0 (Stufe C): Hinweisboxen im Markdown und Vorschau beim Bearbeiten."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from infraportal.docs.markdown import render

from .test_dokumente import EDIT, PARTS, PLAN, World, as_user
from .test_dokumente import world as world


def html(text: str) -> str:
    return str(render(text).html).replace("\n", "")


def test_a_quote_with_a_marker_becomes_a_box() -> None:
    out = html("> [!WARNUNG]\n> Erst die USV prüfen.\n")
    assert '<div class="callout callout-warning" role="note">' in out
    assert '<p class="callout-title">Warnung</p>' in out
    assert "<p>Erst die USV prüfen.</p>" in out
    assert "blockquote" not in out


def test_the_marker_works_in_german_and_as_on_github_whatever_the_case() -> None:
    assert "callout-note" in html("> [!hinweis]\n> a")
    assert "callout-note" in html("> [!NOTE]\n> a")
    assert "callout-tip" in html("> [!Tipp]\n> a")
    assert "callout-important" in html("> [!WICHTIG]\n> a")
    assert "callout-caution" in html("> [!ACHTUNG]\n> a")


def test_a_box_can_carry_its_own_title_and_it_is_escaped() -> None:
    out = html("> [!TIPP] Schneller mit <b>Strg</b>\n> Text")
    assert '<p class="callout-title">Schneller mit &lt;b&gt;Strg&lt;/b&gt;</p>' in out


def test_an_unknown_marker_stays_a_quote() -> None:
    out = html("> [!UNSINN]\n> Text")
    assert "<blockquote>" in out
    assert "callout" not in out


def test_a_plain_quote_stays_a_quote() -> None:
    assert html("> nur ein Zitat") == "<blockquote><p>nur ein Zitat</p></blockquote>"


def test_the_edit_form_carries_a_toolbar_that_waits_for_its_script(
    world: tuple[TestClient, World],
) -> None:
    client, _w = world
    as_user(client, "anna")
    page = client.get(EDIT).text
    assert 'role="toolbar" aria-label="Text formatieren" aria-controls="field-text"' in page
    # Ohne JavaScript bleibt die Leiste verborgen; keine toten Knöpfe.
    assert "data-md-toolbar hidden>" in page
    for action in ("bold", "italic", "strike", "h1", "h2", "h3", "list", "numbered", "check"):
        assert f'data-md="{action}"' in page
    for action in ("link", "code", "table", "note"):
        assert f'data-md="{action}"' in page
    # 13 für den Text, seit 3.61.0 fünf weitere für Tabellen im formatierten Editor.
    assert page.count('type="button" class="button" data-md=') == 18
    script = client.get("/docs/static/editor.js")
    assert script.status_code == 200
    assert "data-md-toolbar" in script.text
    assert "/docs/static/editor.js?v=" in page


def test_preview_shows_the_text_and_saves_nothing(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    before = w.store.read(PARTS)
    text = "# Neu\n\n> [!WICHTIG]\n> Noch nicht gespeichert.\n\n[Plan](Stromlaufplan.pdf)\n"
    answer = client.post(
        EDIT,
        data={
            "csrf_token": token,
            "text": text,
            "digest": before.digest,
            "comment": "Probe",
            "action": "preview",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 200
    page = answer.text
    assert "Vorschau" in page
    assert "noch nicht gespeichert" in page
    assert "callout-important" in page
    assert 'href="/docs/view/Betrieb/Notfall/Stromlaufplan.pdf"' in page
    assert 'value="Probe"' in page
    assert f'value="{before.digest}"' in page
    assert "Noch nicht gespeichert." in page
    assert w.store.read(PARTS).text == PLAN
    assert w.store.versions(PARTS) == []


def test_reader_gets_no_preview(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "bert")
    answer = client.post(
        EDIT,
        data={
            "csrf_token": token,
            "text": "x",
            "digest": w.store.read(PARTS).digest,
            "action": "preview",
        },
        follow_redirects=False,
    )
    assert answer.status_code != 200


def test_the_edit_form_offers_the_formatted_editor(world: tuple[TestClient, World]) -> None:
    """Seit 3.61.0: Umschalter und Einhängepunkt warten auf ihr Skript; ohne JavaScript bleibt
    das Textfeld. Das Skript ist ein Modul und lädt nur Dateien des Portals."""
    client, _w = world
    as_user(client, "anna")
    page = client.get(EDIT).text
    assert "data-wysiwyg-switch hidden>" in page
    assert 'data-wysiwyg data-field="field-text"' in page
    assert '<textarea id="field-text" name="text"' in page
    assert '<script type="module" src="/docs/static/wysiwyg.js?v=' in page
    script = client.get("/docs/static/wysiwyg.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    # Seit 3.62.0: dieselbe Auswahl nach „#“ wie am Textfeld (refs.js stellt sie bereit).
    assert "window.PortalRefs.connect(" in script.text
    refs = client.get("/-/static/refs.js").text
    assert "window.PortalRefs = { connect:" in refs
    assert page.index("/-/static/refs.js") < page.index("/docs/static/wysiwyg.js")
    imports = re.findall(r'from "(\./vendor/[^"]+)"', script.text)
    assert len(imports) >= 12
    for path in imports:
        module = client.get("/docs/static/" + path[2:])
        assert module.status_code == 200, path
        # Module laden einander relativ; ein nackter Paketname ließe den Browser scheitern.
        assert not re.search(r"""from\s*['"][^./'"]""", module.text), path
    assert "http://" not in script.text
    assert "https://" not in script.text.replace("https://…", "")
    for sheet in re.findall(r'href="(/docs/static/vendor/[^"]+\.css)"', page):
        assert client.get(sheet).status_code == 200


def test_the_formatted_editor_saves_a_changed_first_block(
    world: tuple[TestClient, World],
) -> None:
    """Bis 4.2.0 griff das Skript bei geändertem erstem Block auf Block -1 zu, brach ab, und das
    Formular speicherte still den alten Text. Im Browser geprüft; hier steht nur die Sperre."""
    client, _w = world
    as_user(client, "anna")
    script = client.get("/docs/static/wysiwyg.js").text
    assert "let next = Math.max(0, before + 1);" in script
    # Scheitert das Zusammensetzen trotzdem, wird der ganze Text neu geschrieben.
    assert "field.value = write(view.state.doc)" in script

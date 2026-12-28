"""Lange Formulare, zweiter Teil: was sich an den Vorlagen selbst prüfen lässt.

Anlass: Die Prüfung aller Seiten fand dreizehn Formulare, deren Knopf zum
Speichern unter dem sichtbaren Bereich lag. Sie bekommen denselben Aufbau: Raster,
„Weitere Angaben“, wo es seltene Felder gibt, und die Speichern-Leiste. Das Verhalten im
Formular prüfen die Tests der Anwendungen (``test_formular_aufbau.py`` dort).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "infraportal"

FORMS = (
    "certificates/templates/edit.html",
    "certificates/templates/review.html",
    "certificates/templates/csr.html",
    "firewall/templates/rules_edit.html",
    "firewall/templates/net_form.html",
    "sappackages/templates/form.html",
    "software/templates/client_scan.html",
    "systems/templates/control.html",
    "systems/templates/dependencies_form.html",
    "templates/notification_receiver.html",
)
# Vorlagen mit „Weitere Angaben“: Dort stehen die Felder an einer Stelle in zwei Listen.
LISTED = (
    "certificates/templates/_metadata_fields.html",
    "certificates/templates/csr.html",
    "sappackages/templates/form.html",
)


def read(path: str) -> str:
    return (SRC / path).read_text(encoding="utf-8")


@pytest.mark.parametrize("path", FORMS)
def test_form_has_the_save_bar_and_no_narrow_card(path: str) -> None:
    text = read(path)
    assert text.count('class="actions form-bar"') == 1, path
    # Die alte Zeile mit Trennlinie und die schmale Karte sind abgelöst.
    assert 'class="form-actions"' not in text, path
    assert 'class="card narrow"' not in text, path
    assert "form-narrow" not in text, path


@pytest.mark.parametrize("path", LISTED)
def test_form_names_its_fields_in_one_place(path: str) -> None:
    text = read(path)
    top = re.findall(r"\{% set form_top = \[(.*?)\] %\}", text)
    rare = re.findall(r"\{% set form_rare = \[(.*?)\] %\}", text)
    assert len(top) == 1
    assert len(rare) == 1
    listed = re.findall(r'"([a-z_]+)"', top[0] + "," + rare[0])
    known = re.findall(r'\{%- (?:if|elif) name == "([a-z_]+)" %\}', text)
    assert sorted(listed) == sorted(known)
    assert len(set(listed)) == len(listed)
    assert re.search(r"more_open\(\w+, values, form_rare, form_filled, form_groups\)", text)


def test_hints_stand_above_the_field() -> None:
    """Steht etwas unter dem Feld, endet die Zelle nicht mit ihm, und die Zeile fluchtet nicht."""
    for path in (*FORMS, "certificates/templates/_metadata_fields.html"):
        text = read(path)
        form = text[text.find('class="form-grid"') :]
        assert not re.search(r"<(?:input|select|textarea)[^>]*>\s*<p class=\"hint", form), path
        assert not re.search(r"</(?:select|textarea)>\s*<p class=\"hint", form), path
        assert not re.search(r"</(?:select|textarea)>\s*\{\{ ref_help\(\) \}\}", form), path


def test_each_rule_has_its_own_rare_fields() -> None:
    row = read("firewall/templates/_rule_row.html")
    # Eine Kennung je Regel: „weitere-angaben“ allein gäbe es auf der Seite mehrfach.
    assert 'id="rule-" ~ row.index ~ "-weitere-angaben"' in row
    assert "more_open(row.error, row.values, rule_rare)" in row
    assert '{% set rule_rare = ["tenants", "ticket_reference", "form_url"] %}' in row
    more = row[row.index("{% call form_more(") : row.index("{% endcall %}")]
    for name in ("tenants", "ticket_reference", "form_url"):
        assert f'p ~ "{name}"' in more or f'name="{{{{ p }}}}{name}"' in more, name
    # Der Haken zum Gegenstück folgt im Quelltext direkt auf das Gegenstück.
    assert (
        row.index('name="{{ p }}peer"')
        < row.index("data-peer-unknown")
        < row.index('name="{{ p }}protocol"')
    )
    # Reihenfolge nur über den Quelltext; das Raster setzt Zeilen, kein order.
    css = read("firewall/static/style.css")
    block = css[css.index(".grid-rule-edit {") : css.index("input.peer-as-text")]
    assert "align-items: end" in block
    assert not re.search(r"(?<![\w-])order\s*:", block)
    # „Hin- und Rückweg“ übernimmt Werte in die nächste Zeile und klappt sie dort auf.
    script = read("firewall/static/rule-editor.js")
    assert 'target.querySelector("details.form-more")' in script
    assert "more.open = true" in script


def test_receiver_fields_fit_the_grid_and_the_stack() -> None:
    fields = read("templates/_notification_receiver_fields.html")
    # Die Haken gehen im Raster über die ganze Breite; außerhalb wirkt die Klasse nicht.
    assert fields.count('class="checkbox form-full"') == 2
    page = read("templates/notification_receiver.html")
    grid = page.index('<div class="form-grid">')
    assert page.index('{% include "_notification_receiver_fields.html" %}') > grid
    # Der lange Text am Haken „Wirklich löschen“ bricht um (390 px: vorher 9 px quer).
    assert '<label class="checkbox wrap"><span><input type="checkbox" name="confirm"' in page


def test_long_button_texts_carry_a_short_form_for_the_narrow_bar() -> None:
    """Bis 720 px bleibt die Speichern-Leiste einzeilig.

    Beim SCCM-Scan stand „Abbrechen“ unter dem langen Knopf; die Leiste war 112 px hoch und
    verdeckte „Server suchen“. Der volle Text bleibt der zugängliche Name.
    """
    macro = read("templates/_form.html")
    assert "{% macro bar_text(full, short) -%}" in macro
    assert (
        '<span class="bar-label">{{ full }}</span>'
        '<span class="bar-short" aria-hidden="true">{{ short }}</span>'
    ) in macro
    long_texts = {
        "software/templates/client_scan.html": (
            '{{ bar_text("Auf den gewählten Servern neu abfragen", "Neu abfragen") }}'
        ),
        "systems/templates/control.html": (
            '{{ bar_text("Server jetzt neu starten", "Neu starten") }}'
        ),
        "certificates/templates/review.html": '{{ bar_text("Ersetzen & speichern", "Ersetzen") }}',
        "docs/templates/care.html": '{{ bar_text("Gewählte zuordnen", "Zuordnen") }}',
    }
    for path, call in long_texts.items():
        text = read(path)
        assert call in text, path
        assert re.search(r'\{% from "_form.html" import [^%]*\bbar_text\b', text), path
    # Kein Formular schreibt die beiden Spannen von Hand.
    for template in SRC.rglob("templates/*.html"):
        if template.name != "_form.html":
            assert 'class="bar-short"' not in template.read_text(encoding="utf-8"), template.name


def test_top_bar_wraps_instead_of_widening_the_page() -> None:
    """Zwischen 601 und rund 790 px war die Kopfleiste breiter als das Fenster.

    Anwendungen und Konto standen ohne Umbruch nebeneinander; „Abmelden“ endete bei 777 px,
    und jede Seite rollte seitlich. Jetzt rückt das Konto in eine zweite Zeile.
    """
    css = read("static/base.css")
    bar = re.search(r"\n\.portalbar \{([^}]*)\}", css)
    assert bar is not None
    assert "flex-wrap: wrap;" in bar.group(1)
    assert "gap: 0 12px;" in bar.group(1)
    assert ".portalbar .portal-user { margin-left: auto; }" in css
    # Die Ursache ist behoben, nicht verdeckt.
    assert not re.search(r"(?:^|\n)(?:html|body)[^{\n]*\{[^}]*overflow-x:\s*hidden", css)

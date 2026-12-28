"""Seit 3.52.0: Markdown der Dokumentation mit markdown-it-py (CommonMark) statt der eigenen
Umsetzung des Prototyps. Was die Schicht darüber sichert: kein HTML aus dem Dokument, Links
nur auf Bekanntes, kein Inline-CSS."""

from __future__ import annotations

from urllib.parse import quote, unquote

from infraportal.docs.markdown import render
from infraportal.tasklinks import Ref, Resolved

KNOWN = {Ref("tasks", 3): Resolved("USV tauschen", "/tasks/3", "Aufgabe")}


def html(text: str, **options: object) -> str:
    return str(render(text, KNOWN, **options).html).replace("\n", "")  # type: ignore[arg-type]


def known(target: str) -> str | None:
    """Wie die Auflöser der Anwendung: Das Ziel kommt kodiert an (``Mein%20Plan.md``)."""
    name = unquote(target)
    return "/docs/view/Betrieb/" + quote(name) if name in ("Plan.pdf", "Mein Plan.md") else None


def picture(target: str) -> str | None:
    name = unquote(target)
    return "/docs/raw/Betrieb/" + quote(name) if name == "Foto 1.png" else None


def test_markdown_from_other_tools_is_read() -> None:
    assert html("__fett__ und _kursiv_") == "<p><strong>fett</strong> und <em>kursiv</em></p>"
    assert html("Datei server_name_alt.txt") == "<p>Datei server_name_alt.txt</p>"
    assert html("Titel\n=====") == '<h2 id="h-titel">Titel</h2>'
    assert html("``a ` b``") == "<p><code>a ` b</code></p>"
    assert html("eins  \nzwei") == "<p>eins<br>zwei</p>"
    assert html("***beides***") == "<p><em><strong>beides</strong></em></p>"
    assert html("~~alt~~") == "<p><s>alt</s></p>"


def test_a_list_item_can_hold_paragraphs_and_code() -> None:
    out = html("1. Schritt\n\n   Erklärung\n\n   ```\n   befehl\n   ```\n\n5. Weiter")
    assert out.startswith("<ol><li><p>Schritt</p><p>Erklärung</p><pre><code>befehl</code></pre>")
    assert out.endswith("<li><p>Weiter</p></li></ol>")
    assert html("5. a\n6. b") == '<ol start="5"><li>a</li><li>b</li></ol>'
    assert html("> - a\n> - b") == "<blockquote><ul><li>a</li><li>b</li></ul></blockquote>"


def test_html_from_the_document_stays_text() -> None:
    out = html(
        '<script>alert(1)</script>\n\nText <img src=x onerror="a()"> Ende\n\n<div>\nx\n</div>'
    )
    assert "<script" not in out
    assert "<img" not in out
    assert "<div" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "&lt;img src=x onerror=&quot;a()&quot;&gt;" in out


def test_links_lead_only_to_known_files_or_outside() -> None:
    out = html(
        '[Plan](Plan.pdf) [fehlt](Nichts.md) [mit Titel](<Mein Plan.md> "Hinweis")'
        " <https://firma.example/a> [böse](javascript:alert(1)) [daten](data:text/html,x)"
        " [ftp](ftp://firma.example/x)",
        link=known,
    )
    assert '<a href="/docs/view/Betrieb/Plan.pdf">Plan</a>' in out
    assert "[fehlt](Nichts.md)" in out
    assert '<a href="/docs/view/Betrieb/Mein%20Plan.md" title="Hinweis">mit Titel</a>' in out
    assert (
        '<a href="https://firma.example/a" rel="noopener noreferrer">https://firma.example/a</a>'
        in out
    )
    assert out.count("<a ") == 3
    assert "javascript:alert(1)" in out
    assert 'href="javascript' not in out
    assert 'href="data' not in out
    assert 'href="ftp' not in out


def test_a_quote_in_an_address_cannot_leave_the_attribute() -> None:
    out = html('[a](https://firma.example/"onmouseover="x)')
    assert '"onmouseover="x' not in out
    assert "onmouseover=" not in out.replace("%22onmouseover=%22x", "")


def test_pictures_come_only_from_the_folder_tree() -> None:
    out = html(
        "![Schrank *vorn*](<Foto 1.png>) ![fremd](https://firma.example/b.png) ![fehlt](x.png)",
        image=picture,
    )
    assert '<img src="/docs/raw/Betrieb/Foto%201.png" alt="Schrank vorn" loading="lazy">' in out
    assert out.count("<img") == 1
    assert "![fremd](https://firma.example/b.png)" in out
    assert "![fehlt](x.png)" in out


def test_references_become_links_but_not_inside_links_or_code() -> None:
    out = html("Siehe #tasks/3 und #tasks/9, `#tasks/3`, [Text #tasks/3](https://firma.example/)")
    assert out.count('class="task-ref"') == 1
    assert '<a class="task-ref" href="/tasks/3" title="Aufgabe #tasks/3">USV tauschen</a>' in out
    assert "und #tasks/9," in out
    assert "<code>#tasks/3</code>" in out
    assert 'rel="noopener noreferrer">Text #tasks/3</a>' in out


def test_table_alignment_is_a_class_not_a_style() -> None:
    out = html("| A | B | C |\n| :-- | :-: | --: |\n| 1 | 2 | a \\| b |")
    assert out.startswith('<div class="table-wrap"><table>')
    assert out.endswith("</table></div>")
    assert '<th class="align-left" scope="col">A</th>' in out
    assert '<td class="align-center">2</td>' in out
    assert '<td class="align-right">a | b</td>' in out
    assert "style=" not in out


def test_check_items_are_boxes_to_read() -> None:
    out = html("- [x] Sicherung #tasks/3\n- [ ] Updates\n- [nein] bleibt")
    assert '<li class="check"><span title="erledigt">☑</span> Sicherung <a class="task-ref"' in out
    assert '<li class="check"><span title="offen">☐</span> Updates</li>' in out
    assert "<li>[nein] bleibt</li>" in out
    assert "<input" not in out


def test_a_box_title_and_body_are_ordinary_markdown() -> None:
    out = html(
        "> [!TIPP] Erst **lesen**, siehe #tasks/3\n> Zeile eins\n>\n> - a\n> - b\n\nDanach.",
        link=known,
    )
    assert out.startswith('<div class="callout callout-tip" role="note">')
    assert '<p class="callout-title">Erst <strong>lesen</strong>, siehe <a class="task-ref"' in out
    assert "<p>Zeile eins</p><ul><li>a</li><li>b</li></ul></div><p>Danach.</p>" in out
    nested = html("> [!HINWEIS]\n> > [!WARNUNG]\n> > innen\n>\n> außen")
    assert nested.count('<div class="callout') == 2
    assert nested.count("</div>") == 2
    assert nested.index("innen") < nested.index("außen")


def test_headings_shift_and_get_unique_anchors() -> None:
    result = render("# Ablauf *heute*\n\n## Ablauf heute\n\n###### tief\n\n`#` Kein Titel")
    assert [(h.level, h.anchor, h.text) for h in result.headings] == [
        (2, "h-ablauf-heute", "Ablauf heute"),
        (3, "h-ablauf-heute-2", "Ablauf heute"),
        (6, "h-tief", "tief"),
    ]
    assert '<h2 id="h-ablauf-heute">Ablauf <em>heute</em></h2>' in result.html

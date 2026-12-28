"""Prüfung „maschinenlesbar“ (``docs/readability.py``, Migration 135): Regeln mit ihren
Schwellwerten, Ablage je Stand der Datei, Marke am Dokument, Reiter der Pflegeliste und Zahl
auf der Übersicht. Bewertet werden nur Text, Gliederung, Bilder und Titel."""

from __future__ import annotations

import io
import logging
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.docs import readability as rd
from infraportal.docs.extract import (
    PAGE_BREAK,
    SOURCE_MARKDOWN,
    SOURCE_NONE,
    SOURCE_PDF,
    SOURCE_WORD,
    Extracted,
    extract,
    pdf_reader,
)
from infraportal.docs.repository import DocRepository
from infraportal.docs.web import app as docs_app

from ..conftest import base_env
from .test_dokumente import DOC, World, as_user
from .test_dokumente import world as world
from .test_pdf import pdf
from .test_word import W, docx, paragraph, picture

TITLE = "Wiederanlauf"
FAR = (date.today() + timedelta(days=200)).isoformat()
PDF_PAGE = "/docs/view/Betrieb/Notfall/Stromlaufplan.pdf"


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def codes(findings: tuple[rd.Finding, ...]) -> list[str]:
    return [item.code for item in findings]


def text_of(source: str, size: int, pages: int = 0) -> Extracted:
    return Extracted(source, "x" * size, pages=pages)


# --- Nicht lesbar ---------------------------------------------------------------------------


def test_a_file_without_text_is_unreadable_and_says_what_to_do(tmp_path: Path) -> None:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(pdf(""))
    broken = tmp_path / "kaputt.docx"
    broken.write_bytes(b"kein Archiv")
    old = tmp_path / "alt.doc"
    old.write_bytes(b"altes Format")
    for path, advice in (
        (scan, "mit Texterkennung neu erzeugen"),
        (broken, "öffnen, prüfen und neu speichern"),
        (old, "als .docx oder Markdown ablegen"),
    ):
        found = extract(path, path.name, pdf_reader())
        findings = rd.content_findings(found, rd.facts_of(path, found))
        assert len(findings) == 1, path.name
        rating = rd.rate(findings, TITLE)
        assert rating.level == rd.LEVEL_UNREADABLE, path.name
        assert advice in rating.reasons[0], path.name
        assert rating.reasons[0].count("(") <= 1, rating.reasons[0]  # keine Klammer in der Klammer
    scanned = extract(scan, scan.name, pdf_reader())
    assert rd.describe(rd.content_findings(scanned, rd.Facts())[0]).startswith(
        "Kein Text zu gewinnen, vermutlich gescannt: "
    )
    zipped = extract(broken, broken.name, pdf_reader())
    assert rd.describe(rd.content_findings(zipped, rd.Facts())[0]).startswith(
        "Kein Text zu gewinnen, Datei nicht lesbar (BadZipFile): "
    )
    assert "Kennwortschutz entfernen" in rd.describe(
        rd.Finding(rd.NO_TEXT, ("mit Kennwort geschützt",))
    )
    assert "teilen oder verkleinern" in rd.describe(rd.Finding(rd.NO_TEXT, ("größer als 50 MiB",)))


def test_an_empty_document_is_unreadable() -> None:
    assert codes(rd.content_findings(Extracted(SOURCE_MARKDOWN, ""), rd.Facts(()))) == [rd.EMPTY]
    assert codes(rd.content_findings(Extracted(SOURCE_NONE, ""), rd.Facts())) == [rd.NO_EXTRACT]


def test_a_pdf_with_hardly_any_text_per_page_gets_a_hint() -> None:
    pages = 4
    limit = rd.SPARSE_CHARS_PER_PAGE * pages
    sparse = rd.content_findings(text_of(SOURCE_PDF, limit - 1, pages), rd.Facts(pages=pages))
    assert sparse == (rd.Finding(rd.SPARSE, (limit - 1, pages)),)
    assert "auf 4 Seiten" in rd.describe(sparse[0])
    # Nur ein Hinweis: „nicht lesbar“ heißt, es kommt kein Text.
    assert rd.rate(sparse, TITLE).level == rd.LEVEL_HINTS
    assert rd.content_findings(text_of(SOURCE_PDF, limit, pages), rd.Facts(pages=pages)) == ()
    # Ohne bekannte Seitenzahl wird nichts behauptet; Word hat keine Seiten.
    assert rd.content_findings(text_of(SOURCE_PDF, 5), rd.Facts()) == ()
    assert rd.content_findings(text_of(SOURCE_WORD, 5), rd.Facts((), 5, 0)) == ()


def test_pdf_pages_are_counted_while_reading(tmp_path: Path) -> None:
    path = tmp_path / "plan.pdf"
    path.write_bytes(pdf("Glasfaser vom Keller in den Serverraum, Schrank 2, Feld A bis D"))
    found = extract(path, path.name, pdf_reader())
    assert (found.pages, rd.facts_of(path, found).pages) == (1, 1)
    three = extract(path, path.name, lambda _path: PAGE_BREAK.join(("eins", "", "drei")))
    assert (three.pages, three.text) == (3, "eins drei")


# --- Hinweise aus dem Inhalt ----------------------------------------------------------------


def test_missing_heading_counts_only_from_a_certain_length() -> None:
    none = rd.Facts((), 0, 0, 0)
    below = text_of(SOURCE_MARKDOWN, rd.NO_HEADING_MIN_CHARS - 1)
    at = text_of(SOURCE_MARKDOWN, rd.NO_HEADING_MIN_CHARS)
    assert rd.content_findings(below, none) == ()
    assert codes(rd.content_findings(at, none)) == [rd.NO_HEADING]
    # PDF: Überschriften sind unbekannt, also kein Befund.
    assert rd.content_findings(text_of(SOURCE_PDF, 9000, 1), rd.Facts(pages=1)) == ()


def test_skipped_heading_levels_are_counted() -> None:
    facts = rd.markdown_facts("# A\n\n### B\n\n#### C\n\n## D\n\n##### E\n")
    assert facts.headings == (1, 3, 4, 2, 5)
    found = rd.content_findings(text_of(SOURCE_MARKDOWN, 50), facts)
    assert found == (rd.Finding(rd.HEADING_SKIP, (2, 1, 3)),)
    assert "2 Stellen, zuerst von Ebene 1 auf 3" in rd.describe(found[0])
    fine = rd.markdown_facts("# A\n\n## B\n\n### C\n\n# D\n")
    assert rd.content_findings(text_of(SOURCE_MARKDOWN, 50), fine) == ()


def test_a_long_section_without_a_heading_between_is_named() -> None:
    line = "x" * 100 + "\n"
    under = "# A\n" + line * (rd.LONG_SECTION_CHARS // 100 - 1) + "# B\nkurz\n"
    over = "# A\n" + line * (rd.LONG_SECTION_CHARS // 100) + "# B\nkurz\n"
    assert rd.markdown_facts(under).longest_section <= rd.LONG_SECTION_CHARS
    assert rd.content_findings(text_of(SOURCE_MARKDOWN, 5000), rd.markdown_facts(under)) == ()
    found = rd.content_findings(text_of(SOURCE_MARKDOWN, 6000), rd.markdown_facts(over))
    assert codes(found) == [rd.LONG_SECTION]
    assert int(found[0].args[0]) > rd.LONG_SECTION_CHARS


def test_markdown_images_need_a_description_and_code_is_no_heading() -> None:
    text = "# Plan\n\n![](a.png) ![Schrank von vorn](b.png)\n\n```\n# kein Titel\n![](c.png)\n```\n"
    facts = rd.markdown_facts(text)
    assert (facts.headings, facts.images, facts.images_without_alt) == ((1,), 2, 1)
    found = rd.content_findings(text_of(SOURCE_MARKDOWN, 500), facts)
    assert found == (rd.Finding(rd.IMAGE_NO_ALT, (1,)),)
    assert rd.describe(found[0]).startswith("1 Bild ohne Beschreibung")


def test_mostly_images_needs_several_images_and_little_text() -> None:
    few = rd.MOSTLY_IMAGES_MIN - 1
    many = rd.MOSTLY_IMAGES_MIN
    limit = rd.MOSTLY_IMAGES_CHARS_PER_IMAGE * many
    word = text_of(SOURCE_WORD, limit - 1)
    assert codes(rd.content_findings(word, rd.Facts((1,), 10, many))) == [rd.MOSTLY_IMAGES]
    assert rd.content_findings(text_of(SOURCE_WORD, limit), rd.Facts((1,), 10, many)) == ()
    assert rd.content_findings(text_of(SOURCE_WORD, 10), rd.Facts((1,), 10, few)) == ()


def styled_docx(body: str, styles: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>"
        )
        archive.writestr("word/styles.xml", f"<w:styles {W}>{styles}</w:styles>")
    return out.getvalue()


def test_word_headings_come_from_styles_not_from_looks() -> None:
    plain = rd.docx_facts(docx(paragraph("Fett gesetzt") + paragraph("Text " * 40)))
    assert (plain.headings, plain.longest_section, plain.images) == ((), 212, 0)
    assert plain.images_without_alt is None  # bei Word nicht geprüft
    by_id = rd.docx_facts(
        docx(
            paragraph("Eins", "Heading1")
            + paragraph("abc")
            + paragraph("Drei", "berschrift3")
            + paragraph("abcdef")
            + picture()
        )
    )
    assert (by_id.headings, by_id.longest_section, by_id.images) == ((1, 3), 6, 1)
    styles = (
        '<w:style w:styleId="Kap"><w:name w:val="heading 2"/></w:style>'
        '<w:style w:styleId="Eigen"><w:name w:val="Mein Kapitel"/><w:basedOn w:val="Kap"/>'
        "</w:style>"
        '<w:style w:styleId="Tief"><w:name w:val="Tief"/>'
        '<w:pPr><w:outlineLvl w:val="3"/></w:pPr></w:style>'
        '<w:style w:styleId="Text"><w:name w:val="Normal"/></w:style>'
    )
    body = (
        paragraph("A", "Eigen") + paragraph("B", "Tief") + paragraph("C", "Text")
        + '<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>D</w:t></w:r></w:p>'
    )  # fmt: skip
    assert rd.docx_facts(styled_docx(body, styles)).headings == (2, 4, 1)
    with pytest.raises(ValueError, match="DTD"):
        rd.docx_facts(docx(paragraph("x"), doctype=True))


def test_facts_of_a_broken_file_stay_unknown(tmp_path: Path) -> None:
    path = tmp_path / "kaputt.docx"
    path.write_bytes(b"kein Archiv")
    assert rd.facts_of(path, Extracted(SOURCE_WORD, "Text")) == rd.Facts()


# --- Hinweise aus den Angaben ---------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "Dokument1",
        "Neu",
        "Scan_0001.pdf",
        "Neues Dokument (2).docx",
        "Kopie von Entwurf",
        "A1",
        "7",
    ],
)
def test_titles_that_say_nothing(title: str) -> None:
    assert rd.is_vague(title)


@pytest.mark.parametrize(
    "title",
    ["Wiederanlauf", "USV", "Scan der Verträge 2026.pdf", "Testkonzept", "Neuanlage Server"],
)
def test_titles_that_say_something(title: str) -> None:
    assert not rd.is_vague(title)


def test_the_title_is_the_only_finding_outside_the_file() -> None:
    assert rd.title_findings(TITLE) == ()
    found = rd.title_findings("Neu")
    assert codes(found) == [rd.VAGUE]
    assert not set(codes(found)) & rd.UNREADABLE


def test_tags_owner_review_date_and_links_are_no_rules() -> None:
    # Was eine andere Stelle zeigt (Angaben am Dokument, eigene Listen
    # der Pflegeliste), bewertet die Prüfung nicht; die Stufe hängt nur am Dokument selbst.
    for gone in ("NO_TAGS", "NO_OWNER", "OVERDUE", "BROKEN_LINKS", "NOTES", "Meta"):
        assert not hasattr(rd, gone), gone
    assert not hasattr(rd.Rating(rd.LEVEL_GOOD), "notes")
    for code in ("no_tags", "no_owner", "overdue", "broken_links"):
        assert "Unbekannter Befund" in rd.describe(rd.Finding(code)), code


# --- Stufe und Ablage -----------------------------------------------------------------------


def test_level_follows_the_worst_finding_and_unchecked_stays_open() -> None:
    assert rd.rate((), TITLE) == rd.Rating(rd.LEVEL_GOOD)
    hints = rd.rate((rd.Finding(rd.NO_HEADING),), TITLE)
    assert (hints.level, hints.title, hints.symbol, len(hints.reasons)) == (
        rd.LEVEL_HINTS, "mit Hinweisen", "⚠", 1,
    )  # fmt: skip
    bad = rd.rate((rd.Finding(rd.EMPTY),), "Neu")
    assert (bad.level, bad.title, len(bad.reasons)) == (rd.LEVEL_UNREADABLE, "nicht lesbar", 2)
    pending = rd.rate(None, "Neu")
    assert (pending.level, pending.title, pending.reasons, pending.flagged) == (
        rd.LEVEL_PENDING, "noch nicht geprüft", (), False,
    )  # fmt: skip


def test_every_finding_has_a_sentence_and_survives_storage() -> None:
    findings = (
        rd.Finding(rd.NO_TEXT, ("kein Text (vermutlich gescannt)",)),
        rd.Finding(rd.NO_EXTRACT),
        rd.Finding(rd.EMPTY),
        rd.Finding(rd.SPARSE, (12, 1)),
        rd.Finding(rd.NO_HEADING),
        rd.Finding(rd.HEADING_SKIP, (1, 2, 4)),
        rd.Finding(rd.LONG_SECTION, (7000,)),
        rd.Finding(rd.IMAGE_NO_ALT, (3,)),
        rd.Finding(rd.MOSTLY_IMAGES, (5, 80)),
        rd.Finding(rd.VAGUE),
    )
    assert rd.load(rd.dump(findings)) == findings
    sentences = [rd.describe(item) for item in findings]
    assert len(set(sentences)) == len(findings)
    assert all(":" in text and text.endswith(".") for text in sentences)
    assert not any("Unbekannter Befund" in text for text in sentences)
    assert rd.load("kein JSON") == ()
    assert rd.load('{"a": 1}') == ()
    assert "Unbekannter Befund" in rd.describe(rd.Finding("gibt_es_nicht"))


# --- Seiten ---------------------------------------------------------------------------------


def assign(client: TestClient, token: str, w: World, path: str, tags: str) -> None:
    doc = DocRepository(w.database).by_path(path)
    assert doc is not None
    with w.database.connect() as conn:
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    for url, data in (
        (f"/docs/tags/{doc.id}", {"tags": tags}),
        (f"/docs/review/{doc.id}", {"action": "save", "owner": str(anna), "until": FAR}),
    ):
        answer = client.post(url, data={"csrf_token": token, **data}, follow_redirects=False)
        assert answer.status_code == 303


def test_document_shows_level_and_reasons_and_turns_good(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    # Die Marke steht im Kopf des Dokuments und sagt, worum es geht; „gut“ ist kein Link.
    good = (
        '<span class="pill doc-machine-gut"><span aria-hidden="true">✓ </span>'
        "Für Maschinen: gut</span>"
    )
    page = client.get(DOC).text
    # Ohne Schlagwort und Person: „gut“, und die Prüfung sagt dazu nichts mehr.
    assert good in page
    assert page.count("doc-machine-gut") == 1
    assert "doc-machine-reasons" not in page
    assert "Keine Schlagwörter" not in page
    assert "Anmerkungen" not in page
    broken = client.get(PDF_PAGE).text
    # Mit Gründen führt die Marke in den Reiter „Angaben und Prüfung“ zu den Gründen.
    assert (
        '<a class="pill doc-machine-nichtlesbar" href="#fuer-maschinen">'
        '<span aria-hidden="true">✕ </span>Für Maschinen: nicht lesbar</a>'
    ) in broken
    panel = broken.partition('id="angaben" data-tab-panel')[2].partition("data-tab-panel")[0]
    reasons = panel.partition('id="fuer-maschinen">Für Maschinen: was zu tun ist</h3>')[2]
    assert "Kein Text zu gewinnen, Datei nicht lesbar (" in reasons.partition("</ul>")[0]
    assert "Keine Schlagwörter" not in broken
    # Die Stufe hängt nicht an den Angaben: Zuordnen und Schlagwort ändern sie nicht.
    assign(client, token, w, "Betrieb/Notfall/Stromlaufplan.pdf", "Notfall")
    assert "Für Maschinen: nicht lesbar</a>" in client.get(PDF_PAGE).text


def test_saving_checks_the_new_text_at_once(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    client.get("/docs/")
    assign(client, token, w, "Betrieb/Notfall/Wiederanlauf.md", "Notfall")
    text = "# Wiederanlauf\n\n### Zu tief\n\n![](Schaltschrank.png)\n"
    digest = client.get(DOC.replace("/view/", "/edit/")).text.partition('name="digest" value="')[2]
    answer = client.post(
        DOC.replace("/view/", "/edit/"),
        data={"csrf_token": token, "text": text, "digest": digest.partition('"')[0]},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    page = client.get(DOC).text
    assert "Überschriftenebenen übersprungen (1 Stelle, zuerst von Ebene 1 auf 3)" in page
    assert "1 Bild ohne Beschreibung" in page


def test_existing_documents_are_unchecked_until_the_hourly_run(
    world: tuple[TestClient, World], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, w = world
    as_user(client, "anna")
    client.get("/docs/care")
    # Wie nach dem Update: Text für die Suche ist da, ein Ergebnis der Prüfung noch nicht.
    with w.database.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM doc_texts").fetchone()[0] == 3
        conn.execute("DELETE FROM doc_readability")
    monkeypatch.setattr(docs_app, "INDEX_PER_PAGE", 0)
    page = client.get(DOC).text
    assert '<span aria-hidden="true">… </span>Für Maschinen: noch nicht geprüft</a>' in page
    assert "doc-machine-reasons" not in page
    assert 'id="fuer-maschinen">Für Maschinen noch nicht geprüft: Das Portal prüft' in page
    care = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert "(0)" in care
    assert "3 Dokumente sind noch nicht geprüft" in care
    assert "Kein geprüftes Dokument fällt auf." in care
    assert "für Maschinen schlecht lesbar" not in client.get("/docs/").text

    settings = load_settings({**base_env(tmp_path), "DOCS_ROOT": str(w.root)})
    job = docs_app.create_app(settings, w.database, server_products=lambda: []).state.review_job
    job()
    with w.database.connect() as conn:
        rows = conn.execute("SELECT rules, digest FROM doc_readability").fetchall()
    assert [row["rules"] for row in rows] == [rd.RULES_VERSION] * 3
    care = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert "(1)" in care  # nur das kaputte PDF
    assert "noch nicht geprüft" not in care
    # Ein neuer Stand der Regeln prüft alles neu, ohne dass sich eine Datei ändert.
    docs = DocRepository(w.database)
    assert docs.pending_texts(10, rd.RULES_VERSION) == []
    assert len(docs.pending_texts(10, rd.RULES_VERSION + 1)) == 3


def test_care_list_and_overview_name_what_machines_read_badly(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    (w.root / "Netz" / "Verkabelung.pdf").write_bytes(
        pdf("Glasfaser vom Keller in den Serverraum, Schrank 2, Feld A bis D")
    )
    (w.root / "Netz" / "Neu.md").write_bytes(b"Notizen zur Umstellung.\n")
    (w.root / "Netz" / "Schild.pdf").write_bytes(pdf("Raum 2"))
    client.get("/docs/care")
    assign(client, token, w, "Netz/Verkabelung.pdf", "Kabel")
    section = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert "Für Maschinen schlecht lesbar" in section
    assert "(3)" in section
    assert "<caption" in section
    assert '<th scope="col">Stufe</th>' in section
    assert "Verkabelung" not in section  # gut: steht nicht in der Liste
    # Ohne Schlagwörter und Person: gut, also auch nicht in der Liste.
    assert "Wiederanlauf" not in section
    assert "Firewall" not in section
    # „Nicht lesbar“ steht vor „mit Hinweisen“.
    assert section.index("Stromlaufplan.pdf</a>") < section.index(">Neu</a>")
    assert section.count("nicht lesbar</span>") == 1
    assert section.count("mit Hinweisen</span>") == 2
    assert "Nur 6 Zeichen Text auf 1 Seite" in section
    assert '<th scope="col">Was zu tun ist</th>' in section
    assert 'data-label="Was zu tun ist"' in section  # schmal: Karten mit Beschriftung
    assert "Keine Schlagwörter" not in section
    assert "Keine zuständige Person" not in section
    only = client.get("/docs/care", params={"team": "Netz"}).text.partition('id="maschinenlesbar"')
    assert "(2)" in only[2]
    assert "Stromlaufplan" not in only[2]
    overview = client.get("/docs/").text
    assert '/docs/care#maschinenlesbar">3 von 6 für Maschinen schlecht lesbar</a>' in overview


def test_machine_readability_stays_inside_the_own_teams(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Netz" / "Neu.md").write_bytes(b"Notizen zur Umstellung.\n")
    as_user(client, "anna")
    client.get("/docs/care")
    as_user(client, "carla")  # auf Netz eingeschränkt
    section = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert "(1)" in section
    assert ">Neu</a>" in section
    assert "Stromlaufplan" not in section
    assert "Wiederanlauf" not in section
    foreign = client.get("/docs/care", params={"team": "Betrieb"}).text
    assert "Stromlaufplan" not in foreign.partition('id="maschinenlesbar"')[2]
    assert "1 von 2 für Maschinen schlecht lesbar" in client.get("/docs/").text
    assert client.get(DOC).status_code == 404
    as_user(client, "bert")  # auf Betrieb eingeschränkt, Nur-Lesen
    section = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert "(1)" in section
    assert "Stromlaufplan.pdf</a>" in section
    assert ">Neu</a>" not in section
    assert "1 von 2 für Maschinen schlecht lesbar" in client.get("/docs/").text
    assert "Für Maschinen: gut</span>" in client.get(DOC).text


def test_archived_documents_are_not_listed_but_keep_their_mark(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    (w.root / "Netz" / "Neu.md").write_bytes(b"Notizen zur Umstellung.\n")
    token = as_user(client, "anna")
    assert ">Neu</a>" in client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    doc = DocRepository(w.database).by_path("Netz/Neu.md")
    assert doc is not None
    client.post(f"/docs/archive/{doc.id}", data={"csrf_token": token, "on": "1"})
    section = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert ">Neu</a>" not in section
    assert "Für Maschinen: mit Hinweisen</a>" in client.get("/docs/view/Netz/Neu.md").text


def test_the_check_writes_nothing_from_the_document_into_the_log(
    world: tuple[TestClient, World], caplog: pytest.LogCaptureFixture
) -> None:
    client, w = world
    (w.root / "Netz" / "Geheim.md").write_bytes(b"# Kronjuwel\n\n### Tresorcode 4711\n")
    as_user(client, "anna")
    with caplog.at_level(logging.DEBUG):
        page = client.get("/docs/view/Netz/Geheim.md").text
        client.get("/docs/care")
    assert "Überschriftenebenen übersprungen" in page
    assert "Kronjuwel" not in caplog.text
    assert "Tresorcode" not in caplog.text
    with w.database.connect() as conn:
        stored = " ".join(row[0] for row in conn.execute("SELECT findings FROM doc_readability"))
    assert "Kronjuwel" not in stored
    assert "heading_skip" in stored

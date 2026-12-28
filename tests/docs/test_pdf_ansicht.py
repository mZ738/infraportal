"""PDF im Reiter „Dokument“: der Betrachter des Browsers im Rahmen, der
herausgelesene Text als zweite Ansicht.

Dafür gibt es eine einzige Antwort, die sich einbetten lässt (``/docs/pdf/…``), und nur in
eine Seite des Portals. Alles andere bleibt bei ``X-Frame-Options: DENY`` und
``frame-ancestors 'none'``; diese Tests halten die Grenze fest.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.web import app as docs_app
from infraportal.docs.web import pages as docs_pages
from infraportal.docs.web.common import DOCS_CSP, NARROW_TEXT_CHARS, PDF_HEADERS
from infraportal.ui.kit import APP_CSP

from .test_dokumente import DOC, World, as_user
from .test_dokumente import world as world
from .test_pdf import pdf
from .test_word import docx, paragraph

TEXT = "Glasfaser vom Keller in den Serverraum, Schrank 2, Feld A bis D, je 12 Fasern"
PAGE = "/docs/view/Netz/Verkabelung.pdf"
INLINE = "/docs/pdf/Netz/Verkabelung.pdf"


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


@pytest.fixture
def cabling(world: tuple[TestClient, World]) -> tuple[TestClient, World]:
    client, w = world
    (w.root / "Netz" / "Verkabelung.pdf").write_bytes(pdf(TEXT))
    return client, w


def panel(page: str) -> str:
    return page.partition('id="dokument" data-tab-panel')[2].partition("data-tab-panel")[0]


def test_pdf_is_shown_in_a_frame_with_the_text_as_second_view(
    cabling: tuple[TestClient, World],
) -> None:
    client, _ = cabling
    as_user(client, "anna")
    shown = panel(client.get(PAGE).text)
    # Vorgabe „PDF“: der Rahmen mit Namen, Umschalter als Links (ohne Skript bedienbar).
    assert (
        f'<iframe class="doc-pdf-frame" src="{INLINE}" title="PDF-Ansicht von Verkabelung.pdf"'
        ' loading="lazy"></iframe>'
    ) in shown
    assert '<span class="view-switch" role="group" aria-label="Ansicht">' in shown
    assert f'<a class="button" href="{PAGE}" aria-current="page">PDF</a>' in shown
    assert f'<a class="button" href="{PAGE}?ansicht=text">Text</a>' in shown
    assert f'href="{INLINE}" target="_blank" rel="noopener">PDF in neuem Tab öffnen</a>' in shown
    # Für schmale Bildschirme steht der Text gleich dabei (style.css blendet um).
    assert TEXT in shown.partition('class="doc-pdf-narrow"')[2]
    text = panel(client.get(PAGE, params={"ansicht": "text"}).text)
    assert "<iframe" not in text
    assert f'<p class="doc-text">{TEXT}</p>' in text
    assert f'<a class="button" href="{PAGE}?ansicht=text" aria-current="page">Text</a>' in text
    assert "Ihn findet die Suche, und ihn bewertet die Prüfung „Für Maschinen“" in text
    # Eine unbekannte Wahl ist die Vorgabe.
    assert "<iframe" in client.get(PAGE, params={"ansicht": "x"}).text
    css = client.get("/docs/static/style.css").text
    narrow = css[css.index(".doc-text {") :]
    narrow = narrow[narrow.index("@media (max-width: 720px) {") :].partition("\n}\n")[0]
    assert ".doc-pdf-frame, .doc-pdf-wide { display: none; }" in narrow
    assert ".doc-pdf-narrow { display: block; }" in narrow


def test_text_view_says_why_there_is_no_text_and_the_narrow_copy_is_cut(
    cabling: tuple[TestClient, World], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, w = cabling
    (w.root / "Netz" / "Scan.pdf").write_bytes(pdf(""))
    as_user(client, "anna")
    scan = client.get("/docs/view/Netz/Scan.pdf", params={"ansicht": "text"}).text
    assert "Kein Text zu gewinnen: kein Text (vermutlich gescannt)." in panel(scan)
    # Die Fassung für schmale Bildschirme ist begrenzt; der ganze Text steht unter „Text“.
    assert NARROW_TEXT_CHARS == 20_000
    monkeypatch.setattr(docs_pages, "NARROW_TEXT_CHARS", 9)
    narrow = panel(client.get(PAGE).text).partition('class="doc-pdf-narrow"')[2]
    assert '<p class="doc-text">Glasfaser …</p>' in narrow
    assert f'<a href="{PAGE}?ansicht=text">Den ganzen Text zeigen</a>' in narrow
    # Noch nicht gelesen: kein falscher und kein alter Text.
    monkeypatch.setattr(docs_app, "INDEX_PER_PAGE", 0)
    with w.database.transaction() as conn:
        conn.execute("DELETE FROM doc_texts")
    unread = panel(client.get(PAGE, params={"ansicht": "text"}).text)
    assert "Noch nicht gelesen." in unread
    assert TEXT not in unread


def test_inline_pdf_may_be_framed_by_the_portal_only(cabling: tuple[TestClient, World]) -> None:
    client, _ = cabling
    as_user(client, "anna")
    answer = client.get(INLINE)
    assert answer.status_code == 200
    assert answer.content == pdf(TEXT)
    assert answer.headers["content-type"] == "application/pdf"
    assert answer.headers["content-disposition"].startswith("inline")
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["x-frame-options"] == "SAMEORIGIN"
    assert answer.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'self'; sandbox"
    )
    assert answer.headers["content-security-policy"] == PDF_HEADERS["Content-Security-Policy"]
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["cross-origin-resource-policy"] == "same-origin"
    # Der Download bleibt ein Download und lässt sich nicht einbetten.
    raw = client.get("/docs/raw/Netz/Verkabelung.pdf")
    assert raw.headers["content-disposition"].startswith("attachment")
    assert raw.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in raw.headers["content-security-policy"]


def test_only_the_documentation_may_show_a_frame_and_only_its_own(
    cabling: tuple[TestClient, World],
) -> None:
    client, _ = cabling
    as_user(client, "anna")
    assert DOCS_CSP == APP_CSP + "; frame-src 'self'"
    assert "object-src" not in DOCS_CSP
    # Jede Seite der Dokumentation, auch die mit dem Rahmen, lässt sich selbst nicht einbetten.
    for path in (PAGE, DOC, "/docs/", "/docs/care"):
        page = client.get(path)
        assert page.headers["content-security-policy"] == DOCS_CSP, path
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"], path
        assert page.headers["x-frame-options"] == "DENY", path
    # Andere Anwendungen und das Portal dürfen keinen Rahmen zeigen.
    for path in ("/tasks/", "/account"):
        other = client.get(path)
        assert other.status_code == 200, path
        assert "frame-src" not in other.headers["content-security-policy"], path
        assert other.headers["x-frame-options"] == "DENY", path


def test_nothing_but_a_real_pdf_is_served_inline(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Netz" / "Getarnt.pdf").write_bytes(b"<html><script>alert(1)</script></html>")
    (w.root / "Netz" / "Regeln.docx").write_bytes(docx(paragraph("Regeln")))
    (w.root / "Netz" / "Ordner.pdf").mkdir()
    as_user(client, "anna")
    for path in (
        "/docs/pdf/Netz/Getarnt.pdf",  # endet auf .pdf, ist aber keins
        "/docs/pdf/Netz/Regeln.docx",
        "/docs/pdf/Netz/Firewall.md",
        "/docs/pdf/Betrieb/Notfall/Schaltschrank.png",
        "/docs/pdf/Netz/Ordner.pdf",
        "/docs/pdf/Netz/fehlt.pdf",
    ):
        answer = client.get(path)
        assert answer.status_code == 404, path
        assert answer.headers["x-frame-options"] == "DENY", path
    # Bild, Word und Markdown bleiben auch über ihre eigenen Adressen nicht einbettbar.
    for path in (
        "/docs/raw/Betrieb/Notfall/Schaltschrank.png",
        "/docs/raw/Netz/Regeln.docx",
        "/docs/raw/Netz/Firewall.md",
        "/docs/view/Netz/Regeln.docx",
    ):
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert answer.headers["x-frame-options"] == "DENY", path
        assert "frame-ancestors 'none'" in answer.headers["content-security-policy"], path
    # Eine Datei, die kein PDF ist, bekommt auch keinen Rahmen in ihrer Seite.
    assert "<iframe" not in client.get("/docs/view/Netz/Regeln.docx").text


def test_inline_pdf_needs_the_same_rights_as_the_download(
    cabling: tuple[TestClient, World],
) -> None:
    client, _ = cabling
    as_user(client, "carla")  # auf Netz eingeschränkt
    assert client.get(INLINE).status_code == 200
    assert client.get("/docs/pdf/Betrieb/Notfall/Stromlaufplan.pdf").status_code == 404
    as_user(client, "bert")  # auf Betrieb eingeschränkt, Nur-Lesen
    assert client.get(INLINE).status_code == 404
    assert client.get(PAGE).status_code == 404
    assert client.get("/docs/pdf/Betrieb/Notfall/Stromlaufplan.pdf").status_code == 200
    client.cookies.clear()
    anonymous = client.get(INLINE, follow_redirects=False)
    assert anonymous.status_code in (303, 307, 401)
    assert anonymous.headers.get("content-type", "") != "application/pdf"

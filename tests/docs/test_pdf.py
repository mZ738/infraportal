"""Seit 3.52.0 (Stufe C): Text aus PDF für die Suche."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.extract import SOURCE_PDF, extract, pdf_reader
from infraportal.docs.web import app as docs_app

from .test_dokumente import World, as_user
from .test_dokumente import world as world


def pdf(text: str) -> bytes:
    """Eine Seite mit einer Zeile Text, von Hand gebaut."""
    line = text.encode("cp1252").replace(b"(", rb"\(").replace(b")", rb"\)")
    stream = b"BT /F1 12 Tf 72 720 Td (" + line + b") Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    out += b"startxref\n%d\n%%%%EOF\n" % start
    return bytes(out)


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def test_pdf_text_is_read_with_umlauts(tmp_path: Path) -> None:
    path = tmp_path / "plan.pdf"
    path.write_bytes(pdf("Der Überspannungsschutz (Typ 2) sitzt im Keller."))
    found = extract(path, path.name, pdf_reader())
    assert found.source == SOURCE_PDF
    assert found.problem == ""
    assert "Überspannungsschutz (Typ 2) sitzt im Keller" in found.text


def test_a_pdf_without_a_text_layer_and_a_broken_one_are_named(tmp_path: Path) -> None:
    empty = tmp_path / "scan.pdf"
    empty.write_bytes(pdf(""))
    broken = tmp_path / "kaputt.pdf"
    broken.write_bytes(b"%PDF-1.4 Beispiel")
    assert "gescannt" in extract(empty, empty.name, pdf_reader()).problem
    assert extract(broken, broken.name, pdf_reader()).problem.startswith("nicht lesbar")


def test_search_finds_text_in_pdf(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Netz" / "Verkabelung.pdf").write_bytes(pdf("Glasfaser vom Keller in den Serverraum"))
    as_user(client, "anna")
    page = client.get("/docs/search", params={"q": "glasfaser serverraum"}).text
    assert "Verkabelung.pdf</a>" in page
    assert "vom Keller in den" in page
    assert "Verkabelung.pdf</a>" in client.get("/docs/search", params={"kind": "pdf"}).text
    # Die Suche kennt den Text. Für Maschinen ist eine Seite mit 38 Zeichen dünn: ein Hinweis.
    care = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    row = care.partition("Verkabelung.pdf</a>")[2].partition("</tr>")[0]
    assert "mit Hinweisen</span>" in row
    assert "Nur 38 Zeichen Text auf 1 Seite" in row
    assert "Kein Text zu gewinnen" not in row

"""Seit 3.53.0: Word-Dateien als Seite (mammoth, gesäubert) und Dateien jeder Art in einen
Ordner hochladen."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.store import MAX_UPLOAD_BYTES, Store, StoreError, upload_name
from infraportal.docs.wordview import WordCache, WordError, clean_html, convert

from .test_dokumente import World, as_user
from .test_dokumente import world as world

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
PIC = (
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
)
FOLDER = "/docs/view/Betrieb/Notfall"
UPLOAD = "/docs/upload-file/Betrieb/Notfall"


def paragraph(text: str, style: str = "") -> str:
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f'<w:p>{props}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def docx(
    body: str, *, image: bytes | None = None, doctype: bool = False, kind: str = "image/png"
) -> bytes:
    """Ein kleines, gültiges Word-Dokument mit ``body`` als Inhalt von ``w:body``."""
    rels = [
        '<Relationship Id="rLink" Type="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships/hyperlink" Target="javascript:alert(1)" TargetMode="External"/>',
        '<Relationship Id="rWeb" Type="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships/hyperlink" Target="https://example.org/a" TargetMode="External"/>',
    ]
    if image is not None:
        rels.append(
            '<Relationship Id="rImg" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/image" Target="media/bild.png"/>'
        )
    head = '<!DOCTYPE x [<!ENTITY a "b">]>' if doctype else ""
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
            'content-types"><Default Extension="rels" ContentType="application/vnd.openxml'
            'formats-package.relationships+xml"/><Default Extension="xml" ContentType='
            f'"application/xml"/><Default Extension="png" ContentType="{kind}"/><Override '
            'PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/></Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/_rels/document.xml.rels": (
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships">' + "".join(rels) + "</Relationships>"
        ),
        "word/document.xml": (
            f'<?xml version="1.0"?>{head}<w:document {W} {R} {PIC}><w:body>{body}'
            "</w:body></w:document>"
        ),
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
        if image is not None:
            archive.writestr("word/media/bild.png", image)
    return out.getvalue()


def picture() -> str:
    return (
        '<w:p><w:r><w:drawing><wp:inline><wp:extent cx="100" cy="100"/>'
        '<wp:docPr id="1" name="Bild" descr="Schaltschrank"/><a:graphic><a:graphicData>'
        '<pic:pic><pic:blipFill><a:blip r:embed="rImg"/></pic:blipFill></pic:pic>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )


BODY = (
    paragraph("Wiederanlauf", "Heading1")
    + paragraph("Erst die &lt;USV&gt; prüfen &amp; dann")
    + '<w:p><w:hyperlink r:id="rLink"><w:r><w:t>Böser Link</w:t></w:r></w:hyperlink></w:p>'
    + '<w:p><w:hyperlink r:id="rWeb"><w:r><w:t>Hersteller</w:t></w:r></w:hyperlink></w:p>'
    + "<w:tbl><w:tr><w:tc>"
    + paragraph("Gerät")
    + "</w:tc><w:tc>"
    + paragraph("Ort")
    + "</w:tc></w:tr></w:tbl>"
)


# --- Ansicht --------------------------------------------------------------------------------


def test_word_becomes_clean_html(tmp_path: Path) -> None:
    file = tmp_path / "Plan.docx"
    file.write_bytes(docx(BODY + picture(), image=PNG))
    view = convert(file)
    html = str(view.html)
    assert "<h2>Wiederanlauf</h2>" in html
    assert "Erst die &lt;USV&gt; prüfen &amp; dann" in html
    assert "javascript" not in html
    assert "Böser Link" in html
    assert '<a href="https://example.org/a" rel="noopener noreferrer">Hersteller</a>' in html
    assert "<table>" in html
    assert "<td><p>Gerät</p></td>" in html
    assert '<img src="data:image/png;base64,' in html
    assert view.images_left_out == 0


def test_word_with_dtd_or_broken_zip_is_refused(tmp_path: Path) -> None:
    bad = tmp_path / "Boese.docx"
    bad.write_bytes(docx(BODY, doctype=True))
    with pytest.raises(WordError, match="DTD"):
        convert(bad)
    broken = tmp_path / "Kaputt.docx"
    broken.write_bytes(b"PK\x03\x04 kein zip")
    with pytest.raises(WordError, match="keine gültige"):
        convert(broken)


def test_images_that_are_no_web_images_are_left_out(tmp_path: Path) -> None:
    file = tmp_path / "Plan.docx"
    file.write_bytes(docx(BODY + picture(), image=PNG, kind="image/x-emf"))
    view = convert(file)
    assert "<img" not in str(view.html)
    assert view.images_left_out == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('<p onclick="x()">a</p>', "<p>a</p>"),
        ("<script>alert(1)</script>b", "b"),
        ('<a href="#_Toc1">Ziel</a>', "Ziel"),
        ('<a href="JavaScript:x">a</a>', "a"),
        ('<img src="https://fremd.example/x.png">', ""),
        ('<img src="data:image/svg+xml;base64,AAAA">', ""),
        ('<td colspan="2" style="x">a</td>', '<td colspan="2">a</td>'),
        ("<h1>T</h1><b>f</b><i>k</i>", "<h2>T</h2><strong>f</strong><em>k</em>"),
        ("<div><p>a</div>", "<p>a</p>"),
        ('<a href="#x"><strong>a</strong></a>c', "<strong>a</strong>c"),
        ("<p>a<style>p{}</style></p>", "<p>a</p>"),
    ],
)
def test_clean_html_keeps_only_what_is_allowed(raw: str, expected: str) -> None:
    assert clean_html(raw) == expected


def test_cache_converts_once_per_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "Plan.docx"
    file.write_bytes(docx(BODY))
    calls: list[Path] = []
    from infraportal.docs import wordview

    real = wordview.convert
    monkeypatch.setattr(wordview, "convert", lambda path: calls.append(path) or real(path))
    cache = WordCache()
    cache.view(file)
    cache.view(file)
    assert len(calls) == 1
    file.write_bytes(docx(BODY + paragraph("neu")))
    assert "neu" in str(cache.view(file).html)
    assert len(calls) == 2


def test_word_page_shows_the_content(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Betrieb" / "Notfall" / "Handbuch.docx").write_bytes(docx(BODY))
    (w.root / "Betrieb" / "Notfall" / "Kaputt.docx").write_bytes(b"kein word")
    as_user(client, "bert")
    page = client.get(f"{FOLDER}/Handbuch.docx").text
    assert '<div class="md doc-word"><h2>Wiederanlauf</h2>' in page
    assert "Ansicht aus Word" in page
    assert "javascript" not in page
    broken = client.get(f"{FOLDER}/Kaputt.docx").text
    assert "Diese Word-Datei kann das Portal nicht anzeigen: keine gültige Word-Datei" in broken


# --- Hochladen ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Bericht.xlsx", "Bericht.xlsx"),
        ("C:\\Temp\\Plan: neu?.docx", "Plan- neu-.docx"),
        ("../../etc/passwd", "passwd"),
        (".htaccess", "htaccess"),
        ("~$Entwurf.docx", "Entwurf.docx"),
        ("x" * 200 + ".pdf", "x" * 116 + ".pdf"),
    ],
)
def test_upload_name_is_cleaned(raw: str, expected: str) -> None:
    assert upload_name(raw) == expected


@pytest.mark.parametrize("raw", ["", "...", "CON/."])
def test_upload_name_refuses_empty_names(raw: str) -> None:
    with pytest.raises(StoreError):
        upload_name(raw)


def test_add_file_numbers_names_without_suffix(tmp_path: Path) -> None:
    (tmp_path / "Betrieb").mkdir()
    store = Store(str(tmp_path))
    assert store.add_file(("Betrieb",), "LIESMICH", b"a") == ("Betrieb", "LIESMICH")
    assert store.add_file(("Betrieb",), "LIESMICH", b"b") == ("Betrieb", "LIESMICH (2)")


def send(client: TestClient, token: str, *files: tuple[str, bytes], target: str = UPLOAD):
    return client.post(
        target,
        data={"csrf_token": token},
        files=[("files", (name, data, "application/octet-stream")) for name, data in files],
        follow_redirects=False,
    )


def test_upload_files_of_any_kind_become_documents_where_they_should(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    page = client.get(FOLDER).text
    assert 'action="/docs/upload-file/Betrieb/Notfall"' in page
    assert 'enctype="multipart/form-data"' in page
    answer = send(
        client,
        token,
        ("Handbuch.docx", docx(BODY)),
        ("Liste.xlsx", b"PK irgendwas"),
        ("Stromlaufplan.pdf", b"%PDF-1.4 neu"),
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/docs/view/Betrieb/Notfall?msg=uploaded"
    folder = w.root / "Betrieb" / "Notfall"
    assert (folder / "Handbuch.docx").exists()
    assert (folder / "Liste.xlsx").read_bytes() == b"PK irgendwas"
    assert (folder / "Stromlaufplan (2).pdf").read_bytes() == b"%PDF-1.4 neu"
    assert (folder / "Stromlaufplan.pdf").read_bytes() == b"%PDF-1.4 Beispiel"
    listing = client.get(FOLDER + "?msg=uploaded").text
    assert "Hochgeladen." in listing
    assert "Liste.xlsx" in listing
    word = client.get(f"{FOLDER}/Handbuch.docx").text
    assert "für Verweise, bleibt beim Umbenennen" in word
    raw = client.get("/docs/raw/Betrieb/Notfall/Liste.xlsx")
    assert raw.headers["content-disposition"].startswith("attachment")


def test_upload_reports_what_failed_and_respects_rights(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    too_big = send(client, token, ("Gross.bin", b"x" * (MAX_UPLOAD_BYTES + 1)), ("ok.txt", b"a"))
    assert too_big.headers["location"].endswith("?msg=upload-partial")
    assert (w.root / "Betrieb" / "Notfall" / "ok.txt").exists()
    assert not (w.root / "Betrieb" / "Notfall" / "Gross.bin").exists()
    none = client.post(UPLOAD, data={"csrf_token": token}, follow_redirects=False)
    assert none.headers["location"].endswith("?msg=upload-none")
    assert send(client, "falsch", ("a.txt", b"a")).status_code == 403
    on_file = send(
        client, token, ("a.txt", b"a"), target="/docs/upload-file/Betrieb/Notfall/Wiederanlauf.md"
    )
    assert on_file.status_code == 404
    viewer = as_user(client, "bert")
    assert send(client, viewer, ("a.txt", b"a")).status_code == 403
    carla = as_user(client, "carla")
    assert send(client, carla, ("a.txt", b"a")).status_code == 404
    assert not (w.root / "Betrieb" / "Notfall" / "a.txt").exists()

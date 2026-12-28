"""Seit 3.52.0 (Stufe C): Suche im Text von Markdown und Word, im Namen und in den
Schlagwörtern, mit Filtern und nur im eigenen Sachgebiet."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.extract import SOURCE_NONE, SOURCE_WORD, docx_text, extract, fold
from infraportal.docs.readability import RULES_VERSION
from infraportal.docs.repository import DocRepository, SearchQuery, snippet_of
from infraportal.docs.web import app as docs_app

from .test_dokumente import World, as_user
from .test_dokumente import world as world

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def docx(*paragraphs: str, head: str = "") -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        f'<?xml version="1.0"?>{head}<w:document xmlns:w="{WORD_NS}">'
        f"<w:body>{body}</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def search(client: TestClient, **params: str) -> str:
    answer = client.get("/docs/search", params=params)
    assert answer.status_code == 200, answer.status_code
    return answer.text


# --- Text lesen -----------------------------------------------------------------------------


def test_word_text_is_read_paragraph_by_paragraph() -> None:
    assert docx_text(docx("Überspannungsschutz", "Zweite Zeile")) == (
        "Überspannungsschutz\nZweite Zeile"
    )


def test_a_word_file_with_entities_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "boese.docx"
    path.write_bytes(docx("x", head='<!DOCTYPE d [<!ENTITY a "aaaa">]>'))
    found = extract(path, path.name, None)
    assert found.text == ""
    assert found.problem.startswith("nicht lesbar")


def test_a_broken_word_file_is_a_problem_and_a_picture_is_not(tmp_path: Path) -> None:
    broken = tmp_path / "kaputt.docx"
    broken.write_bytes(b"kein Archiv")
    picture = tmp_path / "bild.png"
    picture.write_bytes(b"\x89PNG")
    assert extract(broken, broken.name, None).problem.startswith("nicht lesbar")
    assert extract(picture, picture.name, None) == extract(picture, "bild.png", None)
    assert extract(picture, picture.name, None).problem == ""
    assert extract(picture, picture.name, None).source == SOURCE_NONE


def test_a_pdf_without_the_library_says_so(tmp_path: Path) -> None:
    path = tmp_path / "plan.pdf"
    path.write_bytes(b"%PDF-1.4")
    assert "Bibliothek fehlt" in extract(path, path.name, None).problem


def test_a_pdf_without_text_is_named_as_scanned(tmp_path: Path) -> None:
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"%PDF-1.4")
    assert "gescannt" in extract(path, path.name, lambda _path: "  \n ").problem


def test_folding_handles_umlauts() -> None:
    assert fold("ÜBERSPANNUNG  Straße") == fold("überspannung strasse")


def test_snippet_shows_the_first_place() -> None:
    text = "a" * 200 + " Stromausfall " + "b" * 300
    snippet = snippet_of(text, ("stromausfall",))
    assert snippet.startswith("… ")
    assert snippet.endswith(" …")
    assert "Stromausfall" in snippet
    assert snippet_of(text, ("fehlt",)) == ""


# --- Suchen ---------------------------------------------------------------------------------


def test_search_finds_text_in_markdown_whatever_the_case(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "anna")
    page = search(client, q="STROMAUSFALL usv")
    assert ">Wiederanlauf</a>" in page
    assert "Reihenfolge nach einem Stromausfall" in page
    assert "Firewall</a>" not in page
    assert "Kein Treffer" in search(client, q="stromausfall firewall")


def test_search_finds_text_in_word_with_umlauts(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Netz" / "Schutz.docx").write_bytes(docx("Der Überspannungsschutz sitzt im Keller."))
    as_user(client, "anna")
    page = search(client, q="überspannungsSCHUTZ")
    assert "Schutz.docx</a>" in page
    assert "sitzt im Keller" in page
    with w.database.connect() as conn:
        row = conn.execute("SELECT source, problem FROM doc_texts WHERE text LIKE '%Keller%'")
        assert tuple(row.fetchone()) == (SOURCE_WORD, "")


def test_search_finds_by_name_and_tag(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    assert "Stromlaufplan.pdf</a>" in search(client, q="stromlaufplan")
    doc = DocRepository(w.database).by_path("Betrieb/Notfall/Stromlaufplan.pdf")
    assert doc is not None
    answer = client.post(
        f"/docs/tags/{doc.id}",
        data={"csrf_token": token, "tags": "Elektrik"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "Stromlaufplan.pdf</a>" in search(client, q="elektrik")
    page = search(client, tag="Elektrik")
    assert "Stromlaufplan.pdf</a>" in page
    assert ">Wiederanlauf</a>" not in page


def test_search_stays_inside_the_own_team(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "carla")
    assert "Kein Treffer" in search(client, q="stromausfall")
    assert "Firewall</a>" in search(client, q="firewall")
    as_user(client, "bert")
    page = search(client, q="firewall")
    assert "Kein Treffer" in page


def test_search_filters_by_team_and_kind(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "anna")
    page = search(client, kind="md")
    assert ">Wiederanlauf</a>" in page
    assert "Firewall</a>" in page
    assert "Stromlaufplan" not in page
    page = search(client, kind="md", team="netz")
    assert "Firewall</a>" in page
    assert ">Wiederanlauf</a>" not in page
    assert "Stromlaufplan.pdf</a>" in search(client, kind="pdf")
    assert "Treffer" not in search(client, kind="exe")


def test_search_takes_wildcards_literally(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "anna")
    assert "Kein Treffer" in search(client, q="%")
    assert "Kein Treffer" in search(client, q="_")


def test_an_empty_search_shows_no_results(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "anna")
    page = search(client)
    assert "Suche in der Dokumentation" in page
    assert "Treffer" not in page


def test_changed_text_is_found_after_the_next_look(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    assert "Kein Treffer" in search(client, q="glasfaser")
    (w.root / "Netz" / "Firewall.md").write_bytes(b"# Firewall\n\nGlasfaser im Keller.\n")
    assert "Firewall</a>" in search(client, q="glasfaser")
    repo = DocRepository(w.database)
    assert repo.pending_texts(10, RULES_VERSION) == []
    assert [hit.doc.title for hit in repo.search(SearchQuery(terms=("glasfaser",)))] == ["Firewall"]


def test_archived_documents_are_found_only_on_request(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    search(client, q="firewall")
    doc = DocRepository(w.database).by_path("Netz/Firewall.md")
    assert doc is not None
    answer = client.post(
        f"/docs/archive/{doc.id}",
        data={"csrf_token": token, "on": "1"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "Kein Treffer" in search(client, q="firewall")
    assert "Firewall</a>" in search(client, q="firewall", archived="1")


def test_care_list_names_files_the_search_cannot_read(world: tuple[TestClient, World]) -> None:
    client, w = world
    (w.root / "Netz" / "Kaputt.docx").write_bytes(b"kein Archiv")
    as_user(client, "anna")
    # Seit Schema 135 im Abschnitt „Für Maschinen schlecht lesbar“, Stufe „nicht lesbar“.
    care = client.get("/docs/care").text.partition('id="maschinenlesbar"')[2]
    assert "auch die Suche nur über Name und Schlagwort" in care
    assert "Kaputt.docx</a>" in care
    assert "Kein Text zu gewinnen, Datei nicht lesbar (BadZipFile):" in care
    assert "Schaltschrank" not in care

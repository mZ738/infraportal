"""Seit 3.52.0 (Stufe C): Notfall-Export als ZIP, zum Herunterladen und täglich in einen
Ordner."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.docs.export import INDEX_NAME, write_zip
from infraportal.docs.repository import DocRepository
from infraportal.docs.store import Store
from infraportal.docs.web import app as docs_app
from infraportal.env import ConfigError

from ..conftest import base_env, login, make_client
from .test_dokumente import World, as_user
from .test_dokumente import world as world

PAGE = "Betrieb/Notfall/Wiederanlauf.md.html"


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


def tree(tmp_path: Path) -> Store:
    root = tmp_path / "doku"
    (root / "Betrieb" / "Notfall").mkdir(parents=True)
    (root / "Betrieb" / "_Vorlagen").mkdir()
    (root / "Netz").mkdir()
    (root / "Betrieb" / "Notfall" / "Wiederanlauf.md").write_bytes(
        "# Wiederanlauf\n\n> [!WARNUNG]\n> Erst die USV.\n\n[Plan](Stromlaufplan.pdf),"
        " ![Schrank](Schaltschrank.png), [Firewall](../../Netz/Firewall.md),"
        " [Alt](Alt.md), [Übersicht](../Übersicht.md#ziel)\n".encode()
    )
    (root / "Betrieb" / "Notfall" / "Stromlaufplan.pdf").write_bytes(b"%PDF-1.4 Beispiel")
    (root / "Betrieb" / "Notfall" / "Schaltschrank.png").write_bytes(b"\x89PNG Beispiel")
    (root / "Betrieb" / "Notfall" / "Alt.md").write_bytes(b"# Alt\n")
    (root / "Betrieb" / "Übersicht.md").write_bytes("# Übersicht\n\n## Ziel\n".encode())
    (root / "Betrieb" / "_Vorlagen" / "Muster.md").write_bytes(b"# Muster\n")
    (root / "Netz" / "Firewall.md").write_bytes(b"# Firewall\n")
    return Store(str(root))


def packed(store: Store, *folder: str, hidden: tuple[str, ...] = ()) -> zipfile.ZipFile:
    buffer = io.BytesIO()
    write_zip(store, folder, buffer, hidden=hidden, stamp="09.12.2026 10:00")
    return zipfile.ZipFile(io.BytesIO(buffer.getvalue()))


def test_the_archive_holds_originals_pages_and_a_list(tmp_path: Path) -> None:
    archive = packed(tree(tmp_path), "Betrieb")
    names = set(archive.namelist())
    assert {
        INDEX_NAME,
        "Betrieb/Notfall/Wiederanlauf.md",
        PAGE,
        "Betrieb/Notfall/Stromlaufplan.pdf",
        "Betrieb/Notfall/Schaltschrank.png",
        "Betrieb/Übersicht.md.html",
    } <= names
    assert not [name for name in names if "_Vorlagen" in name or name.startswith("Netz")]
    assert archive.read("Betrieb/Notfall/Stromlaufplan.pdf") == b"%PDF-1.4 Beispiel"
    index = archive.read(INDEX_NAME).decode()
    assert 'href="Betrieb/Notfall/Wiederanlauf.md.html"' in index
    assert 'href="Betrieb/Notfall/Stromlaufplan.pdf"' in index
    assert "09.12.2026 10:00" in index
    assert "ohne das Portal" in index


def test_a_page_stands_alone_and_links_stay_inside_the_archive(tmp_path: Path) -> None:
    page = packed(tree(tmp_path), "Betrieb").read(PAGE).decode()
    assert page.startswith("<!doctype html>")
    assert "<style>" in page
    assert "<script" not in page
    assert "http" not in page
    assert 'href="../../Inhalt.html"' in page
    assert 'href="Stromlaufplan.pdf"' in page
    assert 'src="Schaltschrank.png"' in page
    assert 'href="Alt.md.html"' in page
    assert 'href="../%C3%9Cbersicht.md.html#ziel"' in page
    assert "callout-warning" in page
    # Was nicht im Archiv liegt, bleibt Text statt eines Links ins Leere.
    assert "Firewall.md.html" not in page
    assert "[Firewall](../../Netz/Firewall.md)" in page


def test_archived_documents_stay_out(tmp_path: Path) -> None:
    archive = packed(tree(tmp_path), "Betrieb", hidden=("betrieb/notfall/alt.md",))
    assert "Betrieb/Notfall/Alt.md" not in archive.namelist()
    assert "Alt.md.html" not in archive.read(PAGE).decode()


def test_a_subfolder_starts_at_its_own_name(tmp_path: Path) -> None:
    archive = packed(tree(tmp_path), "Betrieb", "Notfall")
    assert "Notfall/Wiederanlauf.md.html" in archive.namelist()
    assert 'href="../Inhalt.html"' in archive.read("Notfall/Wiederanlauf.md.html").decode()


# --- Herunterladen --------------------------------------------------------------------------


def test_download_carries_state_and_resolves_references(world: tuple[TestClient, World]) -> None:
    client, w = world
    as_user(client, "anna")
    client.get("/docs/")
    plan = DocRepository(w.database).by_path("Betrieb/Notfall/Stromlaufplan.pdf")
    assert plan is not None
    (w.root / "Betrieb" / "Notfall" / "Verweis.md").write_bytes(
        f"# Verweis\n\nSiehe #docs/{plan.id} und #docs/99999.\n".encode()
    )
    answer = client.get("/docs/export/Betrieb")
    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/zip"
    assert "Notfall-Betrieb-" in answer.headers["content-disposition"]
    archive = zipfile.ZipFile(io.BytesIO(answer.content))
    page = archive.read("Betrieb/Notfall/Verweis.md.html").decode()
    assert 'href="Stromlaufplan.pdf"' in page
    assert "#docs/99999" in page
    assert "ungeprüft" in page
    assert "Stand des Exports" in page


def test_download_respects_team_and_needs_a_folder(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "carla")
    assert client.get("/docs/export/Betrieb").status_code == 404
    assert client.get("/docs/export/Netz").status_code == 200
    as_user(client, "bert")  # Nur-Lesen darf lesen, also auch exportieren
    assert client.get("/docs/export/Betrieb/Notfall").status_code == 200
    assert client.get("/docs/export/Betrieb/Notfall/Wiederanlauf.md").status_code == 404
    assert "Notfall-Export (ZIP)" in client.get("/docs/view/Betrieb").text


def test_folder_tools_stand_above_the_list(world: tuple[TestClient, World]) -> None:
    # Anlegen, Hochladen und Einstellungen sind Knöpfe über
    # der Liste und klappen dort auf; vorher standen sie als Zeilen unter der Liste.
    client, _ = world
    as_user(client, "anna")
    page = client.get("/docs/view/Betrieb").text
    table = page.index('<table class="data">')
    assert page.index('<div class="folder-tools">') < table
    for label, anchor in (("Dateien hochladen", "hochladen"), ("Ordner anlegen", "ordner-neu")):
        fold = f'<details class="create-fold" id="{anchor}">'
        assert fold in page, label
        assert page.index(fold) < table, label
        assert f'<summary class="button">{label}</summary>' in page
    assert 'folder-tool"' not in page
    assert page.count("Der Notfall-Export enthält diesen Ordner") == 1
    # Nach dem Hochladen bleibt dessen Formular offen.
    again = client.get("/docs/view/Betrieb?msg=uploaded").text
    assert '<details class="create-fold" id="hochladen" open>' in again


def test_download_leaves_archived_documents_out(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    client.get("/docs/")
    doc = DocRepository(w.database).by_path("Betrieb/Notfall/Wiederanlauf.md")
    assert doc is not None
    data = {"csrf_token": token, "on": "1"}
    assert (
        client.post(f"/docs/archive/{doc.id}", data=data, follow_redirects=False).status_code == 303
    )
    names = zipfile.ZipFile(io.BytesIO(client.get("/docs/export/Betrieb").content)).namelist()
    assert "Betrieb/Notfall/Wiederanlauf.md" not in names
    assert "Betrieb/Notfall/Stromlaufplan.pdf" in names


# --- Täglich --------------------------------------------------------------------------------


def daily(tmp_path: Path, target: Path):
    store = tree(tmp_path)
    assert store.root is not None
    env = {**base_env(tmp_path), "DOCS_ROOT": str(store.root), "DOCS_EXPORT_DIR": str(target)}
    settings = load_settings(env)
    database = Database(settings.database_path)
    database.migrate()
    return docs_app.create_app(settings, database, server_products=lambda: [])


def test_daily_export_writes_one_archive_per_team_once_a_day(tmp_path: Path) -> None:
    target = tmp_path / "notfall"
    target.mkdir()
    app = daily(tmp_path, target)
    assert app.state.export_job() == 2
    assert sorted(item.name for item in target.iterdir()) == ["Betrieb.zip", "Netz.zip"]
    assert PAGE in zipfile.ZipFile(target / "Betrieb.zip").namelist()
    assert app.state.export_job() == 0
    assert app.state.export_job(force=True) == 2


def test_daily_export_refuses_a_target_inside_the_documents(tmp_path: Path) -> None:
    target = tmp_path / "doku" / "Export"
    app = daily(tmp_path, target)
    target.mkdir()
    assert app.state.export_job() == 0
    assert list(target.iterdir()) == []


def test_daily_export_waits_for_a_missing_target(tmp_path: Path) -> None:
    app = daily(tmp_path, tmp_path / "fehlt")
    assert app.state.export_job() == 0


def test_export_dir_must_be_absolute(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="DOCS_EXPORT_DIR"):
        load_settings({**base_env(tmp_path), "DOCS_EXPORT_DIR": "notfall"})


def test_care_list_shows_the_state_of_the_daily_export(tmp_path: Path) -> None:
    store = tree(tmp_path)
    target = tmp_path / "notfall"
    target.mkdir()
    env = {**base_env(tmp_path), "DOCS_ROOT": str(store.root), "DOCS_EXPORT_DIR": str(target)}
    with make_client(load_settings(env)) as client:
        assert login(client).status_code == 303
        care = client.get("/docs/care").text
        assert "Täglicher Notfall-Export" in care
        assert "noch kein Export" in care
        assert "Der Export läuft nicht" not in care


def test_care_list_is_silent_without_a_target(world: tuple[TestClient, World]) -> None:
    client, _w = world
    as_user(client, "anna")
    assert "Täglicher Notfall-Export" not in client.get("/docs/care").text

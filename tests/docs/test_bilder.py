"""Seit 3.53.0: Bilder im Editor hochladen (Knopf, Strg+V, Ziehen) und über ``#Bilder/`` aus
der Ablage wählen. Eingefügt wird Markdown mit einem Pfad relativ zum Dokument."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.store import (
    MAX_IMAGE_BYTES,
    Store,
    StoreError,
    image_kind,
    image_name,
)
from infraportal.docs.web.image_upload import relative, snippet

from .test_dokumente import EDIT, World, as_user
from .test_dokumente import world as world

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
UPLOAD = "/docs/upload/Betrieb/Notfall/Wiederanlauf.md"
FOLDERS = "/docs/image-folders/Betrieb/Notfall/Wiederanlauf.md"
IMAGES = "/docs/images/Betrieb/Notfall/Wiederanlauf.md"


def send(
    client: TestClient, token: str, name: str, data: bytes, folder: str = "", target: str = UPLOAD
):
    return client.post(
        target,
        data={"csrf_token": token, "folder": folder},
        files={"file": (name, data, "application/octet-stream")},
        headers={"Accept": "application/json"},
    )


# --- Ablage ---------------------------------------------------------------------------------


def test_image_kind_comes_from_the_content() -> None:
    assert image_kind(PNG) == ".png"
    assert image_kind(JPEG) == ".jpg"
    assert image_kind(b"GIF89a....") == ".gif"
    assert image_kind(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == ".webp"
    assert image_kind(b"<svg onload=alert(1)>") is None
    assert image_kind(b"<html>") is None


@pytest.mark.parametrize(
    ("raw", "data", "expected"),
    [
        ("Plan.png", PNG, "Plan.png"),
        ("Foto.JPEG", JPEG, "Foto.jpeg"),
        ("Foto.jpg", PNG, "Foto.png"),
        ("C:\\Users\\x\\Schrank: links?.png", PNG, "Schrank- links-.png"),
        ("image.png", PNG, "Bild 2026-12-10 0715.png"),
        ("", JPEG, "Bild 2026-12-10 0715.jpg"),
        ("...versteckt.png", PNG, "versteckt.png"),
        ("Plan.html", PNG, "Plan.png"),
    ],
)
def test_image_name_is_cleaned_and_fits_the_content(raw: str, data: bytes, expected: str) -> None:
    assert image_name(raw, data, "Bild 2026-12-10 0715") == expected


def test_image_name_refuses_what_is_no_image() -> None:
    with pytest.raises(StoreError, match="kein Bild"):
        image_name("Plan.png", b"<svg/>", "Bild")


def test_add_image_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "Betrieb").mkdir()
    store = Store(str(tmp_path))
    first = store.add_image(("Betrieb",), "Plan.png", PNG)
    second = store.add_image(("Betrieb",), "Plan.png", PNG + b"x")
    assert first == ("Betrieb", "Plan.png")
    assert second == ("Betrieb", "Plan (2).png")
    assert (tmp_path / "Betrieb" / "Plan.png").read_bytes() == PNG
    with pytest.raises(StoreError, match="größer"):
        store.add_image(("Betrieb",), "Gross.png", PNG + b"\x00" * MAX_IMAGE_BYTES)


def test_relative_paths_and_markdown() -> None:
    base = ("Betrieb", "Notfall")
    assert relative(base, ("Betrieb", "Notfall", "Bilder", "a.png")) == "Bilder/a.png"
    assert relative(base, ("Betrieb", "Netzplan.png")) == "../Netzplan.png"
    assert relative(base, ("Betrieb", "Strom", "Bilder", "b.png")) == "../Strom/Bilder/b.png"
    assert (
        snippet(base, ("Betrieb", "Notfall", "Bilder", "Plan (2) [alt].png"))
        == "![Plan (2) (alt)](Bilder/Plan%20%282%29%20[alt].png)"
    )
    assert snippet(base, ("Betrieb", "Notfall", "Bilder", "Größe 100%.png")) == (
        "![Größe 100%](Bilder/Größe%20100%25.png)"
    )


# --- Oberfläche -----------------------------------------------------------------------------


def test_editor_offers_the_image_tools(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "anna")
    page = client.get(EDIT).text
    assert "data-image-toggle" in page
    assert 'data-upload="/docs/upload/Betrieb/Notfall/Wiederanlauf.md"' in page
    assert 'data-images="/docs/images/Betrieb/Notfall/Wiederanlauf.md"' in page
    assert "/static/images.js" in page
    assert "#Bilder/" in page


def test_upload_lands_in_the_images_folder_next_to_the_document(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = send(client, token, "Schrank vorne.png", PNG)
    assert answer.status_code == 201, answer.text
    assert answer.json() == {
        "markdown": "![Schrank vorne](Bilder/Schrank%20vorne.png)",
        "path": "Betrieb/Notfall/Bilder/Schrank vorne.png",
    }
    assert (w.root / "Betrieb" / "Notfall" / "Bilder" / "Schrank vorne.png").read_bytes() == PNG
    again = send(client, token, "Schrank vorne.png", PNG)
    assert again.json()["path"] == "Betrieb/Notfall/Bilder/Schrank vorne (2).png"
    # Die Seite des Dokuments zeigt das Bild, sobald der Verweis im Text steht.
    text = "# Wiederanlauf\n\nVorher " + answer.json()["markdown"] + " nachher.\n"
    w.store.save(("Betrieb", "Notfall", "Wiederanlauf.md"), text, "anna")
    page = client.get("/docs/view/Betrieb/Notfall/Wiederanlauf.md").text
    assert 'src="/docs/raw/Betrieb/Notfall/Bilder/Schrank%20vorne.png"' in page


def test_upload_into_a_chosen_folder_of_the_same_team(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = send(client, token, "Plan.jpg", JPEG, folder="Betrieb")
    assert answer.status_code == 201
    assert answer.json()["markdown"] == "![Plan](../Plan.jpg)"
    assert (w.root / "Betrieb" / "Plan.jpg").exists()
    other_team = send(client, token, "Plan.jpg", JPEG, folder="Netz")
    assert other_team.status_code == 422
    assert "Sachgebiet" in other_team.json()["error"]
    missing = send(client, token, "Plan.jpg", JPEG, folder="Betrieb/Gibtsnicht")
    assert missing.status_code == 422
    assert not (w.root / "Betrieb" / "Gibtsnicht").exists()
    escape = send(client, token, "Plan.jpg", JPEG, folder="Betrieb/../Netz")
    assert escape.status_code == 422


def test_upload_refuses_what_is_no_image_and_needs_token_and_rights(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    fake = send(client, token, "Plan.png", b"<html><script>alert(1)</script>")
    assert fake.status_code == 422
    assert "kein Bild" in fake.json()["error"]
    assert send(client, "falsch", "Plan.png", PNG).status_code == 403
    viewer = as_user(client, "bert")
    assert send(client, viewer, "Plan.png", PNG).status_code == 403
    carla = as_user(client, "carla")
    assert send(client, carla, "Plan.png", PNG).status_code == 404
    assert not (w.root / "Betrieb" / "Notfall" / "Bilder").exists()


def test_too_large_upload_is_refused(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    answer = send(client, token, "Gross.png", PNG + b"\x00" * MAX_IMAGE_BYTES)
    assert answer.status_code == 413
    assert not (w.root / "Betrieb" / "Notfall" / "Bilder" / "Gross.png").exists()


def test_folder_list_offers_the_images_folder_as_new(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "anna")
    body = client.get(FOLDERS).json()
    assert body["default"] == "Betrieb/Notfall/Bilder"
    paths = {item["path"]: item["new"] for item in body["folders"]}
    assert paths == {"Betrieb": False, "Betrieb/Notfall": False, "Betrieb/Notfall/Bilder": True}


def test_image_search_finds_by_path_and_puts_near_ones_first(
    world: tuple[TestClient, World],
) -> None:
    client, w = world
    token = as_user(client, "anna")
    (w.root / "Betrieb" / "Strom").mkdir()
    (w.root / "Betrieb" / "Strom" / "Zaehler.png").write_bytes(PNG)
    (w.root / "Netz" / "Netzplan.png").write_bytes(PNG)
    send(client, token, "Notstrom.png", PNG)
    items = client.get(IMAGES).json()["items"]
    assert [item["title"] for item in items] == ["Notstrom.png", "Schaltschrank.png", "Zaehler.png"]
    assert items[0]["token"] == "![Notstrom](Bilder/Notstrom.png)"
    assert items[2]["token"] == "![Zaehler](../Strom/Zaehler.png)"
    assert items[2]["detail"] == "Betrieb/Strom"
    found = client.get(IMAGES, params={"q": "strom/z"}).json()["items"]
    assert [item["title"] for item in found] == ["Zaehler.png"]
    as_user(client, "bert")
    assert client.get(IMAGES).status_code == 403
    assert client.get(FOLDERS).status_code == 403

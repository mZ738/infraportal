"""Zeichnungen (draw.io) im Editor der Dokumentation."""

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.drawing_text import drawing_text
from infraportal.docs.markdown import render
from infraportal.drawio import find_drawio, is_drawing

from .test_dokumente import EDIT, World, as_user
from .test_dokumente import world as world
from .test_pflege import with_approval

URL = "/docs/drawing/Betrieb/Notfall/Wiederanlauf.md"
FOLDER = ("Betrieb", "Notfall", "Bilder")


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(text: bytes = b"mxfile\x00%3Cmxfile%3E") -> bytes:
    head = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    return b"\x89PNG\r\n\x1a\n" + head + chunk(b"tEXt", text) + chunk(b"IEND", b"")


def send(client: TestClient, token: str, data: bytes, **fields: str):
    return client.post(
        URL,
        data={"csrf_token": token, **fields},
        files={"file": ("zeichnung.png", data, "image/png")},
    )


@pytest.fixture
def drawio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "drawio"
    folder.mkdir()
    (folder / "VERSION").write_text("1.2.3\n", encoding="ascii")
    (folder / "index.html").write_text("<!DOCTYPE html><title>draw</title>", encoding="utf-8")
    monkeypatch.setenv("DRAWIO_DIR", str(folder))
    return folder


def test_only_a_png_with_the_embedded_file_is_a_drawing() -> None:
    assert is_drawing(png())
    assert not is_drawing(png(b"Comment\x00mxfile"))
    assert not is_drawing(b"mxfile\x00")
    assert not is_drawing(png()[:30])


def test_a_folder_without_version_is_not_used(drawio: Path) -> None:
    found = find_drawio()
    assert found is not None
    assert found.version == "1.2.3"
    (drawio / "VERSION").write_text("../x", encoding="ascii")
    assert find_drawio() != found


def test_the_program_runs_in_a_frame_of_its_own(
    drawio: Path, world: tuple[TestClient, World]
) -> None:
    client, _ = world
    as_user(client, "anna")
    assert 'data-drawio="1.2.3"' in client.get(EDIT).text
    page_policy = client.get(EDIT).headers
    # Der Rahmen schickt keine Sitzung mit.
    client.cookies.clear()
    answer = client.get("/-/static/drawio/1.2.3/index.html", follow_redirects=False)
    assert answer.status_code == 200
    policy = answer.headers["content-security-policy"]
    assert "sandbox allow-scripts" in policy
    assert "allow-same-origin" not in policy
    assert "unsafe-eval" not in policy
    assert answer.headers["x-frame-options"] == "SAMEORIGIN"
    # Die Seiten des Portals bleiben, wie sie sind.
    page = page_policy
    assert "unsafe-inline" not in page["content-security-policy"]
    assert page["x-frame-options"] == "DENY"


def test_without_the_files_there_is_no_button(world: tuple[TestClient, World]) -> None:
    client, _ = world
    as_user(client, "anna")
    assert "data-drawing" not in client.get(EDIT).text


def test_new_drawing_then_a_new_state(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    first = send(client, token, png(), name="Netz Plan")
    assert first.status_code == 201
    assert first.json()["markdown"] == "![Netz Plan](Bilder/Netz%20Plan.drawio.png)"
    # Ein zweiter gleicher Name ersetzt nichts.
    again = send(client, token, png(), name="Netz Plan").json()
    assert again["src"] == "Bilder/Netz%20Plan%20%282%29.drawio.png"

    src = first.json()["src"]
    loaded = client.get(URL, params={"src": src}).json()
    assert loaded["title"] == "Netz Plan"
    changed = png(b"mxfile\x00neu")
    answer = send(client, token, changed, src=src, digest=loaded["digest"])
    assert answer.status_code == 200
    assert not answer.json()["new"]
    target = (*FOLDER, "Netz Plan.drawio.png")
    assert w.root.joinpath(*target).read_bytes() == changed
    kept = w.root / "Betrieb" / "_Versionen" / "Notfall" / "Bilder" / "Netz Plan.drawio.png"
    assert sorted(p.read_bytes() for p in kept.iterdir()) == sorted([png(), changed])
    # Der alte Stand ist überholt: Nichts wird überschrieben.
    stale = send(client, token, png(b"mxfile\x00alt"), src=src, digest=loaded["digest"])
    assert stale.status_code == 409
    assert w.root.joinpath(*target).read_bytes() == changed


def test_approval_leaves_the_visible_drawing_alone(world: tuple[TestClient, World]) -> None:
    client, w = world
    token = as_user(client, "anna")
    src = send(client, token, png(), name="Plan").json()["src"]
    digest = client.get(URL, params={"src": src}).json()["digest"]
    with_approval(w)
    token = as_user(client, "emil")
    answer = send(client, token, png(b"mxfile\x00neu"), src=src, digest=digest)
    assert answer.status_code == 201
    assert answer.json()["src"] == "Bilder/Plan%20%282%29.drawio.png"
    assert w.root.joinpath(*FOLDER, "Plan.drawio.png").read_bytes() == png()


@pytest.mark.parametrize(
    "src",
    ["../../Netz/x.drawio.png", "../../../x.drawio.png", "Schaltschrank.png", "/Netz/x.drawio.png"],
)
def test_only_drawings_of_the_same_team(world: tuple[TestClient, World], src: str) -> None:
    client, w = world
    (w.root / "Netz" / "x.drawio.png").write_bytes(png())
    token = as_user(client, "anna")
    assert client.get(URL, params={"src": src}).status_code == 404
    assert send(client, token, png(), src=src, digest="x").status_code == 404
    assert (w.root / "Netz" / "x.drawio.png").read_bytes() == png()


def test_who_may_not_write_or_sends_something_else(world: tuple[TestClient, World]) -> None:
    client, _ = world
    token = as_user(client, "anna")
    assert send(client, token, b"\x89PNG\r\n\x1a\n", name="x").status_code == 422
    assert send(client, "falsch", png(), name="x").status_code == 403
    token = as_user(client, "bert")
    assert send(client, token, png(), name="x").status_code == 403
    token = as_user(client, "carla")
    assert send(client, token, png(), name="x").status_code == 404


def drawn(xml: str) -> bytes:
    return png(b"mxfile\x00" + quote(xml, safe="").encode())


PAGE = (
    '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" '
    'value="lb01.example.org&lt;br&gt;10.0.10.5"/>'
    '<mxCell id="2" value="HTTPS 443" edge="1"/><mxCell id="3" value="Prüfen &amp;amp; sichern"/>'
    '<UserObject label="&lt;b&gt;Süd&lt;/b&gt;" id="4"><mxCell/></UserObject></root></mxGraphModel>'
)
LABELS = "lb01.example.org 10.0.10.5\nHTTPS 443\nPrüfen & sichern\nSüd"


def test_labels_come_from_the_drawing_itself() -> None:
    assert drawing_text(drawn(f"<mxfile><diagram>{PAGE}</diagram></mxfile>")) == LABELS
    pack = zlib.compressobj(wbits=-15)
    packed = pack.compress(quote(PAGE, safe="").encode()) + pack.flush()
    page = f'<diagram name="Netz">{base64.b64encode(packed).decode()}</diagram>'
    assert drawing_text(drawn(f"<mxfile>{page}</mxfile>")) == LABELS
    two = drawing_text(drawn(f"<mxfile>{page}{page.replace('Netz', 'Strom')}</mxfile>"))
    assert two == f"Netz\n{LABELS}\nStrom"


@pytest.mark.parametrize(
    "xml",
    [
        "kein XML",
        '<!DOCTYPE x [<!ENTITY a "b">]><mxfile><mxCell value="&a;"/></mxfile>',
        "<mxfile><diagram>%%%</diagram></mxfile>",
    ],
)
def test_an_unreadable_drawing_has_no_labels(xml: str) -> None:
    assert drawing_text(drawn(xml)) == ""


def test_a_saved_drawing_is_found_at_once(world: tuple[TestClient, World]) -> None:
    client, _ = world
    token = as_user(client, "anna")
    data = drawn(f"<mxfile><diagram>{PAGE}</diagram></mxfile>")
    src = send(client, token, data, name="Netz").json()["src"]
    assert "Netz.drawio.png" in client.get("/docs/search", params={"q": "lb01.example.org"}).text
    digest = client.get(URL, params={"src": src}).json()["digest"]
    changed = drawn('<mxfile><mxCell value="lb02.example.net"/></mxfile>')
    assert send(client, token, changed, src=src, digest=digest).status_code == 200
    assert "Netz.drawio.png" in client.get("/docs/search", params={"q": "lb02.example.net"}).text
    assert (
        "Netz.drawio.png" not in client.get("/docs/search", params={"q": "lb01.example.org"}).text
    )
    page = client.get("/docs/view/Betrieb/Notfall/Bilder/Netz.drawio.png").text
    assert "Beschriftungen der Zeichnung" in page


def test_a_drawing_is_shown_at_half_its_pixels() -> None:
    page = str(render("![a](a.drawio.png) ![b](b.png)", image=lambda target: f"/raw/{target}").html)
    assert page.count('class="drawing"') == 1

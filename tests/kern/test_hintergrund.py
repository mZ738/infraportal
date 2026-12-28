"""Seit 3.53.0: Hintergrundbild je Design.

Die Verwaltung setzt je Design (Hell, Grau, Dunkel) ein Standardbild; jeder
Benutzer nimmt das Bild der Verwaltung oder keins. Dazu drei mitgelieferte Bilder. Vorgabe nach
dem Update: Verwaltung kein Bild, Benutzer „Bild der Verwaltung“.
"""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.backgrounds import BACKGROUND_THEMES, BUNDLED_DIR, MAX_BACKGROUND_BYTES

from ..conftest import base_env, csrf_from, login
from .test_app_auswahl import host_client

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "skripte" / "hintergruende.py"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with host_client(env) as client:
        login(client)
        yield client


def save(client: TestClient, files: dict[str, tuple[str, bytes, str]] | None = None, **sources):
    token = csrf_from(client.get("/admin/settings").text)
    data = {"csrf_token": token}
    data.update({f"source_{theme}": sources.get(theme, "none") for theme in BACKGROUND_THEMES})
    return client.post(
        "/admin/settings/background",
        data=data,
        files={f"file_{theme}": item for theme, item in (files or {}).items()} or None,
        follow_redirects=False,
    )


def data_bg(html: str) -> str | None:
    tag = re.search(r'<html lang="de"[^>]*>', html)
    assert tag is not None
    found = re.search(r' data-bg="([^"]*)"', tag.group(0))
    return found.group(1) if found else None


def test_after_the_update_nothing_changes(admin: TestClient) -> None:
    assert data_bg(admin.get("/").text) is None
    account = admin.get("/account").text
    assert 'name="background" value="" checked' in account
    assert 'name="background" value="none"' in account
    assert "Die Verwaltung hat noch kein Bild festgelegt." in account
    settings = admin.get("/admin/settings").text
    assert 'id="hintergrund"' in settings
    for theme in BACKGROUND_THEMES:
        assert f'name="source_{theme}" value="none" checked' in settings
    assert admin.get("/-/background/light").status_code == 404


def test_the_admin_sets_images_and_every_page_carries_them(admin: TestClient) -> None:
    answer = save(admin, files={"dark": ("bild.png", PNG, "image/png")}, light="bundled")
    assert answer.headers["location"] == "/admin/settings?msg=background_saved#hintergrund"
    for path in ("/", "/account", "/tickets/", "/certmanager/"):
        assert data_bg(admin.get(path).text) == "light dark", path
    light = admin.get("/-/background/light")
    assert light.status_code == 200
    assert light.headers["content-type"].startswith("image/svg+xml")
    assert light.headers["cache-control"] == "private, no-cache"
    again = admin.get("/-/background/light", headers={"if-none-match": light.headers["etag"]})
    assert again.status_code == 304
    dark = admin.get("/-/background/dark")
    assert dark.content == PNG
    assert dark.headers["content-type"] == "image/png"
    assert admin.get("/-/background/grey").status_code == 404
    assert admin.get("/-/background/pink").status_code == 404
    settings = admin.get("/admin/settings").text
    assert 'name="source_light" value="bundled" checked' in settings
    assert 'name="source_dark" value="custom" checked' in settings
    assert "Ein Bild hat die Verwaltung festgelegt für: Hell, Dunkel." in admin.get("/account").text
    # „Eigenes Bild“ ohne neue Datei behält das bisherige.
    assert save(admin, light="bundled", dark="custom").status_code == 303
    assert admin.get("/-/background/dark").content == PNG
    assert (
        "msg=settings_unchanged" in save(admin, light="bundled", dark="custom").headers["location"]
    )
    # Kein Bild: wieder wie vorher.
    save(admin)
    assert data_bg(admin.get("/").text) is None


def test_a_user_can_switch_the_image_off(admin: TestClient) -> None:
    save(admin, light="bundled", grey="bundled", dark="bundled")
    token = csrf_from(admin.get("/account").text)
    off = admin.post(
        "/account/theme",
        data={"csrf_token": token, "theme": "dark", "background": "none"},
        follow_redirects=False,
    )
    assert off.headers["location"] == "/account?msg=theme_saved#darstellung"
    assert data_bg(admin.get("/").text) is None
    assert data_bg(admin.get("/tickets/").text) is None
    assert 'name="background" value="none" checked' in admin.get("/account").text
    # Ohne Feld (altes Formular) bleibt die Wahl.
    admin.post("/account/theme", data={"csrf_token": token, "theme": "dark"})
    assert data_bg(admin.get("/").text) is None
    admin.post("/account/theme", data={"csrf_token": token, "theme": "dark", "background": ""})
    assert data_bg(admin.get("/").text) == "light grey dark"
    bad = admin.post("/account/theme", data={"csrf_token": token, "theme": "", "background": "x"})
    assert bad.status_code == 400


@pytest.mark.parametrize(
    ("files", "sources", "message"),
    [
        ({"light": ("a.txt", b"kein bild", "text/plain")}, {"light": "custom"}, "invalid"),
        ({"light": ("a.svg", b"<svg xmlns='x'/>", "image/svg+xml")}, {}, "invalid"),
        ({}, {"grey": "custom"}, "missing"),
        (
            {"dark": ("a.png", PNG + b"\x00" * MAX_BACKGROUND_BYTES, "image/png")},
            {"dark": "custom"},
            "too_large",
        ),
    ],
)
def test_bad_uploads_change_nothing(
    admin: TestClient,
    files: dict[str, tuple[str, bytes, str]],
    sources: dict[str, str],
    message: str,
) -> None:
    save(admin, light="bundled")
    answer = save(admin, files=files, **sources)
    assert answer.headers["location"] == f"/admin/settings?msg=background_{message}#hintergrund"
    assert data_bg(admin.get("/").text) == "light"


def test_images_only_for_signed_in_users_and_changes_only_by_admins(
    env: dict[str, str], admin: TestClient
) -> None:
    save(admin, light="bundled")
    with host_client(env) as anonymous:
        assert anonymous.get("/-/background/light", follow_redirects=False).status_code != 200
        answer = anonymous.post(
            "/admin/settings/background", data={"source_light": "none"}, follow_redirects=False
        )
        assert answer.status_code in {303, 403}
    assert data_bg(admin.get("/").text) == "light"
    token = csrf_from(admin.get("/admin/settings").text)
    forged = admin.post(
        "/admin/settings/background",
        data={"csrf_token": "x" + token, **{f"source_{t}": "none" for t in BACKGROUND_THEMES}},
    )
    assert forged.status_code == 403


def test_the_stylesheet_and_the_bundled_images_match(admin: TestClient) -> None:
    css = admin.get("/-/static/base.css").text
    for theme in BACKGROUND_THEMES:
        assert (
            f'[data-bg~="{theme}"] body {{ background-image: url("/-/background/{theme}"); }}'
            in css
        )
    spec = importlib.util.spec_from_file_location("hintergruende", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for palette in module.PALETTES:
        shipped = (BUNDLED_DIR / f"{palette.name}.svg").read_text(encoding="utf-8")
        assert shipped == module.render(palette), palette.name
        assert "<script" not in shipped
    assert {p.name for p in module.PALETTES} == set(BACKGROUND_THEMES)


def test_a_user_can_choose_the_bundled_image(admin: TestClient) -> None:
    """Im Konto drei Möglichkeiten, auch ohne Bild der Verwaltung."""
    account = admin.get("/account").text
    assert 'name="background" value="bundled"' in account
    token = csrf_from(account)
    admin.post(
        "/account/theme", data={"csrf_token": token, "theme": "grey", "background": "bundled"}
    )
    for path in ("/", "/tickets/"):
        html = admin.get(path).text
        assert data_bg(html) == "light grey dark", path
        assert 'data-bg-src="bundled"' in html, path
    assert admin.get("/-/static/backgrounds/grey.svg").status_code == 200
    css = admin.get("/-/static/base.css").text
    for theme in BACKGROUND_THEMES:
        assert f'url("/-/static/backgrounds/{theme}.svg")' in css
    # Bild der Verwaltung ohne Festlegung: kein Bild, auch kein data-bg-src.
    admin.post("/account/theme", data={"csrf_token": token, "theme": "grey", "background": ""})
    html = admin.get("/").text
    assert data_bg(html) is None
    assert "data-bg-src" not in html

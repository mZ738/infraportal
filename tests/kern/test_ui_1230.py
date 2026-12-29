"""Gemeinsame Grundlage der Oberfläche (1.23.0): base.css, Leiste, Caching, Kopfleiste."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from infraportal import __version__

from ..conftest import login


def _asset_urls(html: str) -> list[str]:
    return re.findall(r'(?:href|src)="(/[^"]+\?v=[^"]+)"', html)


def test_every_area_loads_base_css_and_shared_bar(logged_in: TestClient) -> None:
    for path in ("/", "/admin/users", "/certmanager/", "/firewall/", "/adperm/"):
        page = logged_in.get(path).text
        assert '<link rel="stylesheet" href="/-/static/base.css?v=' in page, path
        assert '<a class="skip-link" href="#inhalt">' in page, path
        assert 'id="inhalt"' in page, path
        assert page.count('class="portalbar"') == 1, path


def test_versioned_static_files_are_cached_long(logged_in: TestClient) -> None:
    urls = _asset_urls(logged_in.get("/adperm/").text)
    assert any("/adperm/static/" in u for u in urls) or any("/-/static/" in u for u in urls)
    for url in urls:
        response = logged_in.get(url)
        assert response.status_code == 200, url
        assert response.headers["cache-control"] == "public, max-age=31536000, immutable", url


def test_static_without_version_is_revalidated(client: TestClient) -> None:
    response = client.get("/-/static/base.css")
    assert response.headers["cache-control"] == "no-cache"
    # Statische Dateien der Anwendungen nur nach Anmeldung; die Umleitung wird nie gespeichert.
    gone = client.get("/adperm/static/style.css", follow_redirects=False)
    assert gone.status_code == 303
    assert gone.headers["cache-control"] == "no-store"
    assert login(client).status_code == 303
    for url in ("/adperm/static/style.css", "/certmanager/static/style.css"):
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.headers["cache-control"] == "no-cache", url


def test_login_page_does_not_reveal_version(client: TestClient) -> None:
    page = client.get("/login").text
    assert __version__ not in page
    assert "/-/static/base.css?v=" in page


def test_hidden_attribute_wins_over_button_display(client: TestClient) -> None:
    base = client.get("/-/static/base.css").text
    assert "[hidden] { display: none !important; }" in base


def test_topbar_names_the_area(logged_in: TestClient) -> None:
    def brand(path: str) -> str:
        return re.search(r'<a class="brand" href="/">([^<]+)</a>', logged_in.get(path).text).group(
            1
        )

    assert brand("/admin/audit") == "Verwaltung"
    assert brand("/suggestions") == "Vorschlagslisten"
    assert brand("/account") == "Konto"
    assert brand("/") != "Verwaltung"


def test_main_action_hidden_on_its_own_page(logged_in: TestClient) -> None:
    assert ">Regeln anlegen</a>" in logged_in.get("/firewall/").text
    assert ">Regeln anlegen</a>" not in logged_in.get("/firewall/rules/new").text
    assert ">Server anlegen</a>" not in logged_in.get("/systems/servers/new?back=firewall").text
    assert ">Hochladen</a>" not in logged_in.get("/certmanager/certificates/new").text


def test_admin_pages_share_one_heading(logged_in: TestClient) -> None:
    for path in (
        "/admin/users",
        "/admin/audit",
        "/admin/adperm",
        "/admin/users/sessions?username=admin",
    ):
        assert "<h1>Verwaltung</h1>" in logged_in.get(path).text, path


def test_settings_save_button_sits_in_last_card(tmp_path: Path) -> None:
    from ..conftest import base_env
    from .test_settings_home import host_client

    with host_client(base_env(tmp_path)) as client:
        assert login(client).status_code == 303
        page = client.get("/admin/settings").text
    assert "<h1>Verwaltung</h1>" in page
    footer = page.index('<div class="card-footer">')
    assert page.index('<button type="submit" class="button primary">Speichern</button>') > footer
    # Nach der Fußzeile folgt keine weitere Einstellungskarte mehr.
    assert (
        page.count('<section class="card">', footer) == 0
        or "<h2>" not in page[footer : page.index("</form>", footer)]
    )


def test_success_messages_are_green(logged_in: TestClient) -> None:
    page = logged_in.get("/admin/users?msg=user_added").text
    assert '<p class="flash success" role="status">Der Benutzer wurde angelegt.</p>' in page

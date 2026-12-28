"""Auswahl der Anwendungen, Anmeldung vor den Modulen, Querverweise."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from infraportal.config import CERTIFICATES_APP, FIREWALL_APP, Settings, load_settings
from infraportal.env import ConfigError

from ..certificates.conftest import make_bundle
from ..conftest import base_env, csrf_from, login, make_client, register_servers


def create_server(client: TestClient, **fields: str):
    # Über die Adresse des Firewall-Managements: Läuft Server / Systeme, leitet sie dorthin
    # weiter (seit 2.5.0), sonst hängt das Formular im Firewall-Management selbst.
    page = client.get("/firewall/servers/new")
    data = {
        "name": "web01.example.org",
        "ip_address": "10.0.10.5",
        "network": "10.0.10.0/24",
        "vlan": "",
        "products": "",
        "team": "Betrieb",
        "description": "",
        "csrf_token": csrf_from(page.text),
    }
    data.update(fields)
    response = client.post("/firewall/servers/new", data=data, follow_redirects=False)
    if response.status_code == 307:
        response = client.post(response.headers["location"], data=data, follow_redirects=False)
    return response


def upload_certificate(client: TestClient, *, serial: int = 1, **fields: str) -> str:
    """Lädt ein Zertifikat hoch; liefert die Adresse der Detailseite."""
    page = client.get("/certmanager/certificates/new")
    preview = client.post(
        "/certmanager/certificates/preview",
        data={"csrf_token": csrf_from(page.text)},
        files={"file": ("c.pem", make_bundle(serial=serial).leaf_pem, "application/x-pem-file")},
        follow_redirects=False,
    )
    review_url = preview.headers["location"]
    review = client.get(review_url)
    if fields.get("system"):
        register_servers(client, fields["system"])
    done = client.post(
        review_url,
        data={"csrf_token": csrf_from(review.text), "team": "Betrieb", **fields},
        follow_redirects=False,
    )
    return done.headers["location"].split("?")[0]


# --- Auswahl der Anwendungen ----------------------------------------------------------------


def test_all_apps_enabled_by_default(tmp_path) -> None:
    settings = load_settings(base_env(tmp_path))
    assert settings.enabled_apps == (
        CERTIFICATES_APP,
        FIREWALL_APP,
        "adperm",
        "systems",
        "software",
        "monitoring",
        "vulnerabilities",
        "sap",
        "tickets",
        "adcompare",
        "ticketboard",
        "adwatch",
        "reports",
        "automic",
        "licenses",
        "tasks",
        "docs",
        "git",
        "sappackages",
    )


def test_enabled_apps_are_parsed(tmp_path) -> None:
    env = {**base_env(tmp_path), "ENABLED_APPS": " firewall , "}
    assert load_settings(env).enabled_apps == (FIREWALL_APP,)


@pytest.mark.parametrize(("raw", "message"), [("dns", "unbekannt dns"), (",", "mindestens eine")])
def test_invalid_enabled_apps(tmp_path, raw: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings({**base_env(tmp_path), "ENABLED_APPS": raw})


def test_deselected_app_is_not_reachable_or_visible(settings: Settings) -> None:
    with make_client(replace(settings, enabled_apps=(FIREWALL_APP,))) as client:
        assert login(client).status_code == 303
        home = client.get("/").text
        assert '<a class="tile" href="/firewall/">' in home
        assert "/certmanager/" not in home
        assert client.get("/firewall/").status_code == 200
        assert "/certmanager/" not in client.get("/firewall/").text
        assert client.get("/certmanager/").status_code == 404
        assert client.get("/certmanager/static/style.css").status_code == 404


def test_enabling_app_later_finds_its_tables(settings: Settings) -> None:
    with make_client(replace(settings, enabled_apps=(FIREWALL_APP,))) as client:
        assert login(client).status_code == 303
    with make_client(settings) as client:
        assert login(client).status_code == 303
        assert client.get("/certmanager/").status_code == 200


# --- Anmeldung vor den Modulen --------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "next_path"),
    [
        ("/firewall/", "%2Ffirewall%2F"),
        ("/firewall/servers/1?x=1", "%2Ffirewall%2Fservers%2F1%3Fx%3D1"),
        ("/certmanager/", "%2Fcertmanager%2F"),
        ("/certmanager/static/style.css", "%2Fcertmanager%2Fstatic%2Fstyle.css"),
    ],
)
def test_modules_require_login(client: TestClient, path: str, next_path: str) -> None:
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/login?next={next_path}"


def test_post_without_session_returns_to_module(client: TestClient) -> None:
    response = client.post("/firewall/servers/new", data={}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Ffirewall%2F"


def test_app_path_without_slash_redirects(client: TestClient) -> None:
    response = client.get("/firewall", follow_redirects=False)
    assert response.status_code == 308
    assert response.headers["location"] == "/firewall/"


def test_logged_in_user_sees_tab_bar_and_is_recorded(logged_in: TestClient) -> None:
    page = logged_in.get("/firewall/").text
    assert 'href="/certmanager/"' in page
    assert 'action="/logout"' in page
    assert 'user-label">: admin</span></a>' in page
    assert 'action="/firewall/logout"' not in page


def test_logout_ends_access_to_modules(logged_in: TestClient) -> None:
    page = logged_in.get("/firewall/")
    logged_in.post("/logout", data={"csrf_token": csrf_from(page.text)})
    assert logged_in.get("/firewall/", follow_redirects=False).status_code == 303


def test_module_form_uses_portal_csrf(logged_in: TestClient) -> None:
    denied = create_server(logged_in, csrf_token="falsch")
    assert denied.status_code == 403
    assert create_server(logged_in).status_code == 303


def test_module_error_page_keeps_tab_bar(logged_in: TestClient) -> None:
    response = logged_in.get("/firewall/servers/999")
    assert response.status_code == 404
    assert 'action="/logout"' in response.text


def test_removed_login_routes_do_not_exist(logged_in: TestClient) -> None:
    assert logged_in.get("/firewall/login").status_code == 404
    assert logged_in.get("/certmanager/login").status_code == 404
    assert logged_in.get("/firewall/suggestions").status_code == 404
    assert logged_in.get("/firewall/api/v1/lookup").status_code == 404


def test_static_cache_headers(logged_in: TestClient) -> None:
    for path in ("/firewall/static/style.css", "/certmanager/static/style.css"):
        response = logged_in.get(path)
        assert response.status_code == 200
        assert "no-store" not in response.headers.get("cache-control", "")
    assert logged_in.get("/firewall/").headers["cache-control"] == "no-store"


def test_module_security_headers_are_kept(logged_in: TestClient) -> None:
    csp = logged_in.get("/firewall/").headers["content-security-policy"]
    assert "script-src 'self'" in csp
    # Seit 3.17.0 dürfen auch Seiten des Portals nach der Anmeldung eigene Skript-Dateien laden.
    assert "script-src 'self'" in logged_in.get("/").headers["content-security-policy"]


# --- Querverweise ---------------------------------------------------------------------------


def test_certificate_links_each_system_to_firewall(logged_in: TestClient) -> None:
    create_server(logged_in, name="web01.example.org")
    detail_url = upload_certificate(logged_in, system="web01.example.org, nicht-da.example.org")
    detail = logged_in.get(detail_url).text
    assert 'href="/firewall/servers/lookup?name=web01.example.org"' in detail
    assert "Firewall-Regeln (0)" in detail
    assert 'href="/firewall/servers/lookup?name=nicht-da.example.org"' not in detail
    assert "(im Firewall-Management nicht erfasst)" in detail


def test_server_counts_certificates_with_several_systems(logged_in: TestClient) -> None:
    location = create_server(logged_in, name="web01.example.org").headers["location"]
    upload_certificate(logged_in, serial=1, system="web01.example.org, db01.example.org")
    upload_certificate(logged_in, serial=2, system="WEB01.EXAMPLE.ORG")
    upload_certificate(logged_in, serial=3, system="web010.example.org")
    detail = logged_in.get(location).text
    assert 'href="/certmanager/?system=web01.example.org"' in detail
    assert "(2)" in detail


def test_system_filter_matches_single_entry_of_list(logged_in: TestClient) -> None:
    upload_certificate(
        logged_in, serial=1, system="web01.example.org, db01.example.org", label="beide"
    )
    upload_certificate(logged_in, serial=2, system="web010.example.org", label="anderes")
    page = logged_in.get("/certmanager/?system=DB01.EXAMPLE.ORG").text
    assert "beide" in page
    assert "anderes" not in page
    page = logged_in.get("/certmanager/?system=web01.example.org").text
    assert "beide" in page
    assert "anderes" not in page


def test_no_cross_links_when_other_app_is_off(settings: Settings) -> None:
    with make_client(replace(settings, enabled_apps=(CERTIFICATES_APP,))) as client:
        assert login(client).status_code == 303
        detail = client.get(upload_certificate(client, system="web01.example.org")).text
        assert "web01.example.org" in detail
        assert "/firewall/" not in detail
    with make_client(replace(settings, enabled_apps=(FIREWALL_APP,))) as client:
        assert login(client).status_code == 303
        location = create_server(client, name="web01.example.org").headers["location"]
        assert "/certmanager/" not in client.get(location).text


# --- Felder ---------------------------------------------------------------------------------


def test_tenant_field_on_certificate(logged_in: TestClient) -> None:
    detail_url = upload_certificate(logged_in, tenants="Mandant B; Mandant A, mandant b")
    assert '<span class="chip">Mandant B</span><span class="chip">Mandant A</span>' in (
        logged_in.get(detail_url).text
    )
    listing = logged_in.get("/certmanager/").text
    assert 'data-label="Mandant">Mandant B, Mandant A</td>' in listing
    assert "Mandant B" in logged_in.get("/certmanager/?q=Mandant+A").text


def test_tenant_list_is_sortable(logged_in: TestClient) -> None:
    upload_certificate(logged_in, serial=1, tenants="B", label="zwei")
    upload_certificate(logged_in, serial=2, tenants="A", label="eins")
    page = logged_in.get("/certmanager/?sort=tenants").text
    assert page.index("eins") < page.index("zwei")


def test_external_dependency_description(logged_in: TestClient) -> None:
    page = logged_in.get("/certmanager/certificates/new")
    preview = logged_in.post(
        "/certmanager/certificates/preview",
        data={"csrf_token": csrf_from(page.text)},
        files={"file": ("c.pem", make_bundle(serial=9).leaf_pem, "application/x-pem-file")},
        follow_redirects=False,
    )
    review = logged_in.get(preview.headers["location"]).text
    assert "von Externen genutzt oder von Externen bereitgestellt" in review


def test_firewall_uses_tenant_label(logged_in: TestClient) -> None:
    location = create_server(logged_in).headers["location"]
    page = logged_in.get(location.split("?")[0] + "/rules/edit").text
    assert "Mandant" in page


# --- Start ----------------------------------------------------------------------------------


def test_app_starts_with_scheduler_enabled(settings: Settings) -> None:
    """Wie im echten Betrieb mit Hintergrundläufen; ohne Bündel bleibt das Monitoring aus."""
    from infraportal.web import create_app

    enabled = replace(settings, certificates=replace(settings.certificates, notify_enabled=True))
    with TestClient(create_app(enabled)) as client:
        assert client.get("/healthz").text == "ok"
        assert client.get("/monitoring/", follow_redirects=False).status_code in (302, 303)


# --- Breite der Seiten -----------------------------------------------------------------------


def test_overviews_use_window_width(logged_in: TestClient) -> None:
    location = create_server(logged_in).headers["location"].split("?")[0]
    detail_url = upload_certificate(logged_in, system="web01.example.org")
    # Listen breit, Detailseiten und Formulare 1100 px (seit 1.23.0 auch das Serverdetail).
    for path in ("/certmanager/", "/firewall/", "/suggestions"):
        assert 'class="wide">' in logged_in.get(path).text, path
    for path in (detail_url, location, "/systems/servers/new?back=firewall"):
        assert '<main id="inhalt" tabindex="-1">' in logged_in.get(path).text, path
    # Die Startseite trägt seit 4.10.0 ihren Stil am <main>, bleibt aber bei 1400 px.
    home = '<main id="inhalt" tabindex="-1" class="home" data-home-style="A">'
    assert home in logged_in.get("/").text


def test_certificate_list_drops_minor_columns_first(logged_in: TestClient) -> None:
    upload_certificate(logged_in)
    page = logged_in.get("/certmanager/").text
    # Entfallen bei schmalem Fenster, zuerst die Notizen.
    assert '<th class="hide-lt-1700">Notizen</th>' in page
    assert 'data-label="Aussteller" class="hide-lt-1450"' in page
    assert 'data-label="Produkte" class="hide-lt-1250"' in page
    assert 'data-label="Sachgebiet" class="hide-lt-1050"' in page
    # Bleiben immer sichtbar und brechen nicht um.
    assert 'data-label="Gültig bis" class="nowrap"' in page
    assert 'data-label="Resttage" class="num nowrap"' in page
    assert 'data-label="Mandant">' in page
    assert '<th class="num"' in page


def test_width_rules_exist_in_both_stylesheets(logged_in: TestClient) -> None:
    # main.wide steht seit 1.26.0 zentral in base.css, nicht mehr je Anwendung.
    assert (
        "main.wide, main.wide + .portal-footer { max-width: 2400px; }"
        in logged_in.get("/-/static/base.css").text
    )
    # Seit 1.44.0 stehen die gemeinsamen Regeln in app.css, das jede Anwendung vor ihrem eigenen
    # Stylesheet lädt; geprüft wird beides zusammen.
    shared = logged_in.get("/-/static/app.css").text
    for path in ("/certmanager/static/style.css", "/firewall/static/style.css"):
        css = shared + logged_in.get(path).text
        assert "main.wide {" not in css
        for width in (1700, 1450, 1250, 1050):
            assert f".hide-lt-{width} {{ display: none; }}" in css
        # Die Kartenansicht für schmale Fenster zeigt wieder alles.
        assert css.count("(min-width: 721px) and (max-width:") == 4

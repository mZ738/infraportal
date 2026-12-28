"""Seit 3.16.0: Gruppen der Anwendungen, Symbole, Seitenleiste der Verwaltung, Design je Konto.

Anlass: Die Startseite wirkte überladen, die Leiste oben und die Reiter der Verwaltung
waren voll. Die Anwendungen stehen jetzt in Gruppen; die Gruppen entstehen aus den Namen, die
den Anwendungen unter Verwaltung → Anwendungen gegeben werden.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import (
    GROUP_DOCS,
    GROUP_INVENTORY,
    GROUP_ORDERS,
    GROUP_REPORTS,
    GROUP_SECURITY,
    KNOWN_APPS,
    group_apps,
    load_settings,
)
from infraportal.env import ConfigError
from infraportal.repository import THEMES
from infraportal.scope import NavApp, PortalNav

from ..conftest import base_env, csrf_from, login
from .test_app_auswahl import ALL, host_client, store


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with host_client(env) as client:
        login(client)
        yield client


def post_groups(client: TestClient, **groups: str):
    token = csrf_from(client.get("/admin/apps").text)
    data: dict[str, object] = {"csrf_token": token, "enabled": list(ALL)}
    data.update({f"group:{app_id}": name for app_id, name in groups.items()})
    return client.post("/admin/apps", data=data, follow_redirects=False)


# --- Gruppen aus den Namen ----------------------------------------------------------------------


def test_shipped_groups_follow_the_first_app_of_each_group(env: dict[str, str]) -> None:
    groups = group_apps(load_settings(env).apps)
    # Seit 3.30.0 dazu „Auswertung“ mit den Berichten.
    assert [group.name for group in groups] == [
        GROUP_INVENTORY,
        GROUP_SECURITY,
        GROUP_ORDERS,
        GROUP_REPORTS,
        GROUP_DOCS,
    ]
    # SAP steht seit 3.26.0 bei „Sicherheit und Betrieb“: Die Anwendung zeigt den Zustand der
    # Datenbanken, kein Verzeichnis.
    # Seit 3.41.0 dazu „Lizenzen und Zugänge“.
    assert [app.id for app in groups[0].apps] == [
        "certmanager",
        "systems",
        "software",
        "licenses",
    ]
    assert "sap" in [app.id for app in groups[1].apps]
    assert sum(len(group.apps) for group in groups) == len(KNOWN_APPS)
    assert all(app.group for app in KNOWN_APPS)


def test_a_new_name_makes_a_new_group_and_equal_names_join(env: dict[str, str]) -> None:
    settings = load_settings(
        {**env, "TILE_GROUP_SAP": "  Team   A ", "TILE_GROUP_TICKETS": "team a"}
    )
    groups = {group.name: [app.id for app in group.apps] for group in group_apps(settings.apps)}
    assert groups["Team A"] == ["sap", "tickets"]
    assert groups[GROUP_ORDERS] == ["adperm", "adcompare", "ticketboard", "tasks", "sappackages"]
    assert len(groups) == 6
    with pytest.raises(ConfigError, match="TILE_GROUP_SAP: höchstens 40 Zeichen"):
        load_settings({**env, "TILE_GROUP_SAP": "x" * 41})


def test_few_apps_stay_flat_in_the_bar() -> None:
    def nav(count: int) -> PortalNav:
        apps = tuple(
            NavApp(title=app.title, href=app.path + "/", id=app.id, group=app.group)
            for app in KNOWN_APPS[:count]
        )
        return PortalNav(
            home="/", logout="/logout", suggestions="/s", api="/api", info="/info",
            account="/account", version="1", admin=None, can_write=True, csrf_token="x",
            apps=apps,
        )  # fmt: skip

    assert not nav(4).grouped
    assert nav(5).grouped
    assert [group.name for group in nav(5).groups] == [
        GROUP_INVENTORY,
        GROUP_SECURITY,
        GROUP_ORDERS,
    ]


# --- Seiten -------------------------------------------------------------------------------------


def test_home_shows_groups_with_icons(admin: TestClient) -> None:
    home = admin.get("/").text
    for name in (GROUP_INVENTORY, GROUP_SECURITY, GROUP_ORDERS):
        assert f">{name}</h2>" in home
    assert home.count('<a class="tile" href=') == len(KNOWN_APPS)
    assert home.count('<span class="tile-icon tone-') == len(KNOWN_APPS)
    assert '<span class="tile-icon tone-sap"><svg class="app-icon"' in home
    assert home.index(">Software</span>") < home.index(">Firewall-Management</span>")


def test_the_bar_folds_the_apps_into_groups(admin: TestClient) -> None:
    for path in ("/", "/tickets/"):
        page = admin.get(path).text
        bar = page[page.index('aria-label="Anwendungen"') : page.index('class="portal-user"')]
        assert bar.count('<details class="portal-group" name="portalbar">') == 4, path
        # Der Knopf der Neuigkeiten, „Portal“ und je Anwendung ein Eintrag.
        assert bar.count('<a href="/') == 2 + len(KNOWN_APPS), path
        assert "menus.js" in page, path
    assert '<summary class="current">Aufträge' in admin.get("/tickets/").text
    assert '<summary class="current">' not in admin.get("/").text.split('class="portal-user"')[0]
    assert admin.get("/-/static/menus.js").status_code == 200


def test_the_admin_pages_have_a_side_navigation(admin: TestClient) -> None:
    for path in ("/admin/users", "/admin/apps", "/admin/settings?app=tickets", "/admin/audit"):
        page = admin.get(path).text
        assert '<nav class="side-nav" aria-label="Verwaltung">' in page, path
        assert '<div class="admin-layout">' in page, path
        assert 'class="tabs" aria-label="Verwaltung"' not in page, path
        assert f'<summary class="side-head">{GROUP_SECURITY}</summary>' in page, path
    page = admin.get("/admin/settings?app=tickets").text
    assert 'aria-current="page" class="tone-tickets">' in page


def test_groups_are_set_under_applications(admin: TestClient, env: dict[str, str]) -> None:
    page = admin.get("/admin/apps").text
    assert f'name="group:sap" value="{GROUP_SECURITY}"' in page
    saved = post_groups(admin, sap="Team A", tickets=" Team  A ", software="inventar")
    assert saved.headers["location"] == "/admin/apps?msg=apps_saved"
    stored = store(env).values()
    assert stored["TILE_GROUP_SAP"] == "Team A"
    assert stored["TILE_GROUP_TICKETS"] == "Team A"
    # Die Vorgabe (auch anders geschrieben) speichert das Portal nicht.
    assert stored.get("TILE_GROUP_SOFTWARE", "") == ""
    home = admin.get("/").text
    assert ">Team A</h2>" in home
    # Sechs Gruppen, dazu seit 4.10.0 die Überschrift „Für mich“ über den Bausteinen.
    assert home.count("</h2>") == 7
    assert '<summary class="side-head">Team A</summary>' in admin.get("/admin/apps").text
    # Ein leeres Feld nimmt wieder die Vorgabe.
    assert post_groups(admin, sap="", tickets="").status_code == 303
    assert admin.get("/").text.count("</h2>") == 6
    assert post_groups(admin).headers["location"] == "/admin/apps?msg=settings_unchanged"


def test_a_long_group_name_is_rejected(admin: TestClient, env: dict[str, str]) -> None:
    answer = post_groups(admin, sap="x" * 41)
    assert answer.status_code == 400
    assert "höchstens 40 Zeichen" in answer.text
    assert "TILE_GROUP_SAP" not in store(env).values()


# --- Design je Konto ----------------------------------------------------------------------------


def test_the_account_chooses_the_design(admin: TestClient) -> None:
    account = admin.get("/account").text
    assert '<html lang="de">' in account
    for key in THEMES:
        assert f'name="theme" value="{key}"' in account
    token = csrf_from(account)
    saved = admin.post(
        "/account/theme", data={"csrf_token": token, "theme": "grey"}, follow_redirects=False
    )
    assert saved.headers["location"] == "/account?msg=theme_saved#darstellung"
    for path in ("/", "/account", "/tickets/", "/certmanager/"):
        assert '<html lang="de" data-theme="grey">' in admin.get(path).text, path
    assert 'value="grey" checked' in admin.get("/account").text
    back = admin.post(
        "/account/theme", data={"csrf_token": token, "theme": ""}, follow_redirects=False
    )
    assert back.status_code == 303
    assert '<html lang="de">' in admin.get("/").text


def test_unknown_design_and_missing_token_are_rejected(admin: TestClient) -> None:
    token = csrf_from(admin.get("/account").text)
    assert (
        admin.post("/account/theme", data={"csrf_token": token, "theme": "pink"}).status_code == 400
    )
    assert (
        admin.post("/account/theme", data={"csrf_token": "x", "theme": "dark"}).status_code == 403
    )
    assert '<html lang="de">' in admin.get("/").text


def test_the_stylesheet_knows_all_designs_and_tones(admin: TestClient) -> None:
    css = admin.get("/-/static/base.css").text
    for theme in ("light", "grey", "dark"):
        assert f':root[data-theme="{theme}"]' in css
    assert ":root:not([data-theme])" in css
    for app in KNOWN_APPS:
        assert css.count(f"--tone-{app.id}:") == 4, app.id
        assert f".tone-{app.id} " in css


# --- Seit 3.17.0: Einstellungen einklappen, Symbol in der Kopfzeile, Skripte nach der Anmeldung ---


def test_setting_groups_fold_and_the_save_button_stays_visible(admin: TestClient) -> None:
    # Seit 3.19.0 hat „Anbindungen“ die meisten Gruppen der portalweiten Seiten (vier).
    portal = admin.get("/admin/settings?app=anbindungen").text
    folds = portal.count('<details class="card fold" data-fold="einstellungen-anbindungen-')
    assert folds > 3
    # Ab vier Gruppen sind alle zu; gespeichert wird in einer eigenen Karte darunter.
    assert portal.count('<details class="card fold"') == folds
    # Die Gruppen der Seitenleiste sind eigene <details>; gezählt werden die der Einstellungen.
    assert re.findall(r'<details class="card fold"[^>]* open>', portal) == []
    # Diese Karte ist die klebende Speichern-Leiste (.form-bar).
    assert portal.count('<section class="card save-card form-bar">') == 1
    assert portal.index('<section class="card save-card form-bar">') > portal.rindex("</details>")
    assert 'data-fold-set="open"' in portal
    assert "fold.js" in portal
    # Bis drei Gruppen bleiben alle offen.
    tickets = admin.get("/admin/settings?app=tickets").text
    # Zwei Gruppen, seit die Kachel unter Anwendungen steht (3.19.0).
    assert tickets.count('<details class="card fold"') == 2
    assert tickets.count('data-fold="einstellungen-tickets-') == 2
    assert len(re.findall(r'<details class="card fold"[^>]* open>', tickets)) == 2


def test_a_group_with_an_error_is_open(admin: TestClient) -> None:
    token = csrf_from(admin.get("/admin/settings").text)
    answer = admin.post(
        "/admin/settings",
        data={"csrf_token": token, "app": "sicherheit", "SESSION_TTL_HOURS": "viele"},
    )
    assert answer.status_code == 400
    assert answer.text.count(" data-fold-keep open>") == 1
    opened = answer.text.split(" data-fold-keep open>")[1].split("</details>")[0]
    assert 'id="SESSION_TTL_HOURS"' in opened


def test_the_app_header_shows_the_icon(admin: TestClient) -> None:
    page = admin.get("/tickets/").text
    assert '<a class="brand tone-tickets" href="/tickets/"><svg class="app-icon"' in page
    assert "Tickets</a>" in page


def test_scripts_only_after_sign_in(env: dict[str, str]) -> None:
    with host_client(env) as client:
        login_page = client.get("/login")
        assert "script-src" not in login_page.headers["content-security-policy"]
        assert "<script" not in login_page.text
        login(client)
        for path in ("/", "/account", "/admin/users", "/admin/settings"):
            answer = client.get(path)
            policy = answer.headers["content-security-policy"]
            assert "script-src 'self'" in policy, path
            assert "unsafe" not in policy, path
            # Nur das Portal selbst: news.js lädt die Leiste der Neuigkeiten von dort.
            assert "connect-src 'self';" in policy, path
            assert "menus.js" in answer.text, path


# --- Seit 3.19.0: Seiten des Portals, Verweise an den Gruppen, Suche -----------------------------


def test_portal_settings_are_split_into_four_pages(admin: TestClient) -> None:
    from infraportal.runtime_settings import DEFINITIONS, PORTAL_PAGES, tab_of

    assert list(PORTAL_PAGES) == ["", "sicherheit", "anbindungen", "betrieb"]
    # Jede portalweite Einstellung steht auf genau einer der vier Seiten.
    for definition in DEFINITIONS:
        if definition.app is None:
            assert tab_of(definition) in PORTAL_PAGES, definition.key
    where = {
        "": ("PORTAL_TITLE", "LOGIN_NOTICE"),
        "sicherheit": ("SESSION_TTL_HOURS", "AUTH_AD_ENABLED"),
        "anbindungen": ("AZDO_URL", "AD_BIND_USER", "SMTP_HOST", "DNS_SEARCH_SUFFIXES"),
        "betrieb": ("BACKUP_KEEP", "AUDIT_RETENTION_DAYS"),
    }
    for page, keys in where.items():
        text = admin.get(f"/admin/settings?app={page}" if page else "/admin/settings").text
        for key in keys:
            assert f'id="{key}"' in text, (page, key)
        for other, other_keys in where.items():
            if other != page:
                assert f'id="{other_keys[0]}"' not in text, (page, other)
    nav = admin.get("/admin/settings?app=anbindungen").text
    assert 'href="/admin/settings?app=anbindungen" aria-current="page"' in nav
    assert '<summary class="side-head">Benutzer und Zugriff</summary>' in nav
    assert '<h2 class="settings-title">Anbindungen</h2>' in nav
    # Die Gruppen stehen in fester Reihenfolge, nicht in der der Definitionen.
    assert nav.index("<h2>Azure DevOps</h2>") < nav.index("<h2>Namen der Server</h2>")


def test_a_value_is_saved_only_from_its_own_page(admin: TestClient, env: dict[str, str]) -> None:
    token = csrf_from(admin.get("/admin/settings").text)
    wrong = admin.post(
        "/admin/settings",
        data={"csrf_token": token, "app": "", "BACKUP_KEEP": "3"},
        follow_redirects=False,
    )
    assert wrong.headers["location"] == "/admin/settings?msg=settings_unchanged"
    assert "BACKUP_KEEP" not in store(env).values()
    right = admin.post(
        "/admin/settings",
        data={"csrf_token": token, "app": "betrieb", "BACKUP_KEEP": "3"},
        follow_redirects=False,
    )
    assert right.headers["location"] == "/admin/settings?app=betrieb&msg=settings_saved"
    assert store(env).values()["BACKUP_KEEP"] == "3"


def test_dead_and_moved_settings_leave_the_app_pages(admin: TestClient) -> None:
    certs = admin.get("/admin/settings?app=certmanager").text
    # Die drei Benachrichtigungs-Schlüssel sind seit 3.21.0 ganz entfernt.
    for gone in ("SMTP_TO", "WEBHOOK_URL", "WEBHOOK_BEARER_TOKEN", "TILE_TITLE_CERTMANAGER"):
        assert f'id="{gone}"' not in certs, gone
    assert 'id="NOTIFY_THRESHOLDS_DAYS"' in certs
    assert 'id="MAX_UPLOAD_BYTES"' in certs
    assert 'id="MAX_UPLOAD_BYTES"' not in admin.get("/admin/settings").text
    systems = admin.get("/admin/settings?app=systems").text
    assert "<h2>Ordnergrößen</h2>" in systems
    # Seit 3.36.0 stehen die Zugänge unter „Anbindungen“.
    for title in ("Zugang zu Windows-Servern", "Zugang zu Linux-Servern (SSH)"):
        assert f"<h2>{title}</h2>" not in systems


def test_every_access_to_another_system_is_under_connections(admin: TestClient) -> None:
    """Seit 3.36.0: auch die Zugänge einzelner Anwendungen stehen unter „Anbindungen“."""
    from infraportal.runtime_settings import DEFINITIONS, PAGE_CONNECTIONS, tab_of

    # Jede Einstellung mit Konto, Adresse oder Passwort eines fremden Systems: Anbindungen. Die
    # API-Tokens des Portals selbst bleiben unter „Anmeldung und Sicherheit“.
    access = {
        "VULN_SC_URL",
        "VULN_SC_ACCESS_KEY",
        "VULN_SC_SECRET_KEY",
        "AUTOMIC_URL",
        "AUTOMIC_TOKEN",
        "AUTOMIC_AWI_URL",
        "INVENTORY_USER",
        "INVENTORY_PASSWORD",
        "INVENTORY_SSH_USER",
        "INVENTORY_SSH_KEY",
        "SOFTWARE_SHARE_USER",
        "SOFTWARE_SHARE_PASSWORD",
        "DOCS_SHARE_USER",
        "DOCS_SHARE_PASSWORD",
        "AZDO_PAT",
        "AD_BIND_PASSWORD",
        "SMTP_PASSWORD",
    }
    for definition in DEFINITIONS:
        if definition.key in access:
            assert tab_of(definition) == PAGE_CONNECTIONS, definition.key
        elif definition.kind == "secret":
            # Bis 3.x standen hier API_TOKEN und API_READ_TOKEN; seit 4.0.0 gibt es kein
            # Secret mehr außerhalb der Zugänge.
            raise AssertionError(definition.key)
    page = admin.get("/admin/settings?app=anbindungen").text
    order = [
        "Azure DevOps",
        "AD-Zugang",
        "Mailserver",
        "Namen der Server",
        "Verbindung zum Security Center",
        "Verbindung zu Automic",
        "Zugang zu Windows-Servern",
        "Zugang zu Linux-Servern (SSH)",
        "Lesekonto der Software-Freigaben",
    ]
    positions = [page.index(f"<h2>{title}</h2>") for title in order]
    assert positions == sorted(positions)
    for key in ("VULN_SC_URL", "INVENTORY_USER", "INVENTORY_SSH_KEY", "SOFTWARE_SHARE_USER"):
        assert f'id="{key}"' in page, key
    # Der Knopf zum Erzeugen des SSH-Schlüssels zieht mit.
    assert 'id="ssh-key-form"' in page
    assert 'id="ssh-key-form"' not in admin.get("/admin/settings?app=systems").text
    # Jede Gruppe nennt ihre Anwendung, die Anwendung verweist zurück.
    security_center = page[page.index("<h2>Verbindung zum Security Center</h2>") :]
    assert 'Wird verwendet von: <a href="/admin/settings?app=vulnerabilities">' in security_center
    # Automic prüft die Verbindung in der Anwendung (Seite Abrufe); die Anbindung verweist dorthin.
    automic = page[page.index("<h2>Verbindung zu Automic</h2>") :]
    automic = automic[: automic.index("</section>")] if "</section>" in automic else automic
    assert 'Wird verwendet von: <a href="/admin/settings?app=automic">' in automic
    assert 'Verbindung prüfen: <a href="/automic/fetches">' in automic
    vuln = admin.get("/admin/settings?app=vulnerabilities").text
    assert 'id="VULN_SC_URL"' not in vuln
    assert 'id="VULN_FETCH_TIMES"' in vuln
    assert 'href="/admin/settings?app=anbindungen&amp;focus=VULN_SC_URL#VULN_SC_URL"' in vuln
    systems = admin.get("/admin/settings?app=systems").text
    assert 'id="INVENTORY_ENABLED"' in systems
    assert (
        'href="/admin/settings?app=anbindungen&amp;focus=INVENTORY_USER#INVENTORY_USER"' in systems
    )
    software = admin.get("/admin/settings?app=software").text
    assert 'id="SOFTWARE_SHARE_USER"' not in software
    assert 'id="SOFTWARE_ROOT"' in software
    assert "focus=SOFTWARE_SHARE_USER#SOFTWARE_SHARE_USER" in software


def test_access_of_a_switched_off_app_is_hidden(env: dict[str, str]) -> None:
    """Ist eine Anwendung aus, fehlt auch ihr Zugang unter „Anbindungen“."""
    with host_client(env) as client:
        login(client)
        token = csrf_from(client.get("/admin/apps").text)
        enabled = [app_id for app_id in ALL if app_id != "vulnerabilities"]
        data: dict[str, object] = {"csrf_token": token, "enabled": enabled}
        assert client.post("/admin/apps", data=data, follow_redirects=False).status_code == 303
        connections = client.get("/admin/settings?app=anbindungen").text
        assert "<h2>Verbindung zum Security Center</h2>" not in connections
        assert "<h2>Zugang zu Windows-Servern</h2>" in connections


def test_values_on_connections_are_saved_there(admin: TestClient, env: dict[str, str]) -> None:
    token = csrf_from(admin.get("/admin/settings?app=anbindungen").text)
    saved = admin.post(
        "/admin/settings",
        data={"csrf_token": token, "app": "anbindungen", "VULN_SC_URL": "https://sc.example.test"},
        follow_redirects=False,
    )
    assert saved.headers["location"].startswith("/admin/settings?app=anbindungen&msg=settings_")
    assert store(env).values()["VULN_SC_URL"] == "https://sc.example.test"
    # Von der Seite der Anwendung zählt er nicht mehr.
    old = admin.post(
        "/admin/settings",
        data={"csrf_token": token, "app": "vulnerabilities", "VULN_SC_URL": "https://x.test"},
        follow_redirects=False,
    )
    assert old.headers["location"] == "/admin/settings?app=vulnerabilities&msg=settings_unchanged"
    assert store(env).values()["VULN_SC_URL"] == "https://sc.example.test"


def test_groups_say_who_uses_a_connection_and_where_it_comes_from(admin: TestClient) -> None:
    links = admin.get("/admin/settings?app=anbindungen").text
    azure = links[links.index("<h2>Azure DevOps</h2>") : links.index("<h2>AD-Zugang</h2>")]
    assert "Wird verwendet von:" in azure
    for app in ("certmanager", "firewall", "tickets"):
        assert f'href="/admin/settings?app={app}"' in azure, app
    mail = links[links.index("<h2>Mailserver</h2>") :]
    assert 'href="/monitoring/receivers"' in mail
    tickets = admin.get("/admin/settings?app=tickets").text
    assert (
        'Verbindung: <a href="/admin/settings?app=anbindungen&amp;focus=AZDO_URL#AZDO_URL">'
        in tickets
    )
    certs = admin.get("/admin/settings?app=certmanager").text
    assert "Wohin die Meldungen gehen:" in certs


def test_the_search_finds_settings_and_jumps_to_them(admin: TestClient) -> None:
    page = admin.get("/admin/search?q=token").text
    # Seit 3.40.0 dazu der Token der Anbindung an Automic. 3.41.0 brachte zwei weitere Treffer
    # („Token läuft ab am“ und „Abruf alle“ der Lizenzen), die 3.41.1 wieder entfallen.
    # Seit 4.0.0 sind API_TOKEN und API_READ_TOKEN keine Einstellungen mehr; die Suche führt
    # stattdessen zur Seite der API-Tokens.
    assert "Treffer für „token“" in page
    assert "focus=API_TOKEN" not in page
    assert 'href="/api?tab=tokens"' in page
    assert "Anbindungen → Azure DevOps" in page
    assert 'name="q" value="token"' in page
    # Alle Wörter müssen vorkommen; Kacheln und tote Einstellungen findet die Suche nicht.
    assert "1 Treffer" in admin.get("/admin/search?q=mailserver absender").text
    assert "Keine Einstellung passt" in admin.get("/admin/search?q=TILE_TITLE").text
    assert "Keine Einstellung passt" in admin.get("/admin/search?q=WEBHOOK_URL").text
    assert 'href="/admin/apps"' in admin.get("/admin/search?q=kachel").text
    assert "Durchsucht Titel" in admin.get("/admin/search").text
    # Der Sprung öffnet die Gruppe und hebt die Zeile hervor, auch wenn die Seite sonst zu ist.
    target = admin.get("/admin/settings?app=anbindungen&focus=SMTP_HOST").text
    assert target.count(" data-fold-keep open>") == 1
    assert target.count('<div class="field setting focus">') == 1
    opened = target.split(" data-fold-keep open>")[1].split("</details>")[0]
    assert 'id="SMTP_HOST"' in opened

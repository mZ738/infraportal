"""Einheitlicher Seitenaufbau: Reiter (``_tabs.html``) und „Anlegen klappt auf“ (``_create.html``).

Anlass: Um ein Benachrichtigungsziel einzurichten, musste man bis ans Ende
der Seite scrollen. Konto, Benachrichtigungen und die Verwaltung bekommen deshalb Reiter wie die
Server-Akte; Formulare zum Anlegen stehen über der Liste. Bisherige Sprungmarken (``#devops``,
``#berichte``, ``#ziel-neu``) müssen weiter treffen: Die Kennung eines Reiters ist die ``id``
seines Bereichs.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository

from ..conftest import base_env, csrf_from, login
from .test_app_auswahl import host_client

OTHER = "Anderes-Passwort-123!"


def _tabs(page: str) -> list[str]:
    return re.findall(r'<a id="tab-([a-z-]+)"', page)


def _unique_ids(page: str) -> None:
    ids = Counter(re.findall(r'\bid="([^"]+)"', page))
    assert [key for key, count in ids.items() if count > 1] == []


def test_account_has_tabs_and_keeps_its_anchors(client: TestClient) -> None:
    login(client)
    page = client.get("/account").text
    tabs = _tabs(page)
    # Ohne Anbindung an Azure DevOps fehlt dessen Reiter.
    assert tabs == ["passwort", "darstellung", "start", "team", "sitzungen"]
    for key in tabs:
        assert f'id="{key}" data-tab-panel' in page
        assert f'href="#{key}"' in page
    assert page.count("data-tab-selected") == 1
    assert 'id="tab-passwort" href="#passwort" data-tab-selected' in page
    assert '<p class="page-lead">Angemeldet als <strong>admin</strong>' in page
    assert "/-/static/tabs.js" in page
    _unique_ids(page)
    # Jeder Bereich trägt genau sein Formular.
    design = page[page.index('id="darstellung" data-tab-') : page.index('id="start" data-tab-')]
    assert 'action="/account/theme"' in design
    # Seit 4.10.0 heißt der Reiter „Darstellung“; die alte Sprungmarke #design liegt darin.
    assert '<section class="card form-wide" id="design">' in design
    assert 'action="/account/password"' not in design


def test_account_shows_only_the_password_until_it_is_changed(
    client: TestClient, settings: Settings
) -> None:
    Repository(Database(settings.database_path)).create_user(
        "neu", OTHER, ROLE_USER, must_change_password=True
    )
    assert login(client, "neu", OTHER).status_code == 303
    page = client.get("/account").text
    # Ein einzelner Bereich bekommt keine Reiterzeile und keine Rolle.
    assert _tabs(page) == []
    assert "data-tabs" not in page
    assert '<div class="tab-panel" id="passwort" data-tab-panel>' in page
    assert 'action="/account/theme"' not in page


def test_redirects_name_the_tab(client: TestClient) -> None:
    login(client)
    token = csrf_from(client.get("/account").text)
    saved = client.post(
        "/account/theme", data={"csrf_token": token, "theme": "dark"}, follow_redirects=False
    )
    assert saved.headers["location"] == "/account?msg=theme_saved#darstellung"
    ended = client.post("/account/sessions/end", data={"csrf_token": token}, follow_redirects=False)
    assert ended.headers["location"] == "/account?msg=sessions_ended#sitzungen"
    tasks = client.post(
        "/account/notifications/tasks",
        data={"csrf_token": token, "daily": "1"},
        follow_redirects=False,
    )
    assert tasks.headers["location"].endswith("?msg=notif_tasks_saved#aufgaben")
    servers = client.post(
        "/account/notifications/servers",
        data={"csrf_token": token, "level": "critical"},
        follow_redirects=False,
    )
    assert servers.headers["location"].endswith("?msg=notif_servers_saved#meine-server")


def test_notifications_start_with_the_overview(client: TestClient) -> None:
    login(client)
    page = client.get("/account/notifications").text
    tabs = ["uebersicht", "ziele", "abonnements", "aufgaben", "meine-server", "berichte"]
    assert _tabs(page) == tabs
    labels = re.findall(r'<a id="tab-[^>]*>([^<]+)</a>', page)
    assert labels[:2] == ["Was bekomme ich?", "Ziele"]
    assert labels[2:] == ["Abonnements", "Aufgaben", "Meine Server", "Berichte"]
    assert 'href="#uebersicht" data-tab-selected' in page
    _unique_ids(page)
    # Ohne Ziel ist „Ziel anlegen“ von Anfang an offen und steht vor der (leeren) Liste.
    assert '<details class="create-fold" id="ziel-neu" open>' in page
    assert '<summary class="button primary">Ziel anlegen</summary>' in page
    ziele = page[page.index('id="ziele" data-tab-panel') : page.index('id="abonnements" data-')]
    assert ziele.index('id="ziel-neu"') < ziele.index("Noch kein eigenes Ziel.")
    assert 'action="/account/notifications/receivers/new"' in ziele
    token = csrf_from(page)
    added = client.post(
        "/account/notifications/receivers/new",
        data={
            "csrf_token": token,
            "name": "Postfach",
            "kind": "email",
            "address": "l@example.test",
            "enabled": "1",
        },
        follow_redirects=False,
    )
    assert added.status_code == 303
    page = client.get("/account/notifications").text
    # Mit Ziel ist das Formular zu, der Knopf steht über der Tabelle.
    assert '<details class="create-fold" id="ziel-neu">' in page
    assert page.index('id="ziel-neu"') < page.index('<caption class="visually-hidden">Eigene Zi')
    # Ein Fehler im Formular klappt es wieder auf.
    bad = client.post(
        "/account/notifications/receivers/new",
        data={"csrf_token": token, "name": "", "kind": "email", "address": "", "enabled": "1"},
    )
    assert bad.status_code == 400
    assert '<details class="create-fold" id="ziel-neu" open>' in bad.text


def test_a_failed_report_form_opens_its_tab(client: TestClient) -> None:
    login(client)
    token = csrf_from(client.get("/account").text)
    client.post(
        "/account/notifications/receivers/new",
        data={
            "csrf_token": token,
            "name": "Postfach",
            "kind": "email",
            "address": "l@example.test",
            "enabled": "1",
        },
    )
    page = client.get("/account/notifications").text
    receiver = page.split('name="receiver">', 1)[1].split('value="', 1)[1].split('"', 1)[0]
    bad = client.post(
        "/account/notifications/reports/new",
        data={
            "csrf_token": token,
            "cadence": "week",
            "team": "Gibt-es-nicht",
            "receiver": receiver,
        },
    )
    assert bad.status_code == 400
    assert 'href="#berichte" data-tab-selected' in bad.text
    assert bad.text.count("data-tab-selected") == 1


def test_admin_pages_use_the_same_building_blocks(client: TestClient, settings: Settings) -> None:
    Repository(Database(settings.database_path)).create_user("alice", OTHER, ROLE_USER)
    login(client)
    overview = client.get("/admin/notifications").text
    assert _tabs(overview) == ["benutzer", "monitoring-ziele", "eigene-ziele", "wochenuebersicht"]
    _unique_ids(overview)
    one = client.get("/admin/notifications/users/2").text
    assert _tabs(one)[:3] == ["uebersicht", "ziele", "abonnements"]
    assert 'action="/admin/notifications/users/2/receivers/new"' in one
    users = client.get("/admin/users").text
    # „Benutzer anlegen“ steht über Suche und Liste und ist zu, solange nichts fehlschlägt.
    assert '<details class="create-fold" id="benutzer-neu">' in users
    assert users.index('id="benutzer-neu"') < users.index('class="user-search"')
    assert users.index('action="/admin/users/new"') < users.index('<ul class="user-list">')
    token = csrf_from(users)
    bad = client.post(
        "/admin/users/new",
        data={"csrf_token": token, "username": "x", "password": OTHER, "role": "user"},
    )
    assert bad.status_code == 400
    assert '<details class="create-fold" id="benutzer-neu" open>' in bad.text


def test_side_navigation_opens_only_the_group_of_the_page(tmp_path: Path) -> None:
    # Die Seiten der Einstellungen gibt es nur mit dem Host, der die Konfiguration verwaltet.
    with host_client(base_env(tmp_path)) as client:
        login(client)
        _check_side_navigation(client)


def _check_side_navigation(client: TestClient) -> None:

    def open_groups(path: str) -> list[str]:
        page = client.get(path).text
        nav = page[
            page.index('<nav class="side-nav"') : page.index("</nav>", page.index("side-nav"))
        ]
        assert nav.count('<details class="side-group"') >= 3
        return re.findall(
            r'<details class="side-group" open>\s*<summary class="side-head">([^<]+)</summary>', nav
        )

    assert open_groups("/admin/users") == ["Benutzer und Zugriff"]
    assert open_groups("/admin/settings?app=betrieb") == ["Portal"]
    assert open_groups("/admin/apps") == ["Portal"]
    assert len(open_groups("/admin/settings?app=tickets")) == 1
    assert open_groups("/admin/settings?app=tickets") != ["Portal"]
    # Eine Seite ohne Gruppe (Suche) zeigt die erste.
    assert open_groups("/admin/search?q=zzz") == ["Benutzer und Zugriff"]


def test_tabs_script_honours_the_served_selection_and_opens_details(client: TestClient) -> None:
    script = client.get("/-/static/tabs.js").text
    assert 'tab.hasAttribute("data-tab-selected")' in script
    assert 'node.tagName === "DETAILS"' in script
    css = client.get("/-/static/base.css").text
    assert '.page-tabs a[aria-selected="true"]' in css
    assert "details.create-fold" in css


def test_printing_shows_every_tab(client: TestClient) -> None:
    # Papier kennt keine Reiter. Ohne diese Regeln druckte der Browser nur den offenen
    # Bereich, denn tabs.js blendet die anderen mit hidden aus.
    css = client.get("/-/static/base.css").text
    printing = css[css.index("@media print {\n  .page-tabs, .portalbar, .topbar,") :]
    printing = printing[: printing.index("\n}\n")]
    assert ".tab-panel[hidden] { display: block !important; }" in printing
    assert ".tab-panel > .tab-title { position: static;" in printing


def test_printing_drops_the_bars_and_shows_folded_parts(client: TestClient) -> None:
    # Papier kennt auch keine Leisten und kein Aufklappen: Portalleiste, Kopfleiste und
    # Speichern-Leiste entfallen, zugeklappte Abschnitte erscheinen mit ihrem Inhalt.
    css = client.get("/-/static/base.css").text
    printing = css[css.index("@media print {\n  .page-tabs, .portalbar, .topbar,") :]
    printing = printing[: printing.index("\n}\n")]
    first = printing.splitlines()[1]
    for bar in (".page-tabs", ".portalbar", ".topbar"):
        assert bar in first, bar
    assert first.endswith("{ display: none; }")
    # .card-footer setzt weiter unten display: flex; die Leiste braucht deshalb !important.
    assert ".form-bar { display: none !important; }" in printing
    for fold in ("details.fold", "details.create-fold", "details.form-more"):
        assert f"{fold}:not([open])::details-content" in printing, fold
    assert "::details-content { content-visibility: visible; }" in printing
    # Die Release-Notizen drucken nur, was aufgeklappt ist: sonst wären es alle Versionen.
    assert ".release" not in printing


def test_tab_roles_come_from_the_script_not_from_the_page(client: TestClient) -> None:
    # Ohne Skript stehen alle Bereiche untereinander, die Zeile ist eine Liste von Sprungmarken.
    # Reiter-Rollen im HTML wären dann falsch; tabs.js setzt sie, wenn es die Bereiche umschaltet.
    login(client)
    for path in ("/account", "/account/notifications", "/info"):
        page = client.get(path).text
        assert 'class="page-tabs" data-tabs' in page, path
        for absent in ('role="tab"', 'role="tablist"', 'role="tabpanel"', "aria-selected"):
            assert absent not in page, (path, absent)
        assert "aria-controls=" not in page[page.index('class="page-tabs"') :].split("</nav>")[0]
    script = client.get("/-/static/tabs.js").text
    for wanted in (
        'list.setAttribute("role", "tablist")',
        'list.setAttribute("aria-label", nav.getAttribute("aria-label"))',
        'tab.setAttribute("role", "tab")',
        'tab.setAttribute("aria-controls", panel.id)',
        'panel.setAttribute("role", "tabpanel")',
        'panel.setAttribute("aria-labelledby", tab.id)',
        "panel.tabIndex = 0",
    ):
        assert wanted in script, wanted


def test_tabs_script_moves_focus_on_a_jump_and_knows_the_space_key(client: TestClient) -> None:
    script = client.get("/-/static/tabs.js").text
    # Ein Link in einen anderen Reiter: Das Ziel bekommt den Fokus, nicht beim ersten Laden.
    assert 'window.addEventListener("hashchange", function () { apply(true); });' in script
    assert "apply(false);" in script
    assert "goal.focus({ preventScroll: true });" in script
    assert 'event.key === " "' in script


def test_tabs_script_brings_the_row_into_view_on_a_first_load(client: TestClient) -> None:
    # Erstes Laden mit der Kennung eines Reiters (#einstellungen): Steht die Zeile nicht ganz im
    # Fenster, rollt die Seite sie an den oberen Rand. Nicht bei einem Ziel innerhalb eines
    # Bereichs (das springt selbst an), nicht ohne Fragment (die Seite bleibt bei der Meldung)
    # und nicht bei einem Sprung auf der Seite.
    script = client.get("/-/static/tabs.js").text
    bring = script.split("function bringRow() {")[1].split("\n  }\n")[0]
    assert "if (box.bottom > window.innerHeight) {" in bring
    assert "window.scrollTo(0, window.pageYOffset + box.top);" in bring
    # Kein erzwungenes weiches Rollen: Das entscheidet das Stylesheet (prefers-reduced-motion).
    assert "behavior" not in bring
    assert script.count("bringRow();") == 1
    first = script.split("if (!jumped) {")[1].split("return;")[0]
    assert "if (element && element === panels[index]) { bringRow(); }" in first


def test_sticky_tab_row_keeps_targets_visible(client: TestClient) -> None:
    css = client.get("/-/static/base.css").text
    assert "html.tabs-on { scroll-padding-top: 3.5rem; }" in css
    # Im niedrigen Fenster klebt die Zeile nicht.
    low = css[css.index("html.tabs-on { scroll-padding-top: 3.5rem; }") :]
    low = low[: low.index("\n}\n")]
    assert "@media (max-height: 480px) {" in low
    assert ".tabs-on .page-tabs { position: static; }" in low


def test_tab_row_scrolls_sideways_instead_of_wrapping(client: TestClient) -> None:
    # Bei 390 px brachen sechs Reiter auf drei Zeilen um. Die Zeile bleibt eine
    # Zeile und rollt seitlich; der Rand blendet aus, wo es weitergeht, und der gewählte Reiter
    # wird in die Zeile geholt, ohne die Seite zu rollen.
    css = client.get("/-/static/base.css").text
    row = re.search(r"\.page-tabs ul \{([^}]*)\}", css)
    assert row is not None
    assert "flex-wrap: nowrap;" in row.group(1)
    assert "overflow-x: auto;" in row.group(1)
    assert "tabs-wrap" not in css
    for edge in (".page-tabs.tabs-more-end ul {", ".page-tabs.tabs-more-start ul {"):
        assert edge in css, edge
    # Ohne Skript bleibt die Bildlaufleiste als Hinweis; erst mit Skript entfällt sie.
    assert ".tabs-on .page-tabs ul { scrollbar-width: none; }" in css
    script = client.get("/-/static/tabs.js").text
    assert "tabs-wrap" not in script
    assert 'nav.classList.toggle("tabs-more-end", rest > 1);' in script
    assert "reveal(tabs[index]);" in script
    assert 'list.addEventListener("scroll", measure, { passive: true });' in script
    assert "scrollIntoView" not in script.split("function reveal")[1].split("}\n\n")[0]


def _luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(one: str, other: str) -> float:
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_grey_theme_error_colour_is_readable_on_cards_and_page(client: TestClient) -> None:
    css = client.get("/-/static/base.css").text
    grey = css[css.index(':root[data-theme="grey"] {') :]
    grey = grey[: grey.index("\n}\n")]

    def token(name: str) -> str:
        found = re.search(rf"--{name}: (#[0-9a-f]{{6}});", grey)
        assert found, name
        return found.group(1)

    danger = token("danger")
    # Fehlertext auf der Karte und auf der Seite; Schrift auf dem roten Knopf.
    assert _contrast(danger, token("surface")) >= 4.5
    assert _contrast(danger, token("bg")) >= 4.5
    assert _contrast(token("danger-text"), danger) >= 4.5

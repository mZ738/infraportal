"""Seitenaufbau der Verwaltung.

Einstellungen stehen zweispaltig im Formularraster statt in einer Tabelle; Einstellungen,
Anwendungen und Berechtigungen haben die klebende Speichern-Leiste; was für jeden Benutzer gleich
gilt, steht auf der Benutzerseite einmal.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.repository import ROLE_USER, Repository

from ..conftest import base_env, login
from .test_app_auswahl import ALL, host_client, post_apps
from .test_formularaufbau import CONTROLS, tree


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with host_client(env) as client:
        login(client)
        yield client


@pytest.mark.parametrize("tab", ["", "anbindungen", "monitoring", "sicherheit"])
def test_settings_stand_in_the_form_grid_and_end_with_their_field(
    admin: TestClient, tab: str
) -> None:
    page = admin.get(f"/admin/settings?app={tab}" if tab else "/admin/settings").text
    assert '<table class="api settings">' not in page
    root = tree(page)
    grids = [node for node in root.walk() if "settings-grid" in node.classes]
    assert grids
    cells = 0
    for grid in grids:
        assert "form-grid" in grid.classes
        for cell in grid.children:
            assert cell.tag == "div", cell.tag
            assert "field" in cell.classes, cell.attrs
            assert "setting" in cell.classes, cell.attrs
            cells += 1
            # Listen und der erzeugte Schlüssel gehen über die ganze Breite.
            if "form-full" in cell.classes:
                continue
            # Quelle, Fehler und Hinweis stehen über dem Feld: Nur so fluchten Nachbarn.
            assert cell.children[-1].tag in CONTROLS, cell.attrs
            assert "setting-head" in cell.children[0].classes, cell.attrs
    assert cells > 3
    # Eine Speichern-Leiste, im Formular der Einstellungen, nach der letzten Gruppe.
    bars = [node for node in root.walk() if "form-bar" in node.classes]
    assert len(bars) == 1
    assert bars[0].parent is not None
    assert bars[0].parent.tag == "form"
    # Was das Speichern bewirkt, steht einmal über den Gruppen und nicht in der Leiste.
    assert page.count("Ein leeres Feld bedeutet den Standard.") == 1
    assert page.index("Ein leeres Feld bedeutet den Standard.") < page.index("settings-grid")


def test_a_hint_is_tied_to_its_setting(admin: TestClient) -> None:
    page = admin.get("/admin/settings?app=monitoring").text
    key = "MONITORING_DISK_CRITICAL_PERCENT"
    assert f'<span class="hint" id="{key}-help">' in page
    field = page[page.index(f'<input id="{key}"') :].split(">")[0]
    assert f'aria-describedby="{key}-help"' in field


def test_apps_and_permissions_keep_the_save_button_in_view(admin: TestClient) -> None:
    apps = admin.get("/admin/apps").text
    bar = '<div class="actions form-bar"><button type="submit" class="button primary">Speichern'
    assert apps.count(bar) == 1
    # Die Erklärung steht über der Tabelle; unter der Leiste folgt nichts mehr.
    assert apps.index("Die Pfeile speichern sofort") < apps.index('<table class="data apps-table">')
    rest = apps[apps.index(bar) :].split("</form>")[0]
    assert "<p" not in rest
    rights = admin.get("/admin/permissions").text
    assert rights.count('<div class="actions form-bar">') == 1
    assert rights.count("die neue Rolle gilt beim nächsten Seitenaufruf") == 1
    assert rights.index("die neue Rolle gilt beim nächsten Seitenaufruf") < rights.index(
        '<table class="data permissions">'
    )


def test_narrow_app_rows_fold_and_open_where_needed(admin: TestClient) -> None:
    """Schmal ist jede Anwendung eine Zeile; das <details> der ersten Zelle klappt den Rest auf."""
    page = admin.get("/admin/apps").text
    assert page.count('<details class="app-more">') == len(ALL)
    assert '<details class="app-more" open>' not in page
    first = ALL[0]
    assert f'<tr id="app-{first}">' in page
    static = Path(__file__).resolve().parents[2] / "src" / "infraportal" / "static"
    style = (static / "style.css").read_text(encoding="utf-8")
    assert "table.apps-table tr:has(.app-more[open]) td.app-texts { display: block;" in style
    # Breit bleibt die Tabelle, wie sie war: Das Aufklappen gibt es nur in der schmalen Ansicht.
    assert style.index(".app-more { display: none; }") < style.index(
        ".app-more { display: block; }"
    )
    # Ein Pfeil speichert sofort; die verschobene Anwendung bleibt danach offen und im Blick.
    moved = post_apps(admin, ALL, move=f"down:{first}")
    assert moved.headers["location"] == f"/admin/apps?msg=apps_saved&open={first}#app-{first}"
    after = admin.get(f"/admin/apps?msg=apps_saved&open={first}").text
    assert after.count('<details class="app-more" open>') == 1
    row = after.split(f'<tr id="app-{first}">')[1].split("</tr>")[0]
    assert '<details class="app-more" open>' in row
    # Eine fremde Kennung im Pfeil weist das Portal wie bisher ab.
    assert post_apps(admin, ALL, move="down:gibt-es-nicht").status_code == 400
    # Nach einem Fehler sind alle Zeilen offen: Die Eingaben stehen noch in den Feldern.
    failed = post_apps(admin, ())
    assert failed.status_code == 400
    assert failed.text.count('<details class="app-more" open>') == len(ALL)


def test_user_page_says_what_holds_for_everyone_once(
    admin: TestClient, env: dict[str, str]
) -> None:
    users = Repository(Database(Path(env["DATABASE_PATH"])))
    for name in ("anna", "bert"):
        users.create_user(name, "Ein-langes-Passwort-2026!", ROLE_USER)
    page = admin.get("/admin/users").text
    assert page.count('<details class="user-item"') == 3
    for once in (
        "setzt die Zugehörigkeit voraus",
        "nur in seinen Sachgebieten als verantwortlich oder mitwirkend wählbar",
        "Eingeschränkt ist ein Benutzer nur, wenn alle seine Sachgebiete eingeschränkt sind.",
        "Es hebt nur an und nimmt nichts weg",
        "von Hand lässt es sich nicht eintragen",
    ):
        assert page.count(once) == 1, once
        assert page.index(once) < page.index('<ul class="user-list">'), once


def test_ad_setting_link_opens_settings_tab() -> None:
    """Eine AD-Einstellung aus der Suche führt in den Reiter „Einstellungen“."""
    from infraportal.config import AD_APP
    from infraportal.web.settings_notes import setting_url

    assert setting_url(AD_APP, "ADPERM_SHARE") == "/admin/adperm#einstellungen"
    assert setting_url(AD_APP) == "/admin/adperm"

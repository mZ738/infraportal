"""Seit 4.10.0: Darstellung je Konto (appearance.py).

Stil der Startseite (A Karten, B Lichtschein, D Kompakt, seit 4.13.0 auch 0 Klassisch) auf
einem Kachel-Markup, Akzentfarbe aus sechs festen Tönen, Bewegung an oder aus. Gewählt wird unter
Konto → Darstellung; die Seite trägt die Wahl als Attribute, die Stile lesen sie dort.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from infraportal.appearance import (
    ACCENTS,
    HOME_STYLE_CARDS,
    HOME_STYLES,
    MOTIONS,
    valid_home_style,
)
from infraportal.backgrounds import USER_CHOICES
from infraportal.config import KNOWN_APPS, Settings
from infraportal.db import Database, latest_schema_version
from infraportal.repository import ROLE_USER, ROLE_VIEWER, THEMES, Repository
from infraportal.web.common import own_account_post

from ..conftest import base_env, csrf_from, login, undo_ticket_reference
from .test_app_auswahl import host_client

ROOT = Path(__file__).parent.parent.parent
PACKAGE = ROOT / "src" / "infraportal"
OTHER = "ein-anderes-langes-passwort"


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[TestClient]:
    with host_client(base_env(tmp_path)) as client:
        login(client)
        yield client


def save(client: TestClient, **fields: str) -> int:
    token = csrf_from(client.get("/account").text)
    data = {"csrf_token": token, "theme": "", **fields}
    return client.post("/account/theme", data=data, follow_redirects=False).status_code


def html_tag(page: str) -> str:
    found = re.search(r"<html[^>]*>", page)
    assert found
    return found.group(0)


def main_tag(page: str) -> str:
    found = re.search(r"<main[^>]*>", page)
    assert found
    return found.group(0)


# --- Konto → Darstellung -------------------------------------------------------------------------


def test_the_tab_offers_every_choice_as_a_named_radio_group(admin: TestClient) -> None:
    page = admin.get("/account").text
    panel = page[page.index('id="darstellung" data-tab-panel') : page.index('id="start" data-tab-')]
    assert panel.count("<form ") == 1
    assert 'action="/account/theme" class="form-grid keep-writable"' in panel
    # Fünf Gruppen, jede mit Namen (fieldset/legend) und echten Radiofeldern.
    legends = re.findall(r'<fieldset class="pick">\s*<legend>([^<]+)<', panel)
    assert legends == [
        "Design",
        "Stil der Startseite",
        "Hintergrundbild",
        "Akzentfarbe",
        "Bewegung",
    ]
    groups = {
        "theme": THEMES,
        "home_style": HOME_STYLES,
        "background": USER_CHOICES,
        "accent": ACCENTS,
        "motion": MOTIONS,
    }
    for name, choices in groups.items():
        values = re.findall(rf'<input type="radio" name="{name}" value="([^"]*)"', panel)
        assert values == list(choices), name
        # Genau eine Wahl je Gruppe ist gesetzt: die Vorgabe.
        assert len(re.findall(rf'name="{name}" value="[^"]*" checked', panel)) == 1, name
    for name, default in (("home_style", "A"), ("accent", ""), ("motion", "")):
        assert f'name="{name}" value="{default}" checked' in panel
    # Jede Wahl trägt ihren Namen als Text; Miniaturen und Farbfelder sind Schmuck.
    assert panel.count('class="opt-name"') == sum(len(choices) for choices in groups.values())
    for label in (*HOME_STYLES.values(), *ACCENTS.values(), *MOTIONS.values()):
        assert f'<span class="opt-name">{label}</span>' in panel
    decoration = re.findall(r'<span class="(?:thumb|swatch)[^>]*>', panel)
    assert len(decoration) == len(THEMES) + len(HOME_STYLES) + len(USER_CHOICES) + len(ACCENTS)
    assert all("aria-hidden" in tag for tag in decoration)
    assert "style=" not in panel
    # Die Standardseite bleibt in ihrem eigenen Reiter.
    assert "start_app" not in panel


def test_saving_puts_the_choice_on_every_page(admin: TestClient, tmp_path: Path) -> None:
    assert html_tag(admin.get("/").text) == '<html lang="de">'
    assert 'class="home" data-home-style="A"' in main_tag(admin.get("/").text)
    saved = admin.post(
        "/account/theme",
        data={
            "csrf_token": csrf_from(admin.get("/account").text),
            "theme": "dark",
            "home_style": "D",
            "accent": "violet",
            "motion": "off",
            "background": "none",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert saved.headers["location"] == "/account?msg=theme_saved#darstellung"
    expected = '<html lang="de" data-theme="dark" data-accent="violet" data-motion="off">'
    for path in ("/", "/account", "/tickets/", "/certmanager/"):
        assert html_tag(admin.get(path).text) == expected, path
    assert 'data-home-style="D"' in main_tag(admin.get("/").text)
    account = admin.get("/account?msg=theme_saved").text
    assert "Die Darstellung ist gespeichert." in account
    for name, value in (("home_style", "D"), ("accent", "violet"), ("motion", "off")):
        assert f'name="{name}" value="{value}" checked' in account

    with closing(sqlite3.connect(tmp_path / "portal.sqlite3")) as conn:
        rows = conn.execute(
            "SELECT actor, target, outcome FROM audit_log WHERE action = ?",
            ("Eigene Darstellung setzen",),
        ).fetchall()
    target = "admin: Design=Dunkel, Stil=Kompakt, Akzent=Violett, Bewegung=Aus, Bild=Kein Bild"
    assert rows == [("admin", target, "ok")]

    # Zurück auf die Vorgaben: Die Attribute verschwinden wieder.
    assert save(admin, home_style="A", accent="", motion="") == 303
    assert html_tag(admin.get("/tickets/").text) == '<html lang="de">'
    assert 'data-home-style="A"' in main_tag(admin.get("/").text)


def test_a_missing_field_keeps_the_choice(admin: TestClient) -> None:
    assert save(admin, home_style="B", accent="green", motion="off") == 303
    # Ein Formular ohne die neuen Felder (etwa ein altes Lesezeichen) ändert nur das Design.
    assert save(admin, theme="grey") == 303
    assert html_tag(admin.get("/").text) == (
        '<html lang="de" data-theme="grey" data-accent="green" data-motion="off">'
    )
    assert 'data-home-style="B"' in main_tag(admin.get("/").text)


@pytest.mark.parametrize(
    "field", [{"home_style": "C"}, {"home_style": "1"}, {"accent": "pink"}, {"motion": "on"}]
)
def test_unknown_values_are_rejected_and_nothing_is_saved(
    admin: TestClient, field: dict[str, str]
) -> None:
    token = csrf_from(admin.get("/account").text)
    data = {"csrf_token": token, "theme": "dark", "accent": "teal", **field}
    assert admin.post("/account/theme", data=data).status_code == 400
    assert html_tag(admin.get("/").text) == '<html lang="de">'
    assert 'data-home-style="A"' in main_tag(admin.get("/").text)


def test_the_post_needs_the_token_and_every_role_may_save(
    client: TestClient, repository: Repository
) -> None:
    repository.create_user("liest", OTHER, ROLE_VIEWER, apps=["tickets"])
    login(client, "liest", OTHER)
    refused = client.post("/account/theme", data={"csrf_token": "x", "theme": "", "accent": "teal"})
    assert refused.status_code == 403
    assert own_account_post("/account/theme")
    assert save(client, accent="teal", home_style="D") == 303
    assert html_tag(client.get("/").text) == '<html lang="de" data-accent="teal">'


def test_the_repository_takes_only_known_keys(repository: Repository, settings: Settings) -> None:
    repository.create_user("erika", OTHER, ROLE_USER)
    for wrong in ({"home_style": "C"}, {"accent": "blau"}, {"motion": "aus"}):
        with pytest.raises(ValueError, match="Unbekannte Wahl"):
            repository.set_appearance("erika", **wrong)
    repository.set_appearance("erika", accent="berry")
    repository.set_appearance("erika", home_style="B")
    with closing(sqlite3.connect(settings.database_path)) as conn:
        row = conn.execute("SELECT home_style, accent, motion FROM users").fetchall()
    assert ("B", "berry", "") in row


def test_pages_without_a_session_carry_the_defaults(client: TestClient) -> None:
    page = client.get("/login").text
    assert html_tag(page) == '<html lang="de">'
    assert "home.js" not in page


# --- Startseite: ein Markup, vier Stile ----------------------------------------------------------


def tiles_of(page: str) -> str:
    body = page[page.index("<h1>Anwendungen</h1>") : page.index("</main>")]
    return re.sub(r"<script[^>]*></script>", "", body).strip()


def test_every_style_renders_the_same_tiles(admin: TestClient) -> None:
    pages: dict[str, str] = {}
    for style in HOME_STYLES:
        assert save(admin, home_style=style) == 303
        pages[style] = admin.get("/").text
        assert (
            f'<main id="inhalt" tabindex="-1" class="home" data-home-style="{style}">'
            in (pages[style])
        )
    # Der Stil ist nur das Attribut: Die Kacheln sind in allen vieren dieselben.
    assert list(pages) == ["A", "B", "D", "0"]
    assert len({tiles_of(page) for page in pages.values()}) == 1
    home = pages["A"]
    assert home.count('<a class="tile" href=') == len(KNOWN_APPS)
    assert home.count('<span class="tile-body">') == len(KNOWN_APPS)
    assert home.count('<span class="tile-go" aria-hidden="true">') == len(KNOWN_APPS)
    # Die Beschreibung steht im Link und gehört damit in jedem Stil zu seinem Namen.
    tile = home[home.index('<a class="tile" href="/certmanager/">') :]
    tile = tile[: tile.index("</a>")]
    assert re.search(
        r'<span class="tile-title">[^<]+</span>\s*<span class="tile-desc muted">', tile
    )
    # Farbton an der Kachel (für Rahmen und Schein) und wie bisher am Symbol.
    assert '<li class="tone-certmanager">' in home
    assert '<span class="tile-icon tone-certmanager"><svg class="app-icon"' in home
    # Der Platz für einen Zähler bleibt leer, bis ihn jemand setzt.
    assert "tile-metric" not in home
    # Gruppen: Überschrift und Liste gehören zusammen.
    titles = home.count('<h2 class="group-title" id="gruppe-')
    assert home.count('<section class="home-group">') == titles
    assert '<ul class="tiles" aria-labelledby="gruppe-1">' in home
    # Das Skript (Zeigerposition in B, Platz der Beschreibung in D) lädt nur, wer es nutzt.
    for style in "A0":
        assert "home.js" not in pages[style]
    for style in "BD":
        assert '<script src="/-/static/home.js?v=' in pages[style]
    assert "<script>" not in pages["B"]
    assert "style=" not in tiles_of(pages["B"])


def test_classic_style_can_be_chosen_and_is_kept(admin: TestClient, tmp_path: Path) -> None:
    # Seit 4.13.0: das Aussehen bis 4.9 als vierte Wahl, hinter den dreien von 4.10.0.
    assert list(HOME_STYLES.items())[-1] == ("0", "Klassisch")
    assert valid_home_style("0") == "0"
    panel = admin.get("/account").text
    assert '<span class="thumb mini-0" aria-hidden="true">' in panel
    assert (
        '<span class="opt-name">Klassisch</span><span class="opt-sub">Schlichte Karten ohne'
        in panel
    )
    assert save(admin, home_style="0") == 303
    home = admin.get("/").text
    assert 'class="home" data-home-style="0"' in main_tag(home)
    assert 'name="home_style" value="0" checked' in admin.get("/account").text
    with closing(sqlite3.connect(tmp_path / "portal.sqlite3")) as conn:
        stored = conn.execute("SELECT home_style FROM users WHERE username = 'admin'").fetchone()
        logged = conn.execute(
            "SELECT target FROM audit_log WHERE action = ?", ("Eigene Darstellung setzen",)
        ).fetchone()
    assert stored == ("0",)
    assert "Stil=Klassisch" in logged[0]
    # Die Vorgabe bleibt A: Ein neues Konto und ein ungültiger Wert in der Datenbank zeigen A.
    assert HOME_STYLE_CARDS == "A"
    with closing(sqlite3.connect(tmp_path / "portal.sqlite3")) as conn, conn:
        conn.execute("UPDATE users SET home_style = 'C' WHERE username = 'admin'")
    assert 'data-home-style="A"' in main_tag(admin.get("/").text)
    assert valid_home_style("C") == valid_home_style("") == valid_home_style(0) == "A"


def test_classic_style_looks_as_before_4_10(client: TestClient) -> None:
    css = client.get("/-/static/style.css").text
    home = css[css.index("/* ==== Startseite") : css.index("/* Verwaltung: Seitenleiste")]
    block = home[home.index("/* ---- 0: Klassisch") : home.index("/* ---- Bewegung")]
    rules = dict(re.findall(r'\n((?:main)?\[data-home-style="0"\][^{]*) \{([^}]+)\}', block))
    # Raster, Karte, Name und Symbol mit den Werten bis 4.9.
    grid = rules['[data-home-style="0"] .tiles']
    assert "minmax(min(240px, 100%), 1fr)" in grid
    assert "gap: 16px;" in grid
    tile = rules['[data-home-style="0"] .tile']
    assert "padding: 16px;" in tile
    assert "border-radius: var(--radius);" in tile
    assert "box-shadow" not in tile
    assert rules['[data-home-style="0"] .tile:hover'].strip() == "border-color: var(--accent);"
    assert "color: var(--accent);" in rules['[data-home-style="0"] .tile-title']
    icon = rules['main[data-home-style="0"] .tile-icon']
    assert "width: 48px; height: 48px;" in icon
    assert "box-shadow: none;" in icon
    # Nur die Titel der Gruppen; der Block „Für mich“ darüber bleibt, wie er ist.
    assert "text-transform: none;" in rules['[data-home-style="0"] .home-group h2.group-title']
    # Was es bis 4.9 nicht gab, bleibt aus: kein Pfeil, keine Bewegung.
    assert not any(".tile-go" in selector for selector in rules)
    assert "\n.tile-go { display: none; }" in home
    moving = home[home.index("/* ---- Bewegung") :]
    assert '[data-home-style="0"]' not in moving[: moving.index("/* ---- Hintergrundbild")]
    assert "transition" not in block
    assert "animation" not in block


def test_the_tile_macro_has_a_place_for_a_counter() -> None:
    env = Environment(loader=FileSystemLoader(PACKAGE / "templates"), autoescape=True)
    macro = env.get_template("_tile.html").module.tile  # type: ignore[attr-defined]
    app = {"id": "tasks", "path": "/tasks", "title": "Aufgaben", "description": "Was ansteht"}
    plain = str(macro(app))
    assert "tile-metric" not in plain
    counted = str(macro(app, metric={"count": 5, "label": "fällig"}))
    assert '<span class="tile-metric"><span class="tile-count">5</span>' in counted
    assert '<span class="visually-hidden">fällig</span>' in counted
    assert counted.replace(counted[counted.index('<span class="tile-metric">') :], "") in plain


def test_home_keeps_the_anchor_for_the_blocks_above_the_tiles() -> None:
    source = (PACKAGE / "templates" / "home.html").read_text(encoding="utf-8")
    assert source.count("{# home-widgets #}") == 1
    assert source.index("<h1>") < source.index("{# home-widgets #}") < source.index("{% for group")


def test_home_script_only_writes_measures_into_variables(client: TestClient) -> None:
    script = client.get("/-/static/home.js").text
    assert set(re.findall(r'setProperty\("(--[a-z]+)"', script)) == {"--mx", "--my", "--dx"}
    # Ohne Bewegung folgt nichts dem Zeiger: Einstellung des Systems und Wahl im Konto.
    assert "prefers-reduced-motion: reduce" in script
    assert 'getAttribute("data-motion") !== "off"' in script
    assert "innerHTML" not in script
    assert "setAttribute(" not in script


# --- Stile: Akzentfarbe, Bewegung, Hintergrundbild -----------------------------------------------


def _luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(one: str, other: str) -> float:
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _block(css: str, start: str) -> str:
    block = css[css.index(start) :]
    return block[: block.index("\n}\n")]


def _token(block: str, name: str) -> str:
    found = re.search(rf"--{name}: (#[0-9a-f]{{6}});", block)
    assert found, name
    return found.group(1)


def test_every_accent_is_readable_in_every_design(client: TestClient) -> None:
    css = client.get("/-/static/base.css").text
    designs = {
        "l": _block(css, ":root {"),
        "d": _block(css, ':root[data-theme="dark"] {'),
        "g": _block(css, ':root[data-theme="grey"] {'),
    }
    bar = _token(designs["l"], "bar-bg")
    tones = dict(re.findall(r'\[data-accent="([a-z]+)"\] \{([^}]+)\}', css))
    # Sechs Töne: Blau trägt nur das Farbfeld der Auswahl, die übrigen fünf auch das <html>.
    assert set(tones) == {"blue", *(key for key in ACCENTS if key)}
    for name, values in tones.items():
        for letter, design in designs.items():
            found = re.search(rf"--acc-{letter}: (#[0-9a-f]{{6}});", values)
            assert found, (name, letter)
            tone = found.group(1)
            # Link auf der Karte und auf der Seite; Schrift auf dem Hauptknopf.
            assert _contrast(tone, _token(design, "surface")) >= 4.5, (name, letter)
            assert _contrast(tone, _token(design, "bg")) >= 4.5, (name, letter)
            assert _contrast(_token(design, "accent-text"), tone) >= 4.5, (name, letter)
        # Marke und Fokusrahmen in der Leiste (immer dunkel): der Ton des dunklen Designs.
        dark = re.search(r"--acc-d: (#[0-9a-f]{6});", values)
        assert dark, name
        assert _contrast(dark.group(1), bar) >= 3, name
    # Blau im Farbfeld ist das Blau der Designs.
    for letter, design in designs.items():
        assert f"--acc-{letter}: {_token(design, 'accent')};" in tones["blue"]
    # Je Design greift der passende Ton, auch wenn das Design dem System folgt.
    assert "--accent: var(--acc-l);" in _block(css, ":root[data-accent] {")
    assert "--accent: var(--acc-d);" in _block(css, ':root[data-theme="dark"][data-accent] {')
    assert "--accent: var(--acc-g);" in _block(css, ':root[data-theme="grey"][data-accent] {')
    system = css[css.index(":root:not([data-theme])[data-accent] {") - 40 :]
    assert system.lstrip().startswith("@media (prefers-color-scheme: dark) {")
    assert "--accent: var(--acc-d);" in system[: system.index("\n  }\n")]


def test_the_accent_leaves_status_and_app_colours_alone(client: TestClient) -> None:
    css = client.get("/-/static/base.css").text
    rules = css[css.index("/* Akzentfarbe je Konto") : css.index("* { box-sizing: border-box; }")]
    set_here = set(re.findall(r"(--[a-z-]+):", rules))
    assert set_here == {
        "--acc-l",
        "--acc-d",
        "--acc-g",
        "--accent",
        "--accent-soft",
        "--bar-accent",
    }


def test_motion_is_short_gentle_and_can_be_switched_off(client: TestClient) -> None:
    css = client.get("/-/static/style.css").text
    home = css[css.index("/* ==== Startseite") : css.index("/* Verwaltung: Seitenleiste")]
    guarded = home[home.index("@media (prefers-reduced-motion: no-preference) {") :]
    guarded = guarded[: guarded.index("\n}\n")]
    moving = [line for line in home.splitlines() if re.search(r"\b(transition|animation):", line)]
    assert len(moving) >= 8
    for line in moving:
        # Nur ohne Wunsch nach weniger Bewegung und nur, wenn das Konto sie nicht abgewählt hat.
        assert line in guarded, line
        assert line.strip().startswith(':root:not([data-motion="off"]) '), line
        for value in re.findall(r"(?:transition|animation): ([^;]+);", line):
            times = [int(ms) for ms in re.findall(r"(\d+)ms", value)]
            assert times, line
            assert max(times) <= 300, line
            if "transition" in line:
                properties = re.findall(r"(?:^|, )([a-z-]+) \d+ms", value)
                assert properties, line
                assert set(properties) <= {"transform", "opacity"}, line
    delays = [int(ms) for ms in re.findall(r"animation-delay: (\d+)ms", guarded)]
    lengths = [int(ms) for ms in re.findall(r"animation: tile-[a-z]+ (\d+)ms", guarded)]
    assert max(delays) + max(lengths) <= 300
    for frames in re.findall(r"@keyframes tile-[a-z]+ \{ from \{([^}]+)\}", home):
        assert set(re.findall(r"([a-z-]+):", frames)) == {"opacity", "transform"}
    # Auch die Leiste der Neuigkeiten gleitet nicht mehr herein, wenn das Konto es abwählt.
    base = client.get("/-/static/base.css").text
    assert ':root:not([data-motion="off"]) dialog.news-drawer[open] .news-drawer-inner' in base


def test_compact_style_reserves_room_for_the_description(client: TestClient) -> None:
    css = client.get("/-/static/style.css").text
    rule = re.search(r'\n\[data-home-style="D"\] \.tile-desc \{([^}]+)\}', css)
    assert rule
    desc = rule.group(1)
    # Sichtbar wird sie über opacity: Sie bleibt Teil des Linknamens (kein display/visibility).
    assert "opacity: 0;" in desc
    assert "visibility" not in desc
    assert "display: none" not in desc
    # Ihre Höhe kommt aus dem Textfluss, damit sie in der freigehaltenen Zeile steht.
    assert "position: absolute;" in desc
    assert " top:" not in desc
    assert " bottom:" not in desc
    assert '[data-home-style="D"] .tile { display: block;' in css
    assert "padding-bottom: var(--room);" in css
    shown = '[data-home-style="D"] .tile:hover .tile-desc, [data-home-style="D"] '
    assert shown + ".tile:focus-visible .tile-desc { opacity: 1; pointer-events: auto; }" in css
    # Nur Finger: nichts bei Berührung, bei Tastaturfokus im Fluss der Kachel.
    touch = css[css.index("@media (hover: none) {") :]
    touch = touch[: touch.index("\n}\n")]
    assert '[data-home-style="D"] .tile:hover .tile-desc { opacity: 0;' in touch
    assert ".tile:focus-visible .tile-desc { position: static;" in touch


def test_background_image_puts_every_text_on_a_solid_surface(client: TestClient) -> None:
    css = client.get("/-/static/style.css").text
    flags = "--plate: var(--surface); --plate-line: var(--border); --plate-ink: var(--text);"
    # Dieselben drei Fälle wie die Regeln, die das Bild setzen (base.css).
    assert css.count(flags) == 3
    for selector in (
        ':root:is([data-theme="light"][data-bg~="light"], [data-theme="grey"][data-bg~="grey"],'
        ' [data-theme="dark"][data-bg~="dark"]) body {',
        ':root:not([data-theme])[data-bg~="light"] body {',
        ':root:not([data-theme])[data-bg~="dark"] body {',
    ):
        assert selector in css, selector
    # Überschriften und Fußzeile auf der Plakette, im Stil D die ganze Reihe auf einer Karte.
    assert "main.home > h1, h2.group-title {" in css
    plate = _block(css + "\n}\n", "main.home > h1, h2.group-title {")
    assert "background: var(--plate, transparent);" in plate
    assert "main.home + .portal-footer {" in css
    row = re.search(r'\n\[data-home-style="D"\] \.home-group \{([^}]+)\}', css)
    assert row
    assert "background: var(--plate, transparent);" in row.group(1)
    # Schrift auf der Plakette: Textfarbe auf Kartenfarbe, in jedem Design mindestens 4,5:1.
    base = client.get("/-/static/base.css").text
    for start in (":root {", ':root[data-theme="dark"] {', ':root[data-theme="grey"] {'):
        design = _block(base, start)
        assert _contrast(_token(design, "text"), _token(design, "surface")) >= 4.5
        assert _contrast(_token(design, "muted"), _token(design, "surface")) >= 4.5
        assert _contrast(_token(design, "text"), _token(design, "bg")) >= 4.5


# --- Migration -----------------------------------------------------------------------------------


def test_migration_131_keeps_users_and_starts_with_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    repository = Repository(database)
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    repository.create_user("max", OTHER, ROLE_VIEWER, apps=["tickets", "systems"])
    repository.set_theme("erika", "grey")
    with closing(sqlite3.connect(path)) as conn, conn:
        # Zurück auf den Stand vor 131; spätere Migrationen müssen hier mit zurück.
        assert latest_schema_version() == 147
        for column in ("home_style", "accent", "motion"):
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 130")
        before = conn.execute("SELECT id, username, role, theme FROM users ORDER BY id").fetchall()
        roles = conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0]
    assert len(before) == 2

    Database(path).migrate()

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 147
        after = conn.execute("SELECT id, username, role, theme FROM users ORDER BY id").fetchall()
        assert after == before
        assert conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0] == roles == 3
        rows = conn.execute("SELECT home_style, accent, motion FROM users").fetchall()
        assert rows == [("", "", ""), ("", "", "")]
    # Leer heißt Vorgabe: Stil A, Blau, Bewegung wie das System.
    with host_client(base_env(tmp_path)) as client:
        login(client, "erika", OTHER)
        assert html_tag(client.get("/").text) == '<html lang="de" data-theme="grey">'
        assert 'data-home-style="A"' in main_tag(client.get("/").text)

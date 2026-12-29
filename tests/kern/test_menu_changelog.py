"""Portal-Leiste mit Logo und Menü „Weitere Bereiche“, Release-Notizen im Portal (1.22.0)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal import __version__
from infraportal.changelog import anchor_for, load, parse


def test_parse_escapes_and_formats() -> None:
    intro, releases = parse(
        "# Changelog\n\nEinleitung mit [Link](https://example.test/x).\n\n"
        "## [2.0.0] - 2026-12-01\n\n### Neu\n\n"
        "- **Fett** und `<script>` als Code\n  mit Folgezeile <b>roh</b>\n- zweiter Punkt\n\n"
        "## [1.0.0] - 2026-01-01\n\nAbsatz.\n"
    )
    assert 'href="https://example.test/x"' in intro
    assert [r.version for r in releases] == ["2.0.0", "1.0.0"]
    first = str(releases[0].body)
    assert "<h3>Neu</h3>" in first
    assert "<strong>Fett</strong>" in first
    assert "<code>&lt;script&gt;</code>" in first
    assert "mit Folgezeile &lt;b&gt;roh&lt;/b&gt;" in first
    assert first.count("<li>") == 2
    assert releases[1].date == "2026-01-01"
    assert [r.count for r in releases] == [2, 0]
    assert anchor_for("1.0.0") == "v1.0.0"


def test_packaged_changelog_has_current_version() -> None:
    _, releases = load()
    assert releases
    assert releases[0].version == __version__


def test_changelog_page(logged_in: TestClient) -> None:
    info = logged_in.get("/info")
    assert f'href="/info/changes#v{__version__}"' in info.text
    assert "github.com" not in info.text
    page = logged_in.get("/info/changes")
    assert page.status_code == 200
    assert f'id="v{__version__}"' in page.text
    assert "installiert" in page.text
    # Die Version ist die Überschrift ihrer Zeile; der Inhalt beginnt mit <h3>.
    assert f'<summary><h2 class="release-version">{__version__}</h2>' in page.text
    assert page.text.count('<h2 class="release-version">') == page.text.count(
        '<details class="changelog"'
    )


def test_changelog_is_one_list_with_only_two_versions_open(logged_in: TestClient) -> None:
    """Je Version eine Zeile; offen sind die installierte und die neueste."""
    _, releases = load()
    text = logged_in.get("/info/changes").text
    assert text.count('<details class="changelog"') == len(releases)
    assert text.count('class="card') == 1, "ein Kasten für die Liste, keiner je Version"
    wanted = {releases[0].version, __version__}
    for release in releases:
        start = text.index(f'<section class="release" id="{release.anchor}">')
        tag = text[text.index("<details", start) : text.index("<summary>", start)]
        assert f'data-fold="{release.anchor}"' in tag
        assert (" open" in tag) == (release.version in wanted), release.version
    # Ein Link mit Sprungmarke öffnet seine Version über fold.js (<section id> um <details>).
    assert "/static/fold.js?v=" in text
    assert 'data-fold-set="open"' in text
    assert 'data-fold-set="closed"' in text
    newest = releases[0]
    assert f"{newest.count} Einträge" in text or f"{newest.count} Eintrag" in text


def test_changelog_needs_login(client: TestClient) -> None:
    gone = client.get("/info/changes", follow_redirects=False)
    assert gone.status_code in (302, 303)


def test_portalbar_menu_and_logo(logged_in: TestClient) -> None:
    for path in ("/", "/certmanager/", "/firewall/", "/adperm/"):
        page = logged_in.get(path).text
        assert 'class="portal-home"' in page, path
        assert "favicon.svg" in page, path
        assert 'class="portal-menu"' in page, path
        # Seit 3.16.0 stehen davor die Aufklappmenüs der Gruppen, ebenfalls <details>.
        start = page.index('class="portal-menu"')
        menu = page[start : page.index("</details>", start)]
        for entry in ("Vorschlagslisten", "Verwaltung", "API", "Info"):
            assert entry in menu, (path, entry)
        apps_nav = page[page.index('aria-label="Anwendungen"') : page.index('class="portal-menu"')]
        assert "Vorschlagslisten" not in apps_nav, path
        assert ">API<" not in apps_nav, path


def test_menu_marks_current_area(logged_in: TestClient) -> None:
    page = logged_in.get("/info").text
    assert '<summary title="Weitere Bereiche" class="current">' in page


def test_bold_spans_code_and_no_control_chars() -> None:
    from infraportal.changelog import CHANGELOG_PATH

    _, releases = parse("## [1.0.0]\n\n- **Werte in `portal.env`:** Rest\n")
    assert "<strong>Werte in <code>portal.env</code>:</strong> Rest" in str(releases[0].body)
    text = CHANGELOG_PATH.read_text(encoding="utf-8")
    assert not [c for c in text if ord(c) < 32 and c not in "\n\r\t"]


def test_archive_keeps_all_versions_in_order() -> None:
    """Es stehen 1.x und 2.x im Archiv, seit 4.0.0 auch 3.x; das Portal zeigt weiter
    alle Versionen."""
    load.cache_clear()
    versions = [r.version for r in load()[1]]
    assert versions[0] == __version__
    assert versions.index("3.72.0") < versions.index("3.0.0") < versions.index("2.17.0")
    assert versions.index("2.17.0") < versions.index("1.45.0")
    assert "[0.3.1]" in versions[-1]
    assert len(versions) == len(set(versions))


def test_each_changelog_file_holds_one_major_version() -> None:
    import re

    from infraportal.changelog import CHANGELOG_PATH, archive_paths

    files = [
        (CHANGELOG_PATH, {__version__.split(".")[0]}),
        *[
            (p, {p.name.split(".")[0], "0"} if p.name.startswith("1.") else {p.name.split(".")[0]})
            for p in archive_paths()
        ],
    ]
    assert [p.name for p, _ in files[1:]] == ["5.x.md", "4.x.md", "3.x.md", "2.x.md", "1.x.md"]
    for path, majors in files:
        text = path.read_text(encoding="utf-8")
        found = set(re.findall(r"^## \[(\d+)\.", text, re.M))
        assert found <= majors, (path.name, found)
        assert not [c for c in text if ord(c) < 32 and c not in "\n\r\t"], path.name

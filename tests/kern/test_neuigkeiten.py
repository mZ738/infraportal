"""Neuigkeiten des Portals (news.py, web/news.py): wer schreibt, wer was sieht, was „neu“ heißt."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import changelog, news
from infraportal.config import KNOWN_APPS, Settings
from infraportal.db import Database, latest_schema_version
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository
from infraportal.ui.kit import PORTAL_SESSION_CSP

from ..conftest import csrf_from, login, make_client, undo_ticket_reference

OTHER = "ein-anderes-langes-passwort"
LONG_AGO = "2020-01-01T00:00:00Z"
BUTTON_NEW = 'class="portal-news has-new"'
BUTTON_QUIET = 'class="portal-news"'
COUNT = '<span class="news-count" aria-hidden="true">'


def sql(settings: Settings, statement: str, *values: object) -> list[tuple]:
    with closing(sqlite3.connect(settings.database_path)) as conn, conn:
        return conn.execute(statement, values).fetchall()


def member(
    settings: Settings, repository: Repository, name: str, role: str, apps: list[str] | None
) -> TestClient:
    """Ein angemeldeter Benutzer, dessen Konto es schon lange gibt: Sonst gälte nichts als neu,
    was in derselben Sekunde veröffentlicht wird."""
    repository.create_user(name, OTHER, role, apps=apps)
    sql(settings, "UPDATE users SET created_at = ? WHERE username = ?", LONG_AGO, name)
    client = make_client(settings)
    assert login(client, name, OTHER).status_code == 303
    return client


def write(
    client: TestClient,
    title: str,
    *,
    topic: str = news.GENERAL,
    body: str = "Ein Text.",
    action: str = "publish",
    path: str = "/admin/news/new",
):
    page = client.get("/account").text
    return client.post(
        path,
        data={
            "csrf_token": csrf_from(page),
            "topic": topic,
            "title": title,
            "body": body,
            "action": action,
        },
        follow_redirects=False,
    )


def panel(client: TestClient):
    token = csrf_from(client.get("/account").text)
    return client.post("/news/panel", data={"csrf_token": token}, follow_redirects=False)


def post_id(settings: Settings, title: str) -> int:
    return sql(settings, "SELECT id FROM news_posts WHERE title = ?", title)[0][0]


@pytest.fixture
def admin(logged_in: TestClient, settings: Settings) -> TestClient:
    sql(settings, "UPDATE users SET created_at = ?", LONG_AGO)
    return logged_in


# --- Knopf in der Leiste ------------------------------------------------------------------------


def test_the_button_is_always_there_and_quiet_without_news(admin: TestClient) -> None:
    for path in ("/", "/account", "/news", "/systems/"):
        page = admin.get(path).text
        assert BUTTON_QUIET in page, path
        assert "has-new" not in page, path
        assert COUNT not in page, path
        assert 'aria-label="Neuigkeiten: keine neuen Beiträge"' in page, path
        assert 'data-news-panel="/news/panel"' in page, path
        # Den <dialog> der Leiste legt news.js an; in der Seite steht keiner.
        assert "<dialog" not in page, path
        assert "news.js" in page, path
        # Dass der Link einen Dialog öffnet, gilt nur mit Skript: news.js setzt das Attribut.
        assert "aria-haspopup" not in page[page.index('class="portal-news') :].split(">", 1)[0]
    assert 'link.setAttribute("aria-haspopup", "dialog");' in admin.get("/-/static/news.js").text
    # Ganz links, vor „Portal“; ohne Skript ein Link auf die Seite.
    bar = admin.get("/").text
    assert bar.index('<a href="/news" class="portal-news"') < bar.index('class="portal-home"')
    # Keine Kachel und kein Eintrag bei den Anwendungen.
    assert 'class="tile" href="/news' not in bar
    assert ">Neuigkeiten</a>" not in bar


def test_the_button_is_filled_and_counts_with_unread_news(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Erster Beitrag").status_code == 303
    for path in ("/", "/systems/"):
        page = erika.get(path).text
        assert BUTTON_NEW in page, path
        assert COUNT + "1</span>" in page, path
        assert 'aria-label="Neuigkeiten: 1 neuer Beitrag"' in page, path
    assert write(admin, "Zweiter Beitrag").status_code == 303
    page = erika.get("/").text
    assert COUNT + "2</span>" in page
    assert 'aria-label="Neuigkeiten: 2 neue Beiträge"' in page


def test_the_portal_may_call_itself_for_the_panel(admin: TestClient) -> None:
    """news.js lädt die Leiste per fetch: Ohne connect-src griffe default-src 'none'."""
    assert "connect-src 'self';" in PORTAL_SESSION_CSP
    assert admin.get("/news").headers["content-security-policy"] == PORTAL_SESSION_CSP


# --- Sichtbarkeit -------------------------------------------------------------------------------


def test_a_post_shows_only_to_who_may_open_its_app(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    nobody = member(settings, repository, "ohne", ROLE_USER, [])
    assert write(admin, "Für alle").status_code == 303
    assert write(admin, "Nur Server", topic="systems").status_code == 303
    assert write(admin, "Nur Firewall", topic="firewall").status_code == 303

    page = erika.get("/news").text
    assert "Für alle" in page
    assert "Nur Server" in page
    assert "Nur Firewall" not in page
    assert COUNT + "2</span>" in page
    assert 'href="/news?thema=systems"' in page
    assert "thema=firewall" not in page
    assert '<a href="/systems/">Zur Anwendung' in page
    # Direktaufruf mit dem fremden Thema: die ganze eigene Liste, nichts vom fremden.
    direct = erika.get("/news?thema=firewall")
    assert direct.status_code == 200
    assert "Nur Firewall" not in direct.text
    assert "Für alle" in direct.text

    page = nobody.get("/news").text
    assert "Für alle" in page
    assert "Nur Server" not in page
    assert "Nur Firewall" not in page
    assert COUNT + "1</span>" in page

    page = admin.get("/news").text
    assert all(title in page for title in ("Für alle", "Nur Server", "Nur Firewall"))


def test_the_panel_follows_the_same_rule(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Für alle").status_code == 303
    assert write(admin, "Nur Server", topic="systems").status_code == 303
    assert write(admin, "Nur Firewall", topic="firewall").status_code == 303
    answer = panel(erika)
    assert answer.status_code == 200
    assert "<html" not in answer.text
    assert "portalbar" not in answer.text
    assert "Für alle" in answer.text
    assert "Nur Server" in answer.text
    assert "Nur Firewall" not in answer.text
    assert '<a href="/news">Alle Neuigkeiten</a>' in answer.text
    assert answer.headers["cache-control"] == "no-store"
    # Bearbeiten und Löschen stehen nur auf der Seite, auch für Admins; die Leiste bietet
    # ihnen allein „Neuer Beitrag“.
    shown = panel(admin).text
    assert shown.count("/admin/news/") == 1
    assert "/edit" not in shown
    assert "/delete" not in shown


def test_the_filter_shows_one_topic(admin: TestClient) -> None:
    assert write(admin, "Für alle").status_code == 303
    assert write(admin, "Nur Server", topic="systems").status_code == 303
    page = admin.get("/news?thema=systems").text
    assert "Nur Server" in page
    assert "Für alle" not in page
    assert '<a href="/news?thema=systems" aria-current="true">' in page
    assert "Release-Notizen</a> unter Info" in page


def test_a_post_of_a_disabled_app_shows_only_to_admins(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Alt", topic="systems").status_code == 303
    sql(settings, "UPDATE news_posts SET topic = 'gibtesnicht'")
    assert "Alt" not in erika.get("/news").text
    assert COUNT not in erika.get("/").text
    assert "Alt" in admin.get("/news").text
    # Im Formular bleibt das Thema wählbar, sonst ginge es beim Speichern verloren.
    form = admin.get(f"/admin/news/{post_id(settings, 'Alt')}/edit").text
    assert '<option value="gibtesnicht" selected>' in form


# --- Entwürfe -----------------------------------------------------------------------------------


def test_a_draft_shows_only_to_admins(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    chef = member(settings, repository, "chef", ROLE_ADMIN, None)
    assert write(admin, "Noch nicht fertig", action="draft").status_code == 303
    assert sql(settings, "SELECT published_at FROM news_posts") == [(None,)]

    assert "Noch nicht fertig" not in erika.get("/news").text
    assert "Noch nicht fertig" not in panel(erika).text
    assert COUNT not in erika.get("/").text
    page = chef.get("/news").text
    assert "Noch nicht fertig" in page
    assert '<span class="news-flag">Entwurf</span>' in page
    # Ein Entwurf zählt für niemanden als neu.
    assert COUNT not in page

    number = post_id(settings, "Noch nicht fertig")
    done = write(admin, "Jetzt fertig", path=f"/admin/news/{number}/edit")
    assert done.headers["location"] == "/news?msg=news_published"
    page = erika.get("/news").text
    assert "Jetzt fertig" in page
    assert COUNT + "1</span>" in page


def test_saving_as_draft_takes_a_post_back(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Zu früh").status_code == 303
    number = post_id(settings, "Zu früh")
    back = write(admin, "Zu früh", action="draft", path=f"/admin/news/{number}/edit")
    assert back.headers["location"] == "/news?msg=news_draft"
    assert "Zu früh" not in erika.get("/news").text


# --- Schreiben nur für Admins -------------------------------------------------------------------


@pytest.mark.parametrize("role", [ROLE_USER, ROLE_VIEWER])
def test_only_admins_write(
    admin: TestClient, settings: Settings, repository: Repository, role: str
) -> None:
    other = member(settings, repository, "erika", role, ["systems"])
    assert write(admin, "Bleibt").status_code == 303
    number = post_id(settings, "Bleibt")

    page = other.get("/news").text
    assert "Neuer Beitrag" not in page
    assert "/admin/news/" not in page
    # Die Leiste bietet "Neuer Beitrag" nur Admins an.
    assert "/admin/news/" not in panel(other).text
    assert 'href="/admin/news/new">Neuer Beitrag</a>' in panel(admin).text
    assert other.get("/admin/news/new").status_code == 403
    assert other.get(f"/admin/news/{number}/edit").status_code == 403
    # Auch der direkte POST mit gültigem eigenem Token.
    assert write(other, "Eingeschleust").status_code == 403
    assert write(other, "Geändert", path=f"/admin/news/{number}/edit").status_code == 403
    token = csrf_from(other.get("/account").text)
    gone = other.post(f"/admin/news/{number}/delete", data={"csrf_token": token, "confirm": "1"})
    assert gone.status_code == 403
    assert sql(settings, "SELECT title FROM news_posts") == [("Bleibt",)]


def test_the_form_reports_errors_at_the_field(admin: TestClient, settings: Settings) -> None:
    answer = write(admin, "   ", body="")
    assert answer.status_code == 400
    assert "<title>Fehler: Neuer Beitrag" in answer.text
    assert 'href="#field-title"' in answer.text
    assert 'href="#field-body"' in answer.text
    assert 'name="title" value="   " maxlength="120" required' in answer.text
    assert answer.text.count('aria-invalid="true"') == 2
    assert write(admin, "x" * (news.MAX_TITLE + 1)).status_code == 400
    assert write(admin, "Titel", body="x" * (news.MAX_BODY + 1)).status_code == 400
    wrong = write(admin, "Titel", topic="gibtesnicht")
    assert wrong.status_code == 400
    assert "Bitte ein Thema aus der Auswahl wählen." in wrong.text
    # Die Eingaben bleiben stehen.
    kept = write(admin, "", body="Mein Text bleibt", topic="systems")
    assert "Mein Text bleibt</textarea>" in kept.text
    assert '<option value="systems" selected>' in kept.text
    assert sql(settings, "SELECT COUNT(*) FROM news_posts") == [(0,)]
    assert write(admin, "x" * news.MAX_TITLE, body="ä" * news.MAX_BODY).status_code == 303


def test_the_form_offers_every_app_by_its_title(admin: TestClient, settings: Settings) -> None:
    form = admin.get("/admin/news/new").text
    assert '<option value="portal" selected>Portal allgemein</option>' in form
    assert len(settings.apps) > 3
    for app in settings.apps:
        assert f'<option value="{app.id}">' in form, app.id
    assert ">Veröffentlichen</button>" in form
    assert ">Als Entwurf speichern</button>" in form
    assert news.GENERAL not in {app.id for app in KNOWN_APPS}


def test_delete_needs_the_confirmation(admin: TestClient, settings: Settings) -> None:
    assert write(admin, "Weg damit").status_code == 303
    number = post_id(settings, "Weg damit")
    page = admin.get("/news").text
    assert f'action="/admin/news/{number}/delete"' in page
    assert '<input type="checkbox" name="confirm" value="1" required>' in page
    token = csrf_from(page)
    unsure = admin.post(
        f"/admin/news/{number}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert unsure.headers["location"] == "/news?msg=news_confirm"
    assert sql(settings, "SELECT COUNT(*) FROM news_posts") == [(1,)]
    sure = admin.post(
        f"/admin/news/{number}/delete",
        data={"csrf_token": token, "confirm": "1"},
        follow_redirects=False,
    )
    assert sure.headers["location"] == "/news?msg=news_deleted"
    assert sql(settings, "SELECT COUNT(*) FROM news_posts") == [(0,)]
    assert admin.get(f"/admin/news/{number}/edit").status_code == 404
    again = admin.post(f"/admin/news/{number}/delete", data={"csrf_token": token, "confirm": "1"})
    assert again.status_code == 404


def test_every_change_is_in_the_audit_log(admin: TestClient, settings: Settings) -> None:
    assert write(admin, "Protokolliert", topic="systems", action="draft").status_code == 303
    number = post_id(settings, "Protokolliert")
    assert write(admin, "Protokolliert neu", path=f"/admin/news/{number}/edit").status_code == 303
    token = csrf_from(admin.get("/news").text)
    admin.post(f"/admin/news/{number}/delete", data={"csrf_token": token, "confirm": "1"})
    rows = sql(
        settings,
        "SELECT actor, action, target, outcome FROM audit_log"
        " WHERE action LIKE 'Neuigkeit %' ORDER BY id",
    )
    assert rows == [
        ("admin", "Neuigkeit anlegen", f"#{number} Protokolliert (systems, Entwurf)", "ok"),
        (
            "admin",
            "Neuigkeit ändern",
            f"#{number} Protokolliert neu (portal, veröffentlicht)",
            "ok",
        ),
        (
            "admin",
            "Neuigkeit löschen",
            f"#{number} Protokolliert neu (portal, veröffentlicht)",
            "ok",
        ),
    ]
    # Ein abgewiesenes Formular schreibt nichts.
    assert write(admin, "").status_code == 400
    assert len(sql(settings, "SELECT 1 FROM audit_log WHERE action LIKE 'Neuigkeit %'")) == 3


def test_a_refused_write_is_noted(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(erika, "Eingeschleust").status_code == 403
    rows = sql(
        settings, "SELECT actor, outcome FROM audit_log WHERE action = ?", "POST /admin/news/new"
    )
    assert rows == [("erika", "abgewiesen")]


# --- Neu und gesehen ----------------------------------------------------------------------------


def test_the_page_shows_new_once_and_then_marks_seen(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Frisch").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    first = erika.get("/news").text
    assert '<span class="news-flag new">Neu</span>' in first
    assert '<time datetime="2026-01-01T08:00:00Z">01.01.2026</time>' in first
    second = erika.get("/news").text
    assert "news-flag new" not in second
    assert "Frisch" in second
    assert BUTTON_QUIET in second
    assert COUNT not in second
    assert len(sql(settings, "SELECT 1 FROM news_seen")) == 1


def test_opening_the_panel_marks_seen_but_only_with_the_token(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Frisch").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    # Weder ein Link noch ein Formular aus fremder Quelle markiert etwas.
    assert erika.get("/news/panel").status_code == 405
    assert erika.post("/news/panel", data={"csrf_token": "falsch"}).status_code == 403
    assert erika.post("/news/panel").status_code == 403
    assert sql(settings, "SELECT COUNT(*) FROM news_seen") == [(0,)]
    assert COUNT + "1</span>" in erika.get("/").text

    first = panel(erika).text
    assert '<span class="news-flag new">Neu</span>' in first
    assert '<h3 class="news-title">Frisch</h3>' in first
    assert COUNT not in erika.get("/").text
    assert "news-flag new" not in panel(erika).text
    # Das Öffnen der Leiste steht nicht im Änderungsprotokoll.
    assert sql(settings, "SELECT COUNT(*) FROM audit_log WHERE action LIKE '%/news/panel'") == [
        (0,)
    ]


def test_read_only_and_restricted_users_can_open_the_panel(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    viewer = member(settings, repository, "liest", ROLE_VIEWER, ["systems"])
    narrow = member(settings, repository, "eng", ROLE_USER, ["systems"])
    repository.set_teams("eng", ("Team A",), restricted=True)
    assert write(admin, "Frisch").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    for client in (viewer, narrow):
        assert COUNT + "1</span>" in client.get("/").text
        answer = panel(client)
        assert answer.status_code == 200
        assert "Frisch" in answer.text
        assert COUNT not in client.get("/").text
    assert sql(settings, "SELECT COUNT(*) FROM news_seen") == [(2,)]


def test_the_panel_needs_a_session(client: TestClient) -> None:
    answer = client.post("/news/panel", follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/login")
    answer = client.get("/news", follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/login?next=%2Fnews"


def test_posts_from_before_the_account_are_not_new(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    assert write(admin, "Von früher").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    repository.create_user("neu", OTHER, ROLE_USER, apps=["systems"])
    sql(settings, "UPDATE users SET created_at = '2026-02-01T08:00:00Z' WHERE username = 'neu'")
    fresh = make_client(settings)
    assert login(fresh, "neu", OTHER).status_code == 303
    page = fresh.get("/news").text
    assert "Von früher" in page
    assert "news-flag new" not in page
    assert COUNT not in page
    assert BUTTON_QUIET in page
    # Nichts zu merken: Der Aufruf der Seite schreibt dann auch nichts.
    assert sql(settings, "SELECT COUNT(*) FROM news_seen") == [(0,)]


def test_own_posts_are_not_new_for_the_author(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    chef = member(settings, repository, "chef", ROLE_ADMIN, None)
    assert write(admin, "Von mir").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    own = admin.get("/news").text
    assert "Von mir" in own
    assert "news-flag new" not in own
    assert COUNT not in own
    other = chef.get("/news").text
    assert "news-flag new" in other
    assert COUNT + "1</span>" in other


def test_editing_does_not_make_a_post_new_again(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Mit Tippfehler").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    assert "news-flag new" in erika.get("/news").text
    number = post_id(settings, "Mit Tippfehler")
    assert write(admin, "Ohne Tippfehler", path=f"/admin/news/{number}/edit").status_code == 303
    assert sql(settings, "SELECT published_at FROM news_posts") == [("2026-01-01T08:00:00Z",)]
    page = erika.get("/news").text
    assert "Ohne Tippfehler" in page
    assert "news-flag new" not in page
    assert COUNT not in page


def test_the_list_has_pages(admin: TestClient, settings: Settings) -> None:
    for number in range(news.PAGE_SIZE + 1):
        sql(
            settings,
            "INSERT INTO news_posts (topic, title, body, published_at, created_at, created_by,"
            " updated_at, updated_by) VALUES ('portal', ?, 'Text', ?, ?, 'admin', ?, 'admin')",
            f"Beitrag {number:02d}",
            f"2026-01-{number + 1:02d}T08:00:00Z",
            LONG_AGO,
            LONG_AGO,
        )
    first = admin.get("/news").text
    assert first.count('<article class="news-post"') == news.PAGE_SIZE
    assert "Beitrag 20" in first
    assert "Beitrag 00" not in first
    assert first.index("Beitrag 20") < first.index("Beitrag 19")
    assert '<a href="/news?page=2"' in first
    assert "Beitrag 00" in admin.get("/news?page=2").text
    # Die Leiste zeigt nur die neuesten.
    assert panel(admin).text.count('<article class="news-post"') == news.PANEL_SIZE


# --- Text ---------------------------------------------------------------------------------------


def test_html_in_a_post_is_escaped(admin: TestClient) -> None:
    body = (
        "<img src=x onerror=alert(1)> und **fett** und `<b>Code</b>`\n\n"
        "- erster Punkt\n- [Link](https://example.test/x) und [böse](javascript:alert(1))\n\n"
        "### Keine Überschrift"
    )
    assert write(admin, "<script>alert(1)</script>", body=body).status_code == 303
    for text in (admin.get("/news").text, panel(admin).text):
        assert "<script>alert(1)</script>" not in text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
        assert "<img src=x" not in text
        assert "&lt;img src=x onerror=alert(1)&gt;" in text
        assert "<strong>fett</strong>" in text
        assert "<code>&lt;b&gt;Code&lt;/b&gt;</code>" in text
        assert "<li>erster Punkt</li>" in text
        assert '<a href="https://example.test/x" rel="noopener noreferrer">Link</a>' in text
        assert 'href="javascript:' not in text
        assert "<p>### Keine Überschrift</p>" in text


def test_render_text_reuses_the_changelog_markup() -> None:
    assert changelog.render_text("a\r\nb\r\n\r\n- c") == "<p>a b</p><ul><li>c</li></ul>"
    assert changelog.render_text("### x") == "<p>### x</p>"
    assert "<h3>" in changelog.parse("## [1.0.0]\n### Neu\n- x")[1][0].body


def test_clean_post_normalises_the_text() -> None:
    known = news.topics(KNOWN_APPS)
    topic, title, body = news.clean_post(
        "portal", "  Ein \t Titel\n ", "Zeile 1  \r\nZeile 2\r\n\r\n", known
    )
    assert (topic, title, body) == ("portal", "Ein Titel", "Zeile 1\nZeile 2")
    assert news.clean_body("a" + chr(7) + "b" + chr(0x202E) + "c") == "a b c"
    with pytest.raises(ValueError, match="Thema"):
        news.clean_post("fremd", "T", "B", known)
    assert news.clean_post("fremd", "T", "B", known, keep="fremd")[0] == "fremd"


# --- Migration ----------------------------------------------------------------------------------


def test_migration_124_keeps_users_and_may_run_twice(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    repository = Repository(database)
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    repository.create_user("max", OTHER, ROLE_VIEWER, apps=["tickets", "systems"])
    with closing(sqlite3.connect(path)) as conn, conn:
        # Zurück auf den Stand vor 124; spätere Migrationen müssen hier mit zurück. 125 legt
        # eine Tabelle an, wenn sie fehlt (Aufgaben, eigene Einstellungen), 126 baut sie um:
        # Für den zweiten Lauf muss sie weg, ebenso die Spalte aus 127. 129: nur eine Tabelle.
        # 130 legt eine Tabelle an, wenn sie fehlt, und füllt sie mit OR IGNORE.
        # 133 legt Tabellen an, wenn sie fehlen, und baut user_setup_steps wiederholbar um.
        # 134 bis 136 legen je eine Tabelle an, wenn sie fehlt. 137 trägt nur zwei
        # Einstellungen ein, wenn Automic benutzt wird (OR IGNORE), 139 ebenso für Azure DevOps.
        # 141 und 142 legen nur eine Tabelle an, wenn sie fehlt, 143 auch; es baut task_expiry
        # wiederholbar um. 144 ebenso mit report_subscriptions.
        # 145 legt nur eine Tabelle an, wenn sie fehlt.
        # 146 legt nur Tabellen an, wenn sie fehlen.
        # 147 legt nur Tabellen an, wenn sie fehlen.
        # 148 baut Tabellen nur um, wenn die Bedingung noch fehlt.
        # 149 legt nur Tabellen an, wenn sie fehlen.
        # 150 legt nur eine Tabelle an, wenn sie fehlt.
        assert latest_schema_version() == 150
        conn.execute("DROP TABLE news_seen")
        conn.execute("DROP TABLE news_posts")
        conn.execute("DROP TABLE task_user_options")  # 125, 126
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 123")
        before = conn.execute("SELECT id, username, role FROM users ORDER BY id").fetchall()
        roles = conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0]
    assert len(before) == 2

    Database(path).migrate()

    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 150
        assert conn.execute("SELECT id, username, role FROM users ORDER BY id").fetchall() == before
        assert conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0] == roles == 3
        assert conn.execute("SELECT COUNT(*) FROM news_posts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM news_seen").fetchone()[0] == 0
        # Ein zweiter Lauf (Tests anderer Migrationen spielen 124 erneut ab) lässt Daten stehen.
        conn.execute(
            "INSERT INTO news_posts (topic, title, body, created_at, created_by, updated_at,"
            " updated_by) VALUES ('portal', 'T', 'B', ?, 'erika', ?, 'erika')",
            (LONG_AGO, LONG_AGO),
        )
        conn.execute("DROP TABLE task_user_options")  # 125, 126
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 123")
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT title FROM news_posts").fetchall() == [("T",)]


def test_deleting_a_user_removes_the_seen_mark(
    admin: TestClient, settings: Settings, repository: Repository
) -> None:
    erika = member(settings, repository, "erika", ROLE_USER, ["systems"])
    assert write(admin, "Frisch").status_code == 303
    sql(settings, "UPDATE news_posts SET published_at = '2026-01-01T08:00:00Z'")
    assert panel(erika).status_code == 200
    assert sql(settings, "SELECT COUNT(*) FROM news_seen") == [(1,)]
    repository.delete_user("erika")
    assert sql(settings, "SELECT COUNT(*) FROM news_seen") == [(0,)]
    # Der Beitrag bleibt, auch wenn sein Verfasser geht.
    assert sql(settings, "SELECT COUNT(*) FROM news_posts") == [(1,)]

"""Seit 4.7.0: Standardseite je Konto (web/start_page.py), gewählt unter „Konto“."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import KNOWN_APPS, Settings
from infraportal.db import Database, latest_schema_version
from infraportal.reports.web.common import SUMMARY, TICKETS, VULN
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository, User
from infraportal.team_term import fill
from infraportal.web.common import own_account_post
from infraportal.web.start_page import (
    ADMIN,
    READ,
    SUB_PAGES,
    WRITE,
    start_choices,
    start_selection,
    start_target,
    start_title,
)

from ..conftest import TEST_PASSWORD, csrf_from, login, undo_ticket_reference

ROOT = Path(__file__).parent.parent.parent
OTHER = "ein-anderes-langes-passwort"
SPECIAL = "/tickets/special"
# Ordner der Anwendung, wo er anders heißt als ihre Kennung.
FOLDERS = {"certmanager": "certificates"}

# Knöpfe der Kopfzeilen, die nicht zur Auswahl stehen, mit Grund.
NOT_OFFERED = {
    # Legen etwas an: eine Aktion, keine Seite zum Ankommen.
    ("certmanager", "/certificates/new"),
    ("firewall", "/rules/new"),
    ("firewall", "/servers/new"),
    ("firewall", "/networks/new"),
    ("systems", "/servers/new"),
    ("tasks", "/new"),
    ("docs", "/new"),
    # Gibt es nur mit eingerichteter Anbindung (Bedingung in der Vorlage).
    ("certmanager", "/monitoring"),
    ("certmanager", "/tickets"),
    ("firewall", "/ports"),
    # Verlässt das Portal.
    ("monitoring", "/grafana"),
    # Die Anwendung selbst, sie steht als erster Eintrag ihrer Gruppe in der Auswahl.
    ("docs", "/"),
    ("git", "/"),
    ("tasks", "/"),
}


def paths_of(user: User, settings: Settings) -> list[str]:
    return [c.path for group in start_choices(user, settings.apps) for c in group.choices]


def member(repository: Repository, name: str, role: str, apps: list[str]) -> User:
    repository.create_user(name, OTHER, role, apps=apps)
    row = next(r for r in repository.user_rows() if r.username == name)
    return User(id=0, username=name, role=row.role, app_roles=row.app_roles)


def send(client: TestClient, app: str, sub: str = "", **extra: str) -> str:
    """Sendet die beiden Felder der Konto-Seite und nennt die Meldung."""
    page = client.get("/account").text
    assert 'action="/account/start-page" class="stack form-narrow keep-writable"' in page
    answer = client.post(
        "/account/start-page",
        data={"csrf_token": csrf_from(page), "start_app": app, "start_sub": sub, **extra},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"].endswith("#start")
    return answer.headers["location"].split("msg=")[1].split("#")[0]


def save(client: TestClient, path: str, **extra: str) -> str:
    """Wählt eine Seite der Auswahl wie der Browser: die Anwendung und, wenn ``path`` eine
    Unterseite ist, diese dazu."""
    found = re.fullmatch(r"(/[a-z]+/)(.*)", path)
    if found is None:
        assert path == ""
        return send(client, "", "", **extra)
    return send(client, found.group(1), path if found.group(2) else "", **extra)


def start_form(client: TestClient) -> str:
    return client.get("/account").text.split('id="start"')[1].split("</section>")[0]


def selected(form: str, field: str) -> list[str]:
    """Die vorgewählten Werte eines der beiden Felder."""
    select = form.split(f'name="{field}"')[1].split("</select>")[0]
    return re.findall(r'<option value="([^"]*)" selected>', select)


def sign_in(client: TestClient, name: str, **extra: str) -> str:
    client.cookies.clear()
    answer = login(client, name, TEST_PASSWORD if name == "admin" else OTHER, **extra)
    assert answer.status_code == 303
    return answer.headers["location"]


# --- Auswahl ------------------------------------------------------------------------------------


def nav_links(app_id: str) -> dict[str, str]:
    """Pfad → Beschriftung der Knöpfe in der Kopfzeile einer Anwendung (base.html)."""
    folder = FOLDERS.get(app_id, app_id)
    text = (ROOT / "src/infraportal" / folder / "templates/base.html").read_text(encoding="utf-8")
    block = re.search(r"{% block app_nav %}(.*?){% endblock %}", text, re.S)
    if block is None:
        return {}
    text = re.sub(r"{{ (TERM\.\w+) }}", lambda m: fill("{" + m[1] + "}"), block.group(1))
    found = re.findall(r'href="{{ prefix }}(/[^"{?]*)[^>]*>([^<{]+)</a>', text)
    return {path: " ".join(title.split()) for path, title in found}


def test_list_follows_the_navigation_of_the_apps() -> None:
    known = {app.id for app in KNOWN_APPS}
    assert set(SUB_PAGES) <= known
    for app in KNOWN_APPS:
        links = nav_links(app.id)
        offered = {page.path: page.title for page in SUB_PAGES.get(app.id, ())}
        if app.id == "reports":
            # Die Reiter der Berichte entstehen im Code (reports/web/app.py, tabs).
            assert offered == {
                SUMMARY: "Management-Summary",
                VULN: "Schwachstellen",
                TICKETS: "Tickets",
            }
            continue
        for path, title in offered.items():
            assert links.get(path) == title, (app.id, path)
        left_out = {path for path in links if path not in offered}
        assert left_out == {path for name, path in NOT_OFFERED if name == app.id}, app.id
    assert {name for name, _ in NOT_OFFERED} <= known


def test_admin_gets_every_enabled_app_with_its_pages(settings: Settings) -> None:
    admin = User(id=1, username="admin", role="admin")
    groups = start_choices(admin, settings.apps)
    assert [group.title for group in groups] == [app.title for app in settings.apps]
    for app, group in zip(settings.apps, groups, strict=True):
        assert group.choices[0].path == f"/{app.id}/"
        assert [c.path for c in group.choices[1:]] == [
            f"/{app.id}{page.path}" for page in SUB_PAGES.get(app.id, ())
        ]
    assert start_title(admin, settings.apps, SPECIAL) == "Tickets: Spezialfunktionen"
    assert start_title(admin, settings.apps, "/tickets/") == "Tickets"
    assert start_title(admin, settings.apps, "") == "Startseite"


def test_list_contains_only_what_the_user_may_open(
    settings: Settings, repository: Repository
) -> None:
    reader = member(repository, "liest", ROLE_VIEWER, ["tickets", "reports"])
    writer = member(repository, "schreibt", ROLE_USER, ["tickets", "reports", "ticketboard"])
    nobody = member(repository, "ohne", ROLE_USER, [])

    assert paths_of(nobody, settings) == []
    # Nur-Lesen: ohne die Seite für „Benutzer“ und ohne die für Admins; Berichte ohne die
    # Reiter der Anwendungen, die er nicht öffnen darf.
    assert paths_of(reader, settings) == [
        "/tickets/",
        "/tickets/orders",
        "/tickets/templates",
        "/reports/",
        "/reports/zusammenfassung",
    ]
    assert paths_of(writer, settings) == [
        "/tickets/",
        "/tickets/orders",
        "/tickets/templates",
        SPECIAL,
        "/ticketboard/",
        "/reports/",
        "/reports/zusammenfassung",
        "/reports/tickets",
    ]
    assert start_title(reader, settings.apps, SPECIAL) is None
    assert start_title(writer, settings.apps, "/tickets/check") is None
    assert start_title(writer, settings.apps, "/systems/") is None
    # Eine ausgeschaltete Anwendung fehlt, auch für Admins.
    admin = User(id=1, username="admin", role="admin")
    without = tuple(app for app in settings.apps if app.id != "tickets")
    assert start_target(admin, without, SPECIAL) is None
    assert start_target(admin, settings.apps, SPECIAL) == SPECIAL


def test_needs_are_known() -> None:
    for pages in SUB_PAGES.values():
        for page in pages:
            assert page.need in (READ, WRITE, ADMIN)
            assert page.path.startswith("/")
            assert len(page.path) > 1


@pytest.mark.parametrize("role", ["admin", ROLE_USER, ROLE_VIEWER])
def test_every_offered_page_opens(
    client: TestClient, settings: Settings, repository: Repository, role: str
) -> None:
    """Was in der Auswahl steht, öffnet sich für diese Rolle: kein 403, kein 404."""
    name = "admin"
    if role != "admin":
        name = "person"
        repository.create_user(name, OTHER, role)
    sign_in(client, name)
    page = client.get("/account").text
    offered = re.findall(r'<option value="(/[^"]+)"', page)
    assert f"/{settings.apps[0].id}/" in offered
    assert (SPECIAL in offered) == (role != ROLE_VIEWER)
    assert ("/tickets/check" in offered) == (role == "admin")
    wrong = {}
    for path in offered:
        status = client.get(path).status_code
        if status != 200:
            wrong[path] = status
    assert wrong == {}


# --- Speichern ----------------------------------------------------------------------------------


def test_saving_takes_only_a_value_from_the_own_list(
    client: TestClient, repository: Repository
) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    sign_in(client, "erika")
    page = client.get("/account").text
    assert '<option value="">Startseite</option>' in page
    assert '<optgroup label="Tickets" data-app="/tickets/">' in page
    assert "Server / Systeme" not in start_form(client)

    # Eine Seite, die es gibt, die das Konto aber nicht öffnen darf; eine erfundene; eine
    # fremde Adresse; die Seite für Admins. Jeder Wert scheitert in beiden Feldern.
    for value in (
        "/systems/",
        "/systems/patches",
        "/tickets/gibt-es-nicht",
        "https://fremd.example/",
        "//fremd.example/",
        "/tickets/check",
        "/tickets",
        "/admin/users",
        "/tickets/special?x=1",
        "x" * 500,
    ):
        for app, sub in ((value, ""), ("/tickets/", value), ("", value), (value, SPECIAL)):
            assert send(client, app, sub) == "start_page_invalid", (app, sub)
            assert repository.start_page_of("erika") == ""
    # Eine Unterseite ist kein Wert für das Feld „Anwendung“, die Anwendung keiner für
    # „Unterseite“.
    assert send(client, SPECIAL) == "start_page_invalid"
    assert send(client, SPECIAL, SPECIAL) == "start_page_invalid"
    assert send(client, "/tickets/", "/tickets/") == "start_page_invalid"
    assert repository.start_page_of("erika") == ""
    assert (
        "steht für dein Konto nicht zur Auswahl"
        in client.get("/account?msg=start_page_invalid").text
    )

    assert save(client, SPECIAL) == "start_page_saved"
    assert repository.start_page_of("erika") == SPECIAL
    assert f'<option value="{SPECIAL}" selected>Spezialfunktionen</option>' in start_form(client)
    # Ein abgelehnter Wert lässt die bisherige Wahl stehen.
    assert save(client, "/systems/") == "start_page_invalid"
    assert repository.start_page_of("erika") == SPECIAL

    assert save(client, "") == "start_page_removed"
    assert repository.start_page_of("erika") == ""


def test_two_fields_with_labels_and_script(client: TestClient, repository: Repository) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets", "ticketboard"])
    sign_in(client, "erika")
    page = client.get("/account").text
    form = start_form(client)
    for field, label in (("start_app", "Anwendung"), ("start_sub", "Unterseite")):
        assert (
            f'<label for="field-{field}">{label}<span class="hint" id="field-{field}-hint">' in form
        )
        assert (
            f'<select id="field-{field}" name="{field}" aria-describedby="field-{field}-hint"'
            in form
        )
    assert 'name="start_page"' not in page
    # Feld 1: Startseite und die Anwendungen; Feld 2: die Anwendung selbst (leer) und die
    # Unterseiten je Anwendung, für den Betrieb ohne JavaScript gruppiert.
    first = form.split('name="start_app"')[1].split("</select>")[0]
    assert re.findall(r'<option value="([^"]*)"', first) == ["", "/tickets/", "/ticketboard/"]
    assert "<optgroup" not in first
    second = form.split('name="start_sub"')[1].split("</select>")[0]
    assert '<option value="">Übersicht der Anwendung</option>' in second
    assert re.findall(r'<option value="([^"]*)"', second) == [
        "",
        "/tickets/orders",
        "/tickets/templates",
        SPECIAL,
    ]
    # Eine Anwendung ohne Unterseiten bekommt keine leere Gruppe.
    assert re.findall(r"<optgroup ([^>]*)>", second) == ['label="Tickets" data-app="/tickets/"']
    # Kein Inline-Script und kein Inline-Style (CSP); das Skript kommt aus /-/static/.
    assert '<script src="/-/static/start-page.js?v=' in page
    assert "<script>" not in page
    assert "style=" not in form
    assert client.get("/-/static/start-page.js").status_code == 200
    script = (ROOT / "src/infraportal/static/start-page.js").read_text(encoding="utf-8")
    assert "select[data-start-app]" in script
    assert "select[data-start-sub]" in script
    assert "optgroup[data-app]" in script
    # Gebaut wird nur das zweite Feld; das erste fasst das Skript nicht an (Fokus bleibt).
    assert ".focus(" not in script
    assert "app.value =" not in script


def test_both_fields_show_the_stored_choice(client: TestClient, repository: Repository) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets", "reports"])
    sign_in(client, "erika")
    form = start_form(client)
    assert selected(form, "start_app") == []
    assert selected(form, "start_sub") == []

    # Nur die Anwendung.
    assert send(client, "/reports/") == "start_page_saved"
    assert repository.start_page_of("erika") == "/reports/"
    form = start_form(client)
    assert selected(form, "start_app") == ["/reports/"]
    assert selected(form, "start_sub") == []

    # Anwendung und Unterseite.
    assert send(client, "/tickets/", SPECIAL) == "start_page_saved"
    assert repository.start_page_of("erika") == SPECIAL
    form = start_form(client)
    assert selected(form, "start_app") == ["/tickets/"]
    assert selected(form, "start_sub") == [SPECIAL]
    assert sign_in(client, "erika") == SPECIAL

    # Beide leer: Startseite.
    assert send(client, "", "") == "start_page_removed"
    assert repository.start_page_of("erika") == ""
    form = start_form(client)
    assert selected(form, "start_app") == []
    assert selected(form, "start_sub") == []


def test_page_of_another_app_is_refused(client: TestClient, repository: Repository) -> None:
    """Ohne JavaScript zeigt das zweite Feld die Unterseiten aller Anwendungen."""
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets", "reports"])
    sign_in(client, "erika")
    assert send(client, "/tickets/", "/tickets/orders") == "start_page_saved"
    for app, sub in (
        ("/reports/", SPECIAL),
        ("/tickets/", "/reports/zusammenfassung"),
        # „Startseite“ mit einer Unterseite: auch das passt nicht zusammen.
        ("", SPECIAL),
    ):
        assert send(client, app, sub) == "start_page_mismatch", (app, sub)
        assert repository.start_page_of("erika") == "/tickets/orders"
    message = client.get("/account?msg=start_page_mismatch").text
    assert "Die Unterseite gehört nicht zur gewählten Anwendung" in message
    # Eine Unterseite, die das Konto gar nicht öffnen darf, ist kein Paar, das nicht passt.
    assert send(client, "/reports/", "/tickets/check") == "start_page_invalid"
    assert send(client, "/reports/", "/reports/schwachstellen") == "start_page_invalid"
    assert repository.start_page_of("erika") == "/tickets/orders"


def test_selection_yields_only_paths_of_the_list(
    settings: Settings, repository: Repository
) -> None:
    """Jedes Paar aus den beiden Feldern ergibt genau die Seiten der Auswahl, nichts sonst."""
    for user in (
        User(id=1, username="admin", role="admin"),
        member(repository, "liest", ROLE_VIEWER, ["tickets", "reports"]),
        member(repository, "schreibt", ROLE_USER, ["tickets", "reports", "ticketboard"]),
    ):
        groups = start_choices(user, settings.apps)
        subs = ["", *(c.path for group in groups for c in group.pages)]
        reached = []
        for app in ["", *(group.path for group in groups)]:
            for sub in subs:
                path, problem = start_selection(user, settings.apps, app, sub)
                if problem is None:
                    assert path == (sub or app)
                    assert sub == "" or (app != "" and sub.startswith(app))
                    reached.append(path)
                else:
                    assert (path, problem) == ("", "start_page_mismatch")
        assert reached == ["", *paths_of(user, settings)]
        assert all(start_title(user, settings.apps, path) for path in reached)


def test_the_form_changes_only_the_own_account(client: TestClient, repository: Repository) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    repository.create_user("max", OTHER, ROLE_USER, apps=["tickets"])
    sign_in(client, "erika")
    assert save(client, SPECIAL, username="max") == "start_page_saved"
    assert repository.start_page_of("max") == ""
    assert repository.start_page_of("erika") == SPECIAL


def test_read_only_sets_the_own_start_page(
    client: TestClient, settings: Settings, repository: Repository
) -> None:
    assert own_account_post("/account/start-page")
    repository.create_user("liest", OTHER, ROLE_VIEWER, apps=["tickets"])
    sign_in(client, "liest")
    # Die Seite für die Rolle „Benutzer“ steht ihm nicht zur Auswahl.
    assert f'value="{SPECIAL}"' not in client.get("/account").text
    assert save(client, SPECIAL) == "start_page_invalid"
    assert save(client, "/tickets/orders") == "start_page_saved"
    assert repository.start_page_of("liest") == "/tickets/orders"
    assert sign_in(client, "liest") == "/tickets/orders"

    with closing(sqlite3.connect(settings.database_path)) as conn:
        rows = conn.execute(
            "SELECT actor, target, outcome FROM audit_log WHERE action = ?",
            ("Eigene Standardseite setzen",),
        ).fetchall()
    assert rows == [("liest", "liest: Tickets: Angelegt", "ok")]


def test_post_needs_session_and_token(client: TestClient, repository: Repository) -> None:
    fields = {"start_app": "/tickets/", "start_sub": SPECIAL}
    answer = client.post("/account/start-page", data=fields, follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/login")
    sign_in(client, "admin")
    answer = client.post("/account/start-page", data=fields, follow_redirects=False)
    assert answer.status_code == 403
    assert repository.start_page_of("admin") == ""


# --- Anmeldung ----------------------------------------------------------------------------------


def test_login_leads_to_the_start_page(client: TestClient, repository: Repository) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    # Ohne Wahl: Startseite wie bisher.
    assert sign_in(client, "erika") == "/"
    assert save(client, SPECIAL) == "start_page_saved"
    assert sign_in(client, "erika") == SPECIAL
    assert client.get(SPECIAL).status_code == 200
    # Die Startseite bleibt erreichbar, auch mit gewählter Standardseite.
    home = client.get("/", follow_redirects=False)
    assert home.status_code == 200
    # Schon angemeldet: /login führt wie bisher zur Startseite.
    assert client.get("/login", follow_redirects=False).headers["location"] == "/"
    # Ein leeres Ziel und die Startseite als Ziel zählen nicht als verlangtes Ziel.
    assert sign_in(client, "erika", next="") == SPECIAL
    assert sign_in(client, "erika", next="/") == SPECIAL
    assert sign_in(client, "erika", next="https://fremd.example/") == SPECIAL


def test_next_wins_over_the_start_page(client: TestClient, repository: Repository) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    repository.set_start_page("erika", SPECIAL)
    assert sign_in(client, "erika", next="/tickets/orders") == "/tickets/orders"
    assert sign_in(client, "erika", next="/account") == "/account"
    assert sign_in(client, "erika", next="/info?x=1") == "/info?x=1"
    # Ein Ziel in einer Anwendung ohne Recht verfällt wie bisher; dann gilt die Standardseite.
    assert sign_in(client, "erika", next="/systems/") == SPECIAL


def test_revoked_permission_leads_home(client: TestClient, repository: Repository) -> None:
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    repository.set_start_page("erika", SPECIAL)
    assert sign_in(client, "erika") == SPECIAL

    # Nur noch lesend in der Anwendung: Die Unterseite braucht die Rolle „Benutzer“.
    repository.set_app_role("erika", "tickets", ROLE_VIEWER)
    assert sign_in(client, "erika") == "/"
    assert client.get("/").status_code == 200
    # Die Wahl bleibt gespeichert, steht aber nicht mehr in der Auswahl.
    assert repository.start_page_of("erika") == SPECIAL
    assert (
        " selected>"
        not in client.get("/account").text.split('id="start"')[1].split("</section>")[0]
    )

    # Zugriff auf die Anwendung ganz entzogen.
    repository.set_start_page("erika", "/tickets/")
    repository.set_app_role("erika", "tickets", "none")
    assert sign_in(client, "erika") == "/"

    # Wieder freigegeben: Die Wahl gilt wieder.
    repository.set_app_role("erika", "tickets", ROLE_USER)
    assert sign_in(client, "erika") == "/tickets/"


def test_unknown_stored_value_leads_home(client: TestClient, repository: Repository) -> None:
    """Eine Seite, die es nicht mehr gibt, und ein Wert, der nie aus der Liste kam."""
    for stored in ("/tickets/entfernt", "https://fremd.example/", "//fremd.example/x", "/logout"):
        repository.set_start_page("admin", stored)
        assert sign_in(client, "admin") == "/", stored


def test_disabled_app_leads_home(tmp_path: Path) -> None:
    from infraportal.config import load_settings

    from ..conftest import base_env, make_client

    env = base_env(tmp_path)
    with make_client(load_settings(env)) as first:
        sign_in(first, "admin")
        assert save(first, SPECIAL) == "start_page_saved"
        assert sign_in(first, "admin") == SPECIAL
    with make_client(load_settings({**env, "APPS_DISABLED": "tickets"})) as second:
        assert sign_in(second, "admin") == "/"
        assert f'value="{SPECIAL}"' not in second.get("/account").text


def test_password_change_comes_first(client: TestClient, repository: Repository) -> None:
    repository.create_user("neu", OTHER, ROLE_USER, apps=["tickets"], must_change_password=True)
    repository.set_start_page("neu", SPECIAL)
    assert sign_in(client, "neu") == "/account?msg=password_change_required"
    # Solange die Änderung offen ist, zeigt die Konto-Seite nur das Passwort.
    assert 'id="start"' not in client.get("/account").text


# --- Migration ----------------------------------------------------------------------------------


def test_migration_122_keeps_users(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    database = Database(path)
    database.migrate()
    repository = Repository(database)
    repository.create_user("erika", OTHER, ROLE_USER, apps=["tickets"])
    repository.create_user("max", OTHER, ROLE_VIEWER, apps=["tickets", "systems"])
    with closing(sqlite3.connect(path)) as conn, conn:
        # Zurück auf den Stand vor 122; spätere Migrationen müssen hier mit zurück.
        # 123 ändert nur Daten, 124 und 125 legen nur Tabellen an, 126 baut die aus 125 um,
        # 127 ergänzt eine Spalte, 129 legt nur eine Tabelle an (wenn sie fehlt), 130 ebenso
        # und füllt sie mit OR IGNORE.
        # 133 legt Tabellen an, wenn sie fehlen, und baut user_setup_steps wiederholbar um.
        # 134 bis 136 legen je eine Tabelle an, wenn sie fehlt. 137 trägt nur zwei
        # Einstellungen ein, wenn Automic benutzt wird (OR IGNORE), 139 ebenso für Azure DevOps.
        # 141 und 142 legen nur eine Tabelle an, wenn sie fehlt, 143 auch; es baut task_expiry
        # wiederholbar um. 144 ebenso mit report_subscriptions.
        # 145 legt nur eine Tabelle an, wenn sie fehlt.
        # 146 legt nur Tabellen an, wenn sie fehlen.
        # 147 legt nur Tabellen an, wenn sie fehlen.
        # 148 baut Tabellen nur um, wenn die Bedingung noch fehlt.
        # 149, 150, 152 und 153 legen nur Tabellen an, wenn sie fehlen.
        assert latest_schema_version() == 153
        conn.execute("ALTER TABLE users DROP COLUMN start_page")
        conn.execute("DROP TABLE task_user_options")  # 125, 126
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 121")
        before = conn.execute("SELECT id, username, role FROM users ORDER BY id").fetchall()
        roles = conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0]
    assert len(before) == 2

    Database(path).migrate()

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 153
        after = conn.execute("SELECT id, username, role FROM users ORDER BY id").fetchall()
        assert after == before
        assert conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0] == roles == 3
        assert conn.execute("SELECT start_page FROM users").fetchall() == [("",), ("",)]
    assert Repository(Database(path)).start_page_of("erika") == ""

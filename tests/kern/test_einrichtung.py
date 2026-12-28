"""Einrichtungs-Dialog nach der Anmeldung (seit 4.10.0).

Neue Benutzer führt die erste Anmeldung durch Begrüßung, Design, Benachrichtigungsziel und
Zugriffstoken; bestehende sehen einmalig nur, was ihnen fehlt. Jeder Schritt lässt sich
übergehen, nichts wird erzwungen, und gespeichert wird über dieselben Wege wie unter „Konto“.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.integrations.azuredevops.client import AzureDevOpsError
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository
from infraportal.setupsteps import DESIGN, TARGET, TOKEN, WELCOME, SetupSteps
from infraportal.web import create_app
from infraportal.web.setup_steps import TOKEN_APPS

from ..conftest import OWN_PAT, FakeWorkItems, base_env, csrf_from, login

OTHER = "Ein-anderes-Passwort-2026!"
AZDO = "https://devops.example.test/Sammlung"
BASE = "/account/setup"
STEPS = (WELCOME, DESIGN, TARGET, TOKEN)
"""Die Schritte dieser Tests. Den Schritt „Sachgebiet“ gibt es hier nicht: Kein Konto hat ein
Sachgebiet, also steht keines zur Wahl (``tests/kern/test_sachgebiet_anfrage.py``)."""


@pytest.fixture(autouse=True)
def users_set_up() -> None:
    """Hier zählt der erste Tag: Benutzer entstehen ohne Einträge (ersetzt die Fixture aus
    ``conftest.py``)."""


@dataclass
class Azure(FakeWorkItems):
    """Azure DevOps, das ein Token auf Wunsch ablehnt."""

    reject: bool = False

    def with_pat(self, pat: str):
        own = super().with_pat(pat)
        if self.reject:

            def refuse() -> frozenset[str]:
                raise AzureDevOpsError("Azure DevOps antwortete mit HTTP 401: geheim-im-text")

            own.field_names = refuse  # type: ignore[method-assign]
        return own


@dataclass
class World:
    client: TestClient
    settings: Settings
    users: Repository
    steps: SetupSteps
    azure: Azure

    def user(self, name: str, role: str = ROLE_USER, apps: tuple[str, ...] = (), **more) -> int:
        return self.users.create_user(name, OTHER, role, apps=list(apps), **more).id

    def sign_in(self, name: str, **extra: str) -> str:
        self.client.cookies.clear()
        answer = login(self.client, name, OTHER, **extra)
        assert answer.status_code == 303, name
        return answer.headers["location"]

    def token(self) -> str:
        return csrf_from(self.client.get("/account").text)

    def post(self, step: str, **data: str):
        data.setdefault("csrf_token", self.token())
        data.setdefault("next", "")
        return self.client.post(f"{BASE}/{step}", data=data, follow_redirects=False)

    def audit(self) -> list[tuple[str, str, str]]:
        with Database(self.settings.database_path).connect() as conn:
            rows = conn.execute("SELECT actor, action, target FROM audit_log ORDER BY id")
            return [tuple(row) for row in rows]

    def receivers(self, user_id: int) -> list[tuple[str, int, int]]:
        with Database(self.settings.database_path).connect() as conn:
            rows = conn.execute(
                "SELECT name, enabled, is_default FROM user_receivers WHERE user_id = ?", (user_id,)
            )
            return [tuple(row) for row in rows]

    def has_pat(self, user_id: int) -> bool:
        with Database(self.settings.database_path).connect() as conn:
            return bool(
                conn.execute(
                    "SELECT 1 FROM user_devops_tokens WHERE user_id = ?", (user_id,)
                ).fetchone()
            )


def make_world(tmp_path: Path, **env: str) -> Iterator[World]:
    settings = load_settings({**base_env(tmp_path), "AZDO_URL": AZDO, "AZDO_PAT": "p" * 52, **env})
    database = Database(settings.database_path)
    database.migrate()
    azure = Azure()
    app = create_app(settings, start_scheduler=False, work_items=azure)
    with TestClient(app, base_url="https://portal.example.test") as client:
        yield World(client, settings, Repository(database), SetupSteps(database), azure)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    yield from make_world(tmp_path)


def step_names(page: str) -> list[str]:
    block = page[page.index('<nav class="setup-progress"') : page.index("</nav>")]
    return re.findall(r'<span class="setup-name">([^<]+)', block)


TARGET_FORM = {"name": "Mein Postfach", "kind": "email", "address": "anna@firma.example"}


# --- Wer den Dialog sieht -----------------------------------------------------------------------


def test_first_login_leads_a_new_user_through_welcome_and_design(world: World) -> None:
    world.user("anna")
    assert world.sign_in("anna") == f"{BASE}/welcome"
    page = world.client.get(f"{BASE}/welcome").text

    assert "<title>Einrichtung: Willkommen (Schritt 1 von 2)" in page
    assert '<p class="setup-count">Schritt 1 von 2</p>' in page
    assert step_names(page) == ["Willkommen", "Design"]
    assert page.count('aria-current="step"') == 1
    assert '<li class="current" aria-current="step">' in page
    assert "<h1>Willkommen, anna</h1>" in page
    # Ohne Rechte: klar gesagt, wer sie vergibt; kein Formular, um sie anzufragen.
    assert "<strong>Du hast noch keine Berechtigung.</strong>" in page
    assert "legt ein Admin unter Verwaltung → Benutzer fest" in page
    assert "Du gehörst noch keinem Sachgebiet an." in page
    # Ruhiger Kopf: kein Menü des Portals, nur Name und Abmelden.
    assert 'class="portalbar"' not in page
    assert '<form method="post" action="/logout" class="inline">' in page
    assert '<a class="skip-link" href="#inhalt">' in page
    # Content-Security-Policy und „ohne JavaScript bedienbar“.
    assert "<script" not in page
    assert " style=" not in page
    assert f'<a class="button primary" href="{BASE}/design">Weiter</a>' in page
    assert ">Später</a>" not in page  # an der Begrüßung gibt es nichts zu übergehen

    design = world.client.get(f"{BASE}/design").text
    assert '<p class="setup-count">Schritt 2 von 2</p>' in design
    assert f'<li class="done"><a href="{BASE}/welcome">' in design
    assert f'<a class="button setup-back" href="{BASE}/welcome">Zurück</a>' in design
    assert '<a class="button" href="/">Später</a>' in design
    assert "Speichern und fertig</button>" in design
    assert 'name="theme" value="dark"' in design
    assert 'name="background" value="none"' in design


def test_the_welcome_names_what_the_account_may_do(world: World) -> None:
    world.user("anna", apps=("tasks", "tickets"))
    world.users.set_app_role("anna", "tickets", ROLE_VIEWER)
    world.users.set_teams("anna", ("Betrieb", "Netz"), restricted=True)
    world.sign_in("anna")
    page = world.client.get(f"{BASE}/welcome").text
    assert "Du hast noch keine Berechtigung" not in page
    apps = page[page.index('<ul class="setup-apps">') : page.index("</ul>")]
    assert apps.count("<li>") == 2
    assert re.search(r"<strong>Aufgaben</strong>.*?lesen und schreiben", apps, re.S)
    assert re.search(r"<strong>Tickets</strong>.*?nur lesen", apps, re.S)
    assert "Betrieb, Netz. Du siehst nur Einträge dieser Sachgebiete." in page

    world.user("chef", ROLE_ADMIN)
    world.sign_in("chef")
    page = world.client.get(f"{BASE}/welcome").text
    assert "Als Admin nutzt du alle Anwendungen" in page
    assert "Du hast noch keine Berechtigung" not in page


def test_each_step_can_be_skipped_and_is_offered_once(world: World) -> None:
    anna = world.user("anna", apps=("tasks", "tickets"))
    assert world.sign_in("anna") == f"{BASE}/welcome"
    for number, step in enumerate(STEPS, 1):
        page = world.client.get(f"{BASE}/{step}").text
        assert f'<p class="setup-count">Schritt {number} von 4</p>' in page
    assert step_names(page) == ["Willkommen", "Design", "Benachrichtigungen", "Azure DevOps"]
    assert '<a class="button" href="/">Später</a>' in page
    # „Später“ ist ein Link: Gespeichert ist nichts.
    assert world.receivers(anna) == []
    assert not world.has_pat(anna)
    assert world.steps.shown(anna) == set(STEPS)
    # Kein zweites Angebot; die Sperren der Anwendungen gelten wie bisher.
    assert world.sign_in("anna") == "/"
    assert 'id="ziel-fehlt"' in world.client.get("/tasks/").text


def test_nothing_forces_the_dialog(world: World) -> None:
    world.user("anna", apps=("tasks",))
    assert world.sign_in("anna").startswith(BASE)
    # Wer die Adresse verlässt, wird nicht zurückgeholt.
    assert world.client.get("/", follow_redirects=False).status_code == 200
    assert world.client.get("/account", follow_redirects=False).status_code == 200
    assert world.client.get("/healthz").text == "ok"
    assert world.client.get("/-/static/base.css").status_code == 200


def test_an_abandoned_run_offers_the_unseen_steps_again(world: World) -> None:
    anna = world.user("anna", apps=("tasks",))
    world.sign_in("anna")
    world.client.get(f"{BASE}/welcome")
    assert world.steps.shown(anna) == {WELCOME}
    # Nächste Anmeldung: ohne die Begrüßung, die schon gezeigt wurde.
    assert world.sign_in("anna") == f"{BASE}/design"
    page = world.client.get(f"{BASE}/design").text
    assert step_names(page) == ["Design", "Benachrichtigungen"]
    assert '<p class="setup-count">Schritt 1 von 2</p>' in page
    assert "setup-back" not in page
    # Ein Schritt, der nicht zum Lauf gehört, führt an dessen Anfang.
    answer = world.client.get(f"{BASE}/welcome", follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (303, f"{BASE}/design")
    answer = world.client.get(f"{BASE}/gibt-es-nicht", follow_redirects=False)
    assert answer.headers["location"] == f"{BASE}/design"
    answer = world.client.get(BASE, follow_redirects=False)
    assert answer.headers["location"] == f"{BASE}/design"


def test_steps_follow_when_the_rights_arrive(world: World) -> None:
    anna = world.user("anna")
    world.sign_in("anna")
    for step in (WELCOME, DESIGN):
        world.client.get(f"{BASE}/{step}")
    assert world.sign_in("anna") == "/"

    world.users.set_app_role("anna", "tasks", ROLE_VIEWER)
    assert world.sign_in("anna") == f"{BASE}/target"
    page = world.client.get(f"{BASE}/target").text
    assert '<p class="setup-count">Schritt 1 von 1</p>' in page
    assert step_names(page) == ["Benachrichtigungen"]
    assert "Speichern und fertig</button>" in page
    assert world.sign_in("anna") == "/"

    # Nur-Lesen legt kein Ticket an: erst die Rolle „Benutzer“ macht das Token fällig.
    world.users.set_app_role("anna", "firewall", ROLE_VIEWER)
    assert world.sign_in("anna") == "/"
    world.users.set_app_role("anna", "firewall", ROLE_USER)
    assert world.sign_in("anna") == f"{BASE}/token"
    assert step_names(world.client.get(f"{BASE}/token").text) == ["Azure DevOps"]
    assert world.sign_in("anna") == "/"
    assert world.steps.shown(anna) == set(STEPS)


def test_who_has_everything_sees_nothing(world: World) -> None:
    anna = world.user("anna", apps=("tasks", "tickets"))
    for step in world.steps.offer(anna, (WELCOME, DESIGN)):
        world.steps.mark_shown(anna, step)
    assert world.sign_in("anna") == f"{BASE}/target"
    assert (
        world.post("target", **TARGET_FORM, enabled="1")
        .headers["location"]
        .startswith(f"{BASE}/token?msg=notif_receiver_added")
    )
    assert world.post("token", pat=OWN_PAT).headers["location"] == "/?msg=devops_saved"

    # Ein zweites Konto, das Ziel und Token schon hat, bekommt sie gar nicht erst angeboten.
    ben = world.user("ben", apps=("tasks", "tickets"))
    for step in world.steps.offer(ben, (WELCOME, DESIGN)):
        world.steps.mark_shown(ben, step)
    world.sign_in("ben")
    world.post("target", **TARGET_FORM, enabled="1")
    world.post("token", pat=OWN_PAT)
    world.steps.forget(ben)
    for step in world.steps.offer(ben, (WELCOME, DESIGN)):
        world.steps.mark_shown(ben, step)
    assert world.sign_in("ben") == "/"
    assert world.steps.shown(ben) == {WELCOME, DESIGN}


def test_token_apps_are_the_ones_that_require_an_own_token() -> None:
    # Dieselben Anwendungen, denen apps.py ``ticket_writer`` gibt (nur mit eigenem Token).
    source = (Path(__file__).parents[2] / "src/infraportal/web/apps.py").read_text("utf-8")
    calls = re.split(r"= create_(\w+)_app\(", source)[1:]
    writers = [
        name for name, body in zip(calls[::2], calls[1::2], strict=True) if "=ticket_writer" in body
    ]
    assert sorted(writers) == ["adcompare", "certificates", "firewall", "tickets"]
    assert sorted(TOKEN_APPS) == ["adcompare", "certmanager", "firewall", "tickets"]


def test_without_the_connections_the_steps_do_not_exist(tmp_path: Path) -> None:
    for number, env in enumerate(
        (
            {"APPS_DISABLED": "monitoring"},
            {"AZDO_URL": "http://devops.example.test/Sammlung"},
        )
    ):
        folder = tmp_path / str(number)
        folder.mkdir()
        for world in make_world(folder, **env):
            world.user("anna", apps=("tasks", "tickets"))
            world.sign_in("anna")
            names = step_names(world.client.get(f"{BASE}/welcome").text)
            missing = "Azure DevOps" if "AZDO_URL" in env else "Benachrichtigungen"
            assert missing not in names
            assert len(names) == 3


def test_no_azure_devops_means_no_token_step(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    Database(settings.database_path).migrate()
    Repository(Database(settings.database_path)).create_user(
        "anna", OTHER, ROLE_USER, apps=["tasks", "tickets"]
    )
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as client:
        assert login(client, "anna", OTHER).headers["location"] == f"{BASE}/welcome"
        page = client.get(f"{BASE}/welcome").text
        assert step_names(page) == ["Willkommen", "Design", "Benachrichtigungen"]
        token = csrf_from(page)
        answer = client.post(f"{BASE}/token", data={"csrf_token": token, "pat": OWN_PAT})
        assert answer.status_code == 404


# --- Ziel der Anmeldung -------------------------------------------------------------------------


def test_the_login_target_survives_the_dialog(world: World) -> None:
    world.user("anna", apps=("tasks",))
    assert world.sign_in("anna", next="/tasks/board") == f"{BASE}/welcome?next=%2Ftasks%2Fboard"
    page = world.client.get(f"{BASE}/welcome?next=%2Ftasks%2Fboard").text
    assert f'href="{BASE}/design?next=%2Ftasks%2Fboard">Weiter</a>' in page
    page = world.client.get(f"{BASE}/target?next=%2Ftasks%2Fboard").text
    assert '<a class="button" href="/tasks/board">Später</a>' in page
    assert '<input type="hidden" name="next" value="/tasks/board">' in page
    answer = world.post("target", **TARGET_FORM, enabled="1", next="/tasks/board")
    # Seiten der Anwendungen kennen die Meldungen des Portals nicht: ohne ``msg``.
    assert answer.headers["location"] == "/tasks/board"


def test_the_own_start_page_is_the_target_without_a_wish(world: World) -> None:
    world.user("anna", apps=("tasks",))
    world.users.set_start_page("anna", "/tasks/board")
    assert world.sign_in("anna") == f"{BASE}/welcome?next=%2Ftasks%2Fboard"
    # Auch ohne ``next`` in der Adresse endet der Dialog auf der Standardseite.
    assert (
        '<a class="button" href="/tasks/board">Später</a>'
        in world.client.get(f"{BASE}/target").text
    )


def test_a_foreign_target_is_not_followed(world: World) -> None:
    world.user("anna")
    world.sign_in("anna")
    for bad in ("https://example.org/", "//example.org", "/firewall/", f"{BASE}/design"):
        page = world.client.get(f"{BASE}/design", params={"next": bad}).text
        assert '<a class="button" href="/">Später</a>' in page, bad


# --- Speichern: dieselben Wege wie im Konto -----------------------------------------------------


def test_design_is_saved_like_in_the_account(world: World) -> None:
    world.user("liest", ROLE_VIEWER)
    world.sign_in("liest")
    world.client.get(f"{BASE}/welcome")
    # Auch „Nur-Lesen“ richtet sein Konto ein.
    answer = world.post("design", theme="dark", background="none")
    assert (answer.status_code, answer.headers["location"]) == (303, "/?msg=theme_saved")
    page = world.client.get("/?msg=theme_saved").text
    assert '<html lang="de" data-theme="dark">' in page
    assert "Die Darstellung ist gespeichert." in page
    # Eine Wahl außerhalb der Liste ändert nichts.
    assert world.post("design", theme="pink").status_code == 400
    assert world.post("design", theme="grey", background="fremd").status_code == 400
    assert 'data-theme="dark"' in world.client.get("/").text
    # Ohne Token der Sitzung geht nichts.
    assert world.post("design", theme="grey", csrf_token="falsch").status_code == 403


def test_target_is_created_as_enabled_default_and_recorded(world: World) -> None:
    anna = world.user("anna", apps=("tasks",))
    world.sign_in("anna")
    page = world.client.get(f"{BASE}/target").text
    assert "<h1>Benachrichtigungen zu deinen Aufgaben</h1>" in page
    assert 'name="address"' in page
    assert 'name="enabled" value="1" checked' in page

    bad = world.post("target", name="Mein Postfach", kind="email", address="keine", enabled="1")
    assert bad.status_code == 400
    assert "<title>Fehler: Einrichtung: Benachrichtigungen" in bad.text
    assert 'aria-invalid="true" aria-describedby="field-address-error"' in bad.text
    assert '<a href="#field-address">' in bad.text
    assert 'value="Mein Postfach"' in bad.text
    assert world.receivers(anna) == []

    answer = world.post("target", **TARGET_FORM, enabled="1")
    assert answer.headers["location"] == "/?msg=notif_receiver_added"
    assert world.receivers(anna) == [("Mein Postfach", 1, 1)]
    assert ("anna", "Benachrichtigung: Ziel anlegen", "Mein Postfach") in world.audit()
    # Die Sperre der Anwendung Aufgaben ist damit weg.
    assert 'id="ziel-fehlt"' not in world.client.get("/tasks/").text
    # Zurück auf dem Schritt steht das Ziel statt des Formulars.
    page = world.client.get(f"{BASE}/target").text
    assert "Dein Standardziel ist eingerichtet: <strong>Mein Postfach</strong>" in page
    assert 'name="address"' not in page


def test_a_new_target_becomes_default_when_the_old_one_is_off(world: World) -> None:
    anna = world.user("anna", apps=("tasks",))
    world.sign_in("anna")
    token = world.token()
    world.client.post(
        "/account/notifications/receivers/new",
        data={"csrf_token": token, "name": "Alt", "kind": "email", "address": "alt@firma.example"},
    )
    assert world.receivers(anna) == [("Alt", 0, 1)]
    world.client.get(f"{BASE}/target")
    world.post("target", **TARGET_FORM, enabled="1")
    assert sorted(world.receivers(anna)) == [("Alt", 0, 0), ("Mein Postfach", 1, 1)]
    assert ("anna", "Benachrichtigung: Standardziel wählen", "Mein Postfach") in world.audit()


def test_token_is_stored_only_after_a_successful_check(world: World) -> None:
    anna = world.user("anna", apps=("tickets",))
    world.sign_in("anna")
    page = world.client.get(f"{BASE}/token").text
    assert "<h1>Eigenes Zugriffstoken für Azure DevOps</h1>" in page
    assert '<input type="password" id="field-pat" name="pat" autocomplete="off"' in page
    assert 'aria-describedby="field-pat-hint"' in page

    world.azure.reject = True
    bad = world.post("token", pat=OWN_PAT, expires_on="31.12.2099")
    assert bad.status_code == 400
    assert "<title>Fehler: Einrichtung: Azure DevOps" in bad.text
    assert "hat das Token nicht angenommen" in bad.text
    assert 'aria-invalid="true" aria-describedby="field-pat-hint field-pat-error"' in bad.text
    assert 'value="31.12.2099"' in bad.text
    # Weder das Token noch der Text von Azure DevOps stehen in der Seite oder im Protokoll.
    assert OWN_PAT not in bad.text
    assert "geheim-im-text" not in bad.text
    assert not world.has_pat(anna)
    assert not any("geheim" in str(row) or OWN_PAT in str(row) for row in world.audit())

    assert world.post("token", pat="nicht gültig!").status_code == 400
    day = world.post("token", pat=OWN_PAT, expires_on="01.01.2020")
    assert day.status_code == 400
    assert 'aria-describedby="field-expires_on-error"' in day.text
    assert not world.has_pat(anna)

    world.azure.reject = False
    answer = world.post("token", pat=OWN_PAT, expires_on="31.12.2099")
    assert answer.headers["location"] == "/?msg=devops_saved"
    assert world.has_pat(anna)
    assert ("anna", "Azure-DevOps-Token hinterlegen", "anna") in world.audit()
    page = world.client.get(f"{BASE}/token").text
    assert "Dein Zugriffstoken ist hinterlegt seit" in page
    assert "gültig bis 31.12.2099" in page
    assert 'name="pat"' not in page


def test_dialog_and_account_share_the_throttle(world: World) -> None:
    anna = world.user("anna", apps=("tickets",))
    world.sign_in("anna")
    world.client.get(f"{BASE}/token")
    world.azure.reject = True
    for _ in range(3):
        assert world.post("token", pat=OWN_PAT).status_code == 400
    token = world.token()
    for _ in range(2):
        answer = world.client.post(
            "/account/devops", data={"csrf_token": token, "pat": OWN_PAT}, follow_redirects=False
        )
        assert "msg=devops_rejected" in answer.headers["location"]
    world.azure.reject = False
    late = world.post("token", pat=OWN_PAT)
    assert late.status_code == 429
    assert "höchstens fünf Zugriffstoken in 15 Minuten" in late.text
    assert not world.has_pat(anna)


def test_a_step_outside_the_run_stores_nothing(world: World) -> None:
    anna = world.user("anna")
    world.sign_in("anna")  # Lauf: Begrüßung und Design
    assert world.post("target", **TARGET_FORM, enabled="1").status_code == 404
    assert world.post("token", pat=OWN_PAT).status_code == 404
    assert world.receivers(anna) == []
    assert not world.has_pat(anna)
    # Ohne Anmeldung führt jede Adresse zur Anmeldeseite.
    world.client.cookies.clear()
    for method, path in (("GET", BASE), ("GET", f"{BASE}/design"), ("POST", f"{BASE}/design")):
        answer = world.client.request(method, path, follow_redirects=False)
        assert answer.headers["location"].startswith("/login"), path


# --- Passwortänderung, Neustart, Löschen --------------------------------------------------------


def test_a_required_password_change_comes_first(world: World) -> None:
    world.user("neu", must_change_password=True)
    assert world.sign_in("neu") == "/account?msg=password_change_required"
    # Bis dahin sind auch die Seiten des Dialogs gesperrt.
    answer = world.client.get(f"{BASE}/welcome", follow_redirects=False)
    assert answer.headers["location"] == "/account?msg=password_change_required"
    assert "Einrichtung erneut starten" not in world.client.get("/account").text
    changed = world.client.post(
        "/account/password",
        data={
            "csrf_token": world.token(),
            "current": OTHER,
            "new": "Noch-ein-anderes-Passwort-2027!",
            "repeat": "Noch-ein-anderes-Passwort-2027!",
        },
        follow_redirects=False,
    )
    assert changed.headers["location"] == f"{BASE}/welcome?msg=password_changed"
    page = world.client.get(changed.headers["location"]).text
    assert "Das Passwort wurde geändert." in page
    assert "<h1>Willkommen, neu</h1>" in page


def test_a_voluntary_password_change_stays_in_the_account(world: World) -> None:
    world.user("anna")
    world.sign_in("anna")
    changed = world.client.post(
        "/account/password",
        data={
            "csrf_token": world.token(),
            "current": OTHER,
            "new": "Noch-ein-anderes-Passwort-2027!",
            "repeat": "Noch-ein-anderes-Passwort-2027!",
        },
        follow_redirects=False,
    )
    assert changed.headers["location"] == "/account?msg=password_changed"


def test_the_account_restarts_the_dialog_with_every_step_that_applies(world: World) -> None:
    anna = world.user("anna", apps=("tasks", "tickets"))
    world.sign_in("anna")
    for step in STEPS:
        world.client.get(f"{BASE}/{step}")
    world.post("target", **TARGET_FORM, enabled="1")
    assert world.sign_in("anna") == "/"

    page = world.client.get("/account").text
    assert '<form method="post" action="/account/setup/restart"' in page
    assert ">Einrichtung erneut starten</button>" in page
    refused = world.client.post(f"{BASE}/restart", data={"csrf_token": "falsch"})
    assert refused.status_code == 403
    answer = world.post("restart")
    assert (answer.status_code, answer.headers["location"]) == (303, f"{BASE}/welcome")
    assert world.steps.shown(anna) == set()
    # Alle vier, auch das Ziel, das es schon gibt.
    page = world.client.get(f"{BASE}/target").text
    assert step_names(page) == ["Willkommen", "Design", "Benachrichtigungen", "Azure DevOps"]
    assert "Dein Standardziel ist eingerichtet" in page
    assert f'<a class="button primary" href="{BASE}/token">Weiter</a>' in page


def test_deleting_a_user_removes_the_entries(world: World) -> None:
    anna = world.user("anna")
    world.sign_in("anna")
    world.client.get(f"{BASE}/welcome")
    world.users.delete_user("anna")
    with Database(world.settings.database_path).connect() as conn:
        rows = conn.execute("SELECT * FROM user_setup_steps WHERE user_id = ?", (anna,)).fetchall()
    assert rows == []


def test_two_runs_do_not_mix(world: World) -> None:
    anna = world.user("anna")
    assert world.steps.run(anna) == ()
    assert world.steps.offer(anna, (DESIGN, WELCOME)) == (WELCOME, DESIGN)
    assert world.steps.offer(anna, ()) == ()
    world.steps.mark_shown(anna, WELCOME)
    assert world.steps.offer(anna, (TOKEN, TARGET)) == (TARGET, TOKEN)
    assert world.steps.run(anna) == (TARGET, TOKEN)
    assert world.steps.shown(anna) == {WELCOME}
    # Ein erneut angebotener Schritt gilt wieder als nicht gezeigt.
    assert world.steps.offer(anna, (WELCOME,)) == (WELCOME,)
    assert world.steps.shown(anna) == set()


# --- Migration ----------------------------------------------------------------------------------


def test_migration_130_spares_existing_users_welcome_and_design(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:129]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 129")
        for name in ("anna", "ben"):
            conn.execute(
                "INSERT INTO users (username, password_hash, role, created_at)"
                " VALUES (?, 'x', 'user', ?)",
                (name, stamp),
            )
        conn.execute("INSERT INTO user_app_roles (user_id, app, role) VALUES (1, 'tasks', 'user')")
        conn.execute("UPDATE users SET theme = 'dark' WHERE id = 1")

    database = Database(path)
    database.migrate()

    assert database.schema_version() == latest_schema_version() == len(_MIGRATIONS) >= 130
    steps = SetupSteps(database)
    assert steps.shown(1) == steps.shown(2) == {WELCOME, DESIGN}
    assert steps.run(1) == (WELCOME, DESIGN)
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("SELECT username, theme FROM users ORDER BY id").fetchall() == [
            ("anna", "dark"),
            ("ben", ""),
        ]
        assert conn.execute("SELECT COUNT(*) FROM user_app_roles").fetchone()[0] == 1
        rows = conn.execute("SELECT run, offered_at = shown_at FROM user_setup_steps").fetchall()
        assert rows == [(0, 1)] * 4
        # Ein zweiter Lauf (Tests älterer Migrationen spielen sie erneut ab) ändert nichts,
        # auch nicht an einem Schritt, der inzwischen neu angeboten wurde.
        steps.offer(1, (WELCOME, TARGET))
        for statement in _split_statements(_MIGRATIONS[129]):
            conn.execute(statement)
    assert steps.shown(1) == {DESIGN}
    assert steps.run(1) == (WELCOME, TARGET)
    assert steps.shown(2) == {WELCOME, DESIGN}


def test_existing_users_see_only_what_is_missing(tmp_path: Path) -> None:
    for world in make_world(tmp_path):
        anna = world.user("anna", apps=("tasks",))
        ben = world.user("ben")
        with Database(world.settings.database_path).transaction() as conn:
            # Wie nach dem Update: Begrüßung und Design gelten als gezeigt (Migration 130).
            for statement in _split_statements(_MIGRATIONS[129]):
                conn.execute(statement)
        assert world.steps.shown(anna) == world.steps.shown(ben) == {WELCOME, DESIGN}
        assert world.sign_in("ben") == "/"
        assert world.sign_in("anna") == f"{BASE}/target"
        page = world.client.get(f"{BASE}/target").text
        assert '<p class="setup-count">Schritt 1 von 1</p>' in page
        assert world.sign_in("anna") == "/"

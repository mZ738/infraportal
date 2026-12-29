"""Hinweis ohne Abonnement, kurze Auswahl und der Reiter „Was bekomme ich?“."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.licenses.models import LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.receivers import KIND_EMAIL, ReceiverInput
from infraportal.notifications.areas import AREAS
from infraportal.notifications.quickchoice import TOPICS
from infraportal.notifications.store import (
    MODE_WEEKLY,
    SubscriptionInput,
    SubscriptionStore,
    UserReceiverStore,
)
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox
from infraportal.systems.owners import OwnerStore
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.teamrestrictions import TeamRestrictions

from ..conftest import base_env, csrf_from, login, make_client

PASSWORD = "Anderes-Passwort-123!"
HOME = "/account/notifications"
ALL_APPS = [
    "licenses",
    "certmanager",
    "automic",
    "systems",
    "vulnerabilities",
    "firewall",
    "tasks",
    "docs",
    "git",
    "reports",
]


class Portal:
    def __init__(self, client: TestClient, tmp_path: Path) -> None:
        self.client = client
        self.database = Database(tmp_path / "portal.sqlite3")
        box = SecretBox(tmp_path / "portal.key")
        self.receivers = UserReceiverStore(self.database, lambda: box)
        self.subscriptions = SubscriptionStore(self.database)
        self.users = Repository(self.database)

    def user(
        self,
        name: str,
        apps: tuple[str, ...] | list[str] = ("licenses",),
        *,
        teams: tuple[str, ...] = (),
        restricted: bool = False,
        role: str = ROLE_USER,
        target: bool = True,
    ) -> int:
        self.users.create_user(name, PASSWORD, role, apps=list(apps))
        with self.database.transaction() as conn:
            row = conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
            for team in teams:
                conn.execute("INSERT INTO user_teams (user_id, team) VALUES (?, ?)", (row[0], team))
        if restricted:
            TeamRestrictions(self.database).save(dict.fromkeys(teams, True))
        if target:
            self.target(row[0])
        return int(row[0])

    def target(self, user_id: int, name: str = "Postfach", *, enabled: bool = True) -> int:
        data = ReceiverInput(name, KIND_EMAIL, address="p@example.test", enabled=enabled)
        return self.receivers.add_for(user_id, data)

    def server(self, name: str) -> int:
        report = parse_report(
            {"name": name, "fqdn": name, "os": {"family": "windows", "name": "T"}, "software": []}
        )
        return SystemRepository(self.database).store_report(report).system_id

    def subscribe(self, user_id: int, area: str, **values: object) -> int:
        [receiver, *_] = self.receivers.for_user(user_id)
        return self.subscriptions.add(
            SubscriptionInput(area, **values),  # type: ignore[arg-type]
            created_by="admin",
            user_id=user_id,
            user_receiver_id=receiver.id,
        )

    def sign_in(self, name: str) -> str:
        assert login(self.client, name, PASSWORD).status_code == 303
        return csrf_from(self.client.get("/account").text)

    def post(self, path: str, token: str, **fields: str) -> str:
        answer = self.client.post(
            path, data={"csrf_token": token, **fields}, follow_redirects=False
        )
        assert answer.status_code == 303, answer.text
        return answer.headers["location"]

    def actions(self) -> list[tuple[str, str]]:
        with self.database.connect() as conn:
            rows = conn.execute("SELECT action, target FROM audit_log ORDER BY id").fetchall()
        return [
            (row["action"], row["target"])
            for row in rows
            if row["action"].startswith("Benachrichtigung")
        ]


def _portal(tmp_path: Path, *, monitoring: bool = True):
    env = base_env(tmp_path)
    if monitoring:
        env |= {
            "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
            "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
            "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
            "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
        }
    return make_client(load_settings(env))


@pytest.fixture
def portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("infraportal.monitoring.service.MonitoringService.sync", lambda self: None)
    with _portal(tmp_path) as client:
        yield Portal(client, tmp_path)


def hint_text(html: str) -> str:
    """Der Satz des Hinweises; leer, wenn die Seite keinen hat."""
    found = re.search(r'<section class="abo-hint".*?<p>(.*?) <a ', html, re.S)
    return found[1] if found else ""


def row(html: str, app: str) -> str:
    """Zeile der Übersicht, Leerraum zusammengefasst."""
    found = re.search(rf'<tr id="app-{app}">.*?</tr>', html, re.S)
    assert found, f"keine Zeile {app}"
    return " ".join(found[0].split())


# --- Hinweis ---------------------------------------------------------------------------------


def test_every_app_with_areas_has_a_topic() -> None:
    assert set(TOPICS) == {area.app for area in AREAS.values()}


def test_hint_stands_on_the_start_page_until_subscribed(portal: Portal) -> None:
    anna = portal.user("anna", ("licenses", "firewall"))
    portal.sign_in("anna")
    page = portal.client.get("/licenses/").text
    assert hint_text(page) == "Du bekommst zu Lizenzen und Zugängen keine Benachrichtigungen."
    # Nur auf der Startseite und nur, wo es etwas zu abonnieren gibt.
    assert hint_text(portal.client.get("/licenses/licenses/new").text) == ""
    assert hint_text(portal.client.get("/firewall/").text) == ""
    # Ein Abonnement eines einzelnen Eintrags (die Glocke) reicht.
    number = LicenseRepository(portal.database).save_license(LicenseInput(product="Editor"))
    portal.subscribe(anna, "lizenzen", objects=(("lizenz", str(number)),))
    assert hint_text(portal.client.get("/licenses/").text) == ""


def test_hint_needs_monitoring(tmp_path: Path) -> None:
    with _portal(tmp_path, monitoring=False) as client:
        portal = Portal(client, tmp_path)
        portal.user("anna", ("licenses", "vulnerabilities"))
        portal.sign_in("anna")
        assert hint_text(client.get("/licenses/").text) == ""
        # Neue kritische Funde verschickt das Portal selbst.
        page = client.get("/vulnerabilities/").text
        assert hint_text(page) == "Du bekommst zu Schwachstellen keine Benachrichtigungen."


def test_hint_disappears_per_person_and_app_and_comes_back(portal: Portal) -> None:
    portal.user("anna", ("licenses", "certmanager"))
    portal.user("bert")
    token = portal.sign_in("anna")
    where = portal.post(f"{HOME}/hint", token, app="licenses", back="/licenses/")
    assert where == "/licenses/"
    assert hint_text(portal.client.get("/licenses/").text) == ""
    assert hint_text(portal.client.get("/certmanager/").text)
    line = row(portal.client.get(HOME).text, "licenses")
    assert "Der Hinweis in der Anwendung ist ausgeblendet." in line
    where = portal.post(f"{HOME}/hint", token, app="licenses", show="1")
    assert where == f"{HOME}?msg=notif_hint_shown#app-licenses"
    assert hint_text(portal.client.get("/licenses/").text)
    assert "ausgeblendet" not in row(portal.client.get(HOME).text, "licenses")
    assert portal.actions() == [
        ("Benachrichtigung: Hinweis ausblenden", "Lizenzen und Zugänge"),
        ("Benachrichtigung: Hinweis wieder zeigen", "Lizenzen und Zugänge"),
    ]
    portal.post(f"{HOME}/hint", token, app="licenses", back="/licenses/")
    portal.client.cookies.clear()
    portal.sign_in("bert")
    assert hint_text(portal.client.get("/licenses/").text)


def test_hint_names_alarms_of_own_servers(portal: Portal) -> None:
    anna = portal.user("anna", ("systems",))
    server = portal.server("web01.example.test")
    OwnerStore(portal.database).save(server, owner_id=anna, deputy_id=None, note="", by="admin")
    token = portal.sign_in("anna")
    assert hint_text(portal.client.get("/systems/").text) == (
        "Du bekommst zu Servern nur Alarme des Servers, für den du verantwortlich bist,"
        " sonst keine Benachrichtigungen."
    )
    portal.post(f"{HOME}/servers", token, level="critical")
    assert " nur kritische Alarme des Servers" in hint_text(portal.client.get("/systems/").text)
    portal.post(f"{HOME}/servers", token, level="off")
    text = "Du bekommst zu Servern keine Benachrichtigungen."
    assert hint_text(portal.client.get("/systems/").text) == text
    assert "Alarme eigener Server: ausgeschaltet" in row(portal.client.get(HOME).text, "systems")


def test_hint_explains_a_subscription_without_effect(portal: Portal) -> None:
    anna = portal.user("anna")
    number = portal.subscribe(anna, "lizenzen")
    portal.subscriptions.set_enabled(number, False)
    portal.sign_in("anna")
    page = portal.client.get("/licenses/").text
    assert hint_text(page).endswith("Das Abonnement ist ausgeschaltet.")
    assert f'href="{HOME}#abonnements">Abonnement ansehen</a>' in page
    assert f'action="{HOME}/quick"' not in page


def test_readers_get_the_hint_and_the_form(portal: Portal) -> None:
    portal.user("leser", role=ROLE_VIEWER)
    token = portal.sign_in("leser")
    page = portal.client.get("/licenses/").text
    assert f'action="{HOME}/quick" class="stack quick-subscribe keep-writable"' in page
    where = portal.post(
        f"{HOME}/quick", token, app="licenses", back="/licenses/", area_lizenzen="1"
    )
    assert where == "/licenses/?abo=ok"


# --- Kurze Auswahl ---------------------------------------------------------------------------


def test_quick_choice_subscribes_each_own_team(portal: Portal) -> None:
    anna = portal.user("anna", teams=("Basis", "Netz"))
    token = portal.sign_in("anna")
    page = portal.client.get("/licenses/").text
    assert 'name="scope" value="team" checked> Eigene Sachgebiete (Basis, Netz)' in page
    fields = {"app": "licenses", "back": "/licenses/", "area_lizenzen": "1", "scope": "team"}
    fields |= {"mode": "sofort", "min_severity": "warning"}
    where = portal.post(f"{HOME}/quick", token, **fields)
    assert where == "/licenses/?abo=ok"
    page = portal.client.get(where).text
    assert "Abonniert: Nachrichten zu Lizenzen und Zugängen gehen an „Postfach“." in page
    assert hint_text(page) == ""
    # Zweimal abgeschickt (Zurück im Browser) legt nichts doppelt an.
    portal.post(f"{HOME}/quick", token, **fields)
    items = portal.subscriptions.for_user(anna)
    assert sorted((s.area, s.team, s.mode, s.min_severity) for s in items) == [
        ("lizenzen", "Basis", "sofort", "warning"),
        ("lizenzen", "Netz", "sofort", "warning"),
    ]
    assert [action for action, _ in portal.actions()] == ["Benachrichtigung: abonnieren"] * 2


def test_quick_choice_all_weekly_critical_for_one_of_two_areas(portal: Portal) -> None:
    anna = portal.user("anna", ("systems",), teams=("Basis",))
    token = portal.sign_in("anna")
    page = portal.client.get("/systems/").text
    assert 'name="area_server" value="1" checked>' in page
    assert 'name="area_sicherheit" value="1" checked>' in page
    fields = {"app": "systems", "scope": "all", "mode": MODE_WEEKLY, "min_severity": "critical"}
    where = portal.post(f"{HOME}/quick", token, **fields)
    assert where == f"{HOME}?msg=notif_quick_area#app-systems"
    where = portal.post(f"{HOME}/quick", token, back="/systems/", **fields)
    assert where == "/systems/?abo=bereich"
    assert "Bitte mindestens einen Bereich ankreuzen." in portal.client.get(where).text
    assert portal.subscriptions.for_user(anna) == []
    portal.post(f"{HOME}/quick", token, area_server="1", **fields)
    [item] = portal.subscriptions.for_user(anna)
    assert (item.area, item.team, item.mode, item.min_severity) == (
        "server",
        "",
        MODE_WEEKLY,
        "critical",
    )
    # Der andere Bereich steht in der Übersicht weiter zur Wahl.
    line = row(portal.client.get(HOME).text, "systems")
    assert 'type="hidden" name="area_sicherheit"' in line
    assert "area_server" not in line


def test_restricted_people_only_get_their_teams(portal: Portal) -> None:
    anna = portal.user("anna", teams=("Basis",), restricted=True)
    token = portal.sign_in("anna")
    page = portal.client.get("/licenses/").text
    assert "Eigenes Sachgebiet (Basis)" in page
    assert 'name="scope"' not in page
    portal.post(f"{HOME}/quick", token, app="licenses", area_lizenzen="1", scope="all")
    [item] = portal.subscriptions.for_user(anna)
    # Ohne festes Team: Es folgt den Teams der Person.
    assert (item.team, item.owner_teams) == ("", ("Basis",))
    assert "nur eigene Sachgebiete (Basis)" in row(portal.client.get(HOME).text, "licenses")


def test_events_have_neither_mode_nor_severity(portal: Portal) -> None:
    anna = portal.user("anna", ("vulnerabilities",))
    token = portal.sign_in("anna")
    page = portal.client.get("/vulnerabilities/").text
    assert 'name="mode"' not in page
    assert 'name="min_severity"' not in page
    portal.post(f"{HOME}/quick", token, app="vulnerabilities", area_schwachstellen="1")
    [item] = portal.subscriptions.for_user(anna)
    assert (item.mode, item.min_severity) == ("sofort", "critical")


def test_without_a_target_the_way_leads_there_and_back(portal: Portal) -> None:
    portal.user("anna", target=False)
    token = portal.sign_in("anna")
    page = portal.client.get("/licenses/").text
    link = f"{HOME}?next=%2Flicenses%2F%3Fabo%3D1"
    assert f'href="{link}#ziel-neu">Ziel anlegen</a>' in page
    page = portal.client.get(link).text
    assert '<input type="hidden" name="next" value="/licenses/?abo=1">' in page
    fields = {"name": "Postfach", "kind": KIND_EMAIL, "enabled": "1", "next": "/licenses/?abo=1"}
    # Nach einem Fehler steht das Formular mit demselben Rückweg offen.
    bad = portal.client.post(f"{HOME}/receivers/new", data={"csrf_token": token, **fields})
    assert bad.status_code == 400
    assert '<input type="hidden" name="next" value="/licenses/?abo=1">' in bad.text
    assert 'href="#ziele" data-tab-selected>' in bad.text
    where = portal.post(f"{HOME}/receivers/new", token, address="p@example.test", **fields)
    assert where == "/licenses/?abo=1"
    assert '<details class="create-fold" id="abonnieren" open>' in portal.client.get(where).text


def test_the_way_back_stays_in_the_portal(portal: Portal) -> None:
    portal.user("anna", target=False)
    token = portal.sign_in("anna")
    outside = "https://boese.example.test/"
    assert 'name="next"' not in portal.client.get(HOME, params={"next": outside}).text
    fields = {"name": "P", "kind": KIND_EMAIL, "address": "p@example.test", "enabled": "1"}
    where = portal.post(f"{HOME}/receivers/new", token, next=outside, **fields)
    assert where == f"{HOME}?msg=notif_receiver_added#ziele"
    where = portal.post(
        f"{HOME}/quick", token, app="licenses", area_lizenzen="1", back="//boese.example.test/"
    )
    assert where == f"{HOME}?msg=notif_sub_added#app-licenses"


def test_quick_choice_checks_target_rights_and_token(portal: Portal) -> None:
    anna = portal.user("anna", target=False)
    token = portal.sign_in("anna")
    fields = {"app": "licenses", "area_lizenzen": "1"}
    where = portal.post(f"{HOME}/quick", token, **fields)
    assert where == f"{HOME}?msg=notif_need_receiver#ziel-neu"
    portal.target(anna, enabled=False)
    page = portal.client.get("/licenses/").text
    assert hint_text(page).endswith("Dein Ziel ist ausgeschaltet.")
    assert portal.post(f"{HOME}/quick", token, **fields).endswith("need_receiver#ziele")
    portal.target(anna, "Zweites")
    for path, data, status in (
        ("quick", {**fields, "csrf_token": ""}, 403),
        ("hint", {"app": "licenses", "csrf_token": ""}, 403),
        ("quick", {"app": "certmanager", "area_zertifikate": "1", "csrf_token": token}, 404),
        ("hint", {"app": "certmanager", "csrf_token": token}, 404),
        ("hint", {"app": "firewall", "csrf_token": token}, 404),
    ):
        assert portal.client.post(f"{HOME}/{path}", data=data).status_code == status, data
    assert (
        portal.client.post(
            f"{HOME}/quick", data={**fields, "csrf_token": token, "mode": "nie"}
        ).status_code
        == 400
    )
    assert portal.subscriptions.for_user(anna) == []


# --- Übersicht -------------------------------------------------------------------------------


def test_overview_lists_every_app_the_person_may_open(portal: Portal) -> None:
    portal.user("anna", ALL_APPS)
    portal.sign_in("anna")
    page = portal.client.get(HOME).text
    assert 'id="tab-uebersicht" href="#uebersicht" data-tab-selected>Was bekomme ich?</a>' in page
    shown = re.findall(r'<tr id="app-([a-z]+)">', page)
    assert sorted(shown) == sorted(ALL_APPS)
    assert "verschickt keine Benachrichtigungen" in row(page, "firewall")
    assert shown[-1] == "firewall"
    tasks = row(page, "tasks")
    assert "<strong>Tagesübersicht der eigenen Aufgaben</strong>" in tasks
    assert "Wohin: „Postfach“ (E-Mail)" in tasks
    assert "keines beobachtet" in row(page, "docs")
    assert "kein Repository beobachtet" in row(page, "git")
    assert "Berichte: keiner abonniert" in row(page, "reports")
    assert "Lizenzen und Zugänge: nicht abonniert" in row(page, "licenses")


def test_overview_names_reason_target_and_rhythm(portal: Portal) -> None:
    anna = portal.user("anna", ("systems", "certmanager", "tasks"))
    server = portal.server("web01.example.test")
    OwnerStore(portal.database).save(server, owner_id=None, deputy_id=anna, note="", by="admin")
    portal.subscribe(anna, "server", team="Basis")
    portal.subscribe(anna, "zertifikate", mode=MODE_WEEKLY, min_severity="critical")
    token = portal.sign_in("anna")
    page = portal.client.get(HOME).text
    line = row(page, "systems")
    assert "<strong>Alarme eines eigenen Servers</strong>" in line
    assert "Warum: verantwortlich für den Server" in line
    assert "<strong>Server, Warnung und kritisch, nur Sachgebiet Basis</strong>" in line
    assert "Warum: Abonnement" in line
    line = row(page, "certmanager")
    assert "<strong>Alarme zu Zertifikaten auf einem eigenen Server</strong>" in line
    assert "Wie oft: wöchentlich gesammelt (" in line
    assert "kommt er je Ziel nur einmal" in page
    portal.post(f"{HOME}/tasks", token, daily="1")
    assert "in einer Aufgabe: ausgeschaltet" in row(portal.client.get(HOME).text, "tasks")


def test_overview_names_a_missing_or_disabled_default_target(portal: Portal) -> None:
    anna = portal.user("anna", ("tasks", "licenses"), target=False)
    portal.sign_in("anna")
    page = portal.client.get(HOME).text
    assert "Es gibt noch kein Ziel. Bis eines angelegt ist, kommt nichts an.</strong>" in page
    line = row(page, "tasks")
    assert '<span class="muted">nichts</span>' in line
    assert "Tagesübersicht der eigenen Aufgaben: kein eingeschaltetes Standardziel" in line
    portal.target(anna, enabled=False)
    portal.subscribe(anna, "lizenzen")
    page = portal.client.get(HOME).text
    assert "Das Standardziel „Postfach“ ist ausgeschaltet." in page
    assert "Das Ziel „Postfach“ ist ausgeschaltet." in row(page, "licenses")


def test_admins_see_and_use_the_overview_of_a_person(portal: Portal) -> None:
    anna = portal.user("anna")
    assert login(portal.client).status_code == 303
    token = csrf_from(portal.client.get("/account").text)
    base = f"/admin/notifications/users/{anna}"
    page = portal.client.get(base).text
    assert "Lizenzen und Zugänge: nicht abonniert" in row(page, "licenses")
    assert f'action="{base}/quick"' in page
    where = portal.post(f"{base}/quick", token, app="licenses", area_lizenzen="1")
    assert where == f"{base}?msg=notif_sub_added#app-licenses"
    [item] = portal.subscriptions.for_user(anna)
    assert (item.area, item.user_id) == ("lizenzen", anna)
    assert portal.actions()[-1][1].endswith("(für anna)")

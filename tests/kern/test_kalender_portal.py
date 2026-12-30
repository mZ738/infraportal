"""Kalender des Portals (/calendar): ein Monatsraster für Zertifikate, Lizenzen und Zugänge,
Wartung und Aufgaben, mit Filtern in der Adresse und einem Abo (ICS) für alle Quellen."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.calendarfeed import FEED_ALL, FEED_CERTIFICATES, CalendarFeeds
from infraportal.certificates.calendar import add_months, month_key
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertRepo
from infraportal.config import Settings, load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.licenses.models import CredentialInput, LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.alertmanager import Silence
from infraportal.monitoring.availability import AvailabilityRepository
from infraportal.monitoring.maintenance_scope import SCOPE_ALL, SCOPE_TEAM, Scope
from infraportal.monitoring.plans import PlanInput, PlanRepository
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository
from infraportal.web.calendar_all import MAX_PER_DAY, hidden_keys, month_grid
from infraportal.web.calendar_sources import SOURCES, Entry

from ..certificates.conftest import make_bundle
from ..conftest import (
    TEST_PASSWORD,
    base_env,
    csrf_from,
    login,
    make_client,
    only_apps,
    undo_ticket_reference,
)

OTHER = "Anderes-Passwort-123!"
BASE = "https://portal.example.test"
STAMP = "2026-12-01T00:00:00Z"
DASH = "\N{EN DASH}"
"""Zwischen Beginn und Ende einer Wartung; die Tests vergleichen mit einem Bindestrich."""


@dataclass(frozen=True)
class World:
    settings: Settings
    database: Database
    month: date
    """Erster Tag des Monats nach dem laufenden: liegt im Zeitraum des Abos."""

    def day(self, number: int) -> date:
        return self.month.replace(day=number)

    @property
    def page(self) -> str:
        return f"/calendar?monat={month_key(self.month)}"


def _system(database: Database, name: str, team: str) -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    system_id = SystemRepository(database).store_report(report).system_id
    with database.transaction() as conn:
        changed = conn.execute(
            "UPDATE servers SET team = ? WHERE system_id = ?", (team, system_id)
        ).rowcount
        if not changed:
            conn.execute(
                "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (system_id, name, team, STAMP, STAMP),
            )
    return system_id


def _certificate(database: Database, name: str, day: date, team: str, serial: int) -> None:
    creator = Repository(database).active_user(1)
    assert creator is not None
    not_after = datetime.combine(day, time(12, 0), UTC)
    parsed = parse_certificate_file(make_bundle(name, not_after=not_after, serial=serial).leaf_pem)
    CertRepo(database).add_certificate(
        parsed.certificate,
        metadata=CertificateMetadata(team=team),
        source_filename=f"{name}.pem",
        created_by=creator,
    )


def _plan(day: date, **changes: object) -> PlanInput:
    values: dict = {
        "rhythm": "daily",
        "start_time": time(22, 0),
        "minutes": 120,
        "valid_from": day,
        "valid_until": day,
        "comment": "Updates",
    }
    values.update(changes)
    return PlanInput(**values)


@pytest.fixture
def world(tmp_path: Path) -> World:
    """Je Quelle ein Eintrag im Sachgebiet Betrieb und einer im Sachgebiet Netz, dazu eine
    Wartung für alle Server. admin sieht alles; leser ist auf Betrieb eingeschränkt; tina
    darf nur die Aufgaben öffnen; ohne hat keine der vier Anwendungen."""
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    users.create_user("admin", TEST_PASSWORD)
    users.create_user("leser", OTHER, ROLE_VIEWER)
    users.set_teams("leser", ("Betrieb",), restricted=True)
    users.create_user("tina", OTHER, ROLE_USER, apps=["tasks"])
    users.create_user("ohne", OTHER, ROLE_USER, apps=["firewall"])
    today = datetime.now(settings.display_timezone).date()
    found = World(settings, database, add_months(today.replace(day=1), 1))
    day = found.day

    _certificate(database, "betrieb.firma.example", day(10), "Betrieb", 0x51)
    _certificate(database, "netz.firma.example", day(11), "Netz", 0x52)

    licenses = LicenseRepository(database)
    licenses.save_license(
        LicenseInput(product="Datenbank", vendor="Hersteller A", ends_on=day(10), team="Betrieb")
    )
    licenses.save_license(LicenseInput(product="Ohne Ende", team="Betrieb"))
    licenses.save_credential(CredentialInput(name="svc-backup", expires_on=day(12), team="Netz"))

    app_server = _system(database, "srv-app-01", "Betrieb")
    net_server = _system(database, "srv-net-01", "Netz")
    plans = PlanRepository(database)
    plans.add(app_server, _plan(day(3), valid_until=day(4)), created_by="admin")
    plans.add(net_server, _plan(day(5), comment="Switch"), created_by="admin")
    plans.add(Scope(SCOPE_ALL), _plan(day(20), comment="Patchtag"), created_by="admin")
    plans.add(Scope(SCOPE_TEAM, team="Netz"), _plan(day(21)), created_by="admin")
    zone = settings.display_timezone
    AvailabilityRepository(database).mirror(
        [
            Silence(
                f"einmal-{name}",
                (("server", name, False),),
                datetime.combine(day(number), time(8, 0), zone),
                datetime.combine(day(number), time(10, 30), zone),
                "admin",
                "Umbau",
                "active",
            )
            for name, number in (("srv-app-01", 14), ("srv-net-01", 15))
        ]
    )

    tasks = TaskRepository(database)
    now = datetime.now(UTC)
    tasks.create(
        TaskInput(title="Firewall prüfen", team="Betrieb", due_on=day(10)), actor="admin", now=now
    )
    tasks.create(
        TaskInput(title="Switch tauschen", team="Netz", due_on=day(18)), actor="admin", now=now
    )
    tasks.create(TaskInput(title="Ohne Termin", team="Betrieb"), actor="admin", now=now)
    return found


@pytest.fixture
def client(world: World):
    with make_client(world.settings) as test_client:
        yield test_client


def _as(client: TestClient, name: str) -> TestClient:
    password = TEST_PASSWORD if name == "admin" else OTHER
    assert login(client, name, password).status_code == 303
    return client


def _items(html: str) -> list[str]:
    """Einträge des Rasters als „Art: Text“."""
    found = re.findall(
        r'<a class="pcal-item tone-[a-z]+" href="[^"]+">.*?'
        r'<span class="pcal-text">(.*?)</span></a>',
        html,
        flags=re.DOTALL,
    )
    return [" ".join(re.sub(r"<[^>]+>", "", text).split()).replace(DASH, "-") for text in found]


# --- Raster und Adressen (ohne Datenbank) ---------------------------------------------------


def _entry(day: date, title: str) -> Entry:
    return Entry(SOURCES[3], day, "Aufgabe", title, "/tasks/1", f"aufgabe-{title}")


def test_grid_limits_a_day_and_keeps_neighbour_months_empty() -> None:
    month = date(2027, 4, 1)
    many = [_entry(date(2027, 4, 9), f"Aufgabe {n}") for n in range(MAX_PER_DAY + 3)]
    four = [_entry(date(2027, 4, 10), f"Vier {n}") for n in range(MAX_PER_DAY + 1)]
    weeks = month_grid([*many, *four, _entry(date(2027, 3, 31), "Vormonat")], month, month)
    days = {cell.day: cell for week in weeks for cell in week}
    assert all(len(week) == 7 for week in weeks)
    assert weeks[0][0].day.weekday() == 0
    assert len(days[date(2027, 4, 9)].shown) == MAX_PER_DAY
    assert len(days[date(2027, 4, 9)].more) == 3
    # Ein einzelner weiterer Eintrag steht da, statt hinter „+ 1 weitere“ zu verschwinden.
    assert len(days[date(2027, 4, 10)].shown) == MAX_PER_DAY + 1
    assert days[date(2027, 4, 10)].more == ()
    assert days[date(2027, 3, 31)].in_month is False
    assert days[date(2027, 3, 31)].entries == ()
    assert days[month].today


def test_hidden_sources_from_the_address() -> None:
    assert hidden_keys("wartung, AUFGABEN,unbekannt", SOURCES) == ("wartung", "aufgaben")
    assert hidden_keys("", SOURCES) == ()
    assert hidden_keys("wartung", SOURCES[:2]) == ()


# --- Seite ----------------------------------------------------------------------------------


def test_needs_a_session(client: TestClient) -> None:
    answer = client.get("/calendar?monat=2027-03", follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/login?next=%2Fcalendar%3Fmonat%3D2027-03"


def test_admin_sees_all_four_sources(client: TestClient, world: World) -> None:
    page = _as(client, "admin").get(world.page)
    assert page.status_code == 200
    assert _items(page.text) == [
        "Wartungsfenster: 22:00-00:00 srv-app-01",
        "Wartungsfenster: 22:00-00:00 srv-app-01",
        "Wartungsfenster: 22:00-00:00 srv-net-01",
        "Zertifikat: betrieb.firma.example",
        "Lizenz: Datenbank (Hersteller A)",
        "Aufgabe: Firewall prüfen",
        "Zertifikat: netz.firma.example",
        "Zugang: svc-backup",
        "Wartung: 08:00-10:30 srv-app-01",
        "Wartung: 08:00-10:30 srv-net-01",
        "Aufgabe: Switch tauschen",
        "Wartungsfenster: 22:00-00:00 Alle Server",
        "Wartungsfenster: 22:00-00:00 Sachgebiet Netz",
    ]
    assert "(13 Einträge)" in page.text
    # Klick führt zum Objekt; die Art steht als Text und Symbol da, nicht nur als Farbe.
    for target in (
        'class="pcal-item tone-certmanager" href="/certmanager/certificates/1"',
        'class="pcal-item tone-licenses" href="/licenses/licenses/1"',
        'class="pcal-item tone-licenses" href="/licenses/credentials/1"',
        'class="pcal-item tone-monitoring" href="/monitoring/silences?tab=wartungsfenster"',
        'class="pcal-item tone-monitoring" href="/monitoring/silences"',
        'class="pcal-item tone-tasks" href="/tasks/1"',
    ):
        assert target in page.text, target
    assert page.text.count('<svg class="app-icon"') > 13
    assert "<caption" in page.text
    assert 'aria-label="Monat wechseln"' in page.text
    assert f'href="/calendar?monat={month_key(add_months(world.month, 1))}" rel="next"' in page.text
    assert 'href="/calendar" rel="prev"' in page.text  # der laufende Monat ist die Vorgabe
    assert '<a class="button" href="/calendar">Heute</a>' in page.text
    # Die bestehenden Kalender bleiben erreichbar.
    assert client.get("/certmanager/kalender").status_code == 200
    assert client.get("/tasks/calendar").status_code == 200


def test_entry_in_the_bar_only_with_a_source(client: TestClient) -> None:
    home = _as(client, "admin").get("/").text
    assert '<a href="/calendar" class="portal-calendar" title="Kalender">' in home
    assert '<span class="visually-hidden">Kalender</span></a>' in home
    # Auch in der Leiste einer Anwendung, und auf der Seite selbst als aktuelle Seite markiert.
    assert 'class="portal-calendar"' in client.get("/tasks/").text
    assert 'class="portal-calendar" aria-current="page"' in client.get("/calendar").text
    client.cookies.clear()
    assert 'class="portal-calendar"' in _as(client, "tina").get("/").text
    client.cookies.clear()
    home = _as(client, "ohne").get("/").text
    assert "portal-calendar" not in home
    page = client.get("/calendar")
    assert page.status_code == 200
    assert "Keine Quelle freigeschaltet" in page.text
    assert "pcal-grid" not in page.text
    assert "kalender-abo" not in page.text


def test_source_only_with_access_to_its_application(client: TestClient, world: World) -> None:
    page = _as(client, "tina").get(world.page).text
    assert _items(page) == ["Aufgabe: Firewall prüfen", "Aufgabe: Switch tauschen"]
    assert page.count('class="button pcal-toggle tone-') == 1
    assert "Zertifikate" not in page.split('class="pcal-sources"')[1].split("</ul>")[0]
    # Eine Quelle, die es für sie nicht gibt, lässt sich auch nicht über die Adresse wählen.
    assert _items(client.get(world.page + "&aus=wartung").text) == _items(page)


def test_source_off_when_its_application_is_off(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), **only_apps("tasks", "firewall")}
    settings = load_settings(env)
    with make_client(settings) as client:
        page = _as(client, "admin").get("/calendar").text
    assert page.count('class="button pcal-toggle tone-') == 1
    assert "tone-tasks pcal-on" in page
    assert "tone-certmanager" not in page


def test_restricted_user_sees_own_teams_like_in_the_applications(
    client: TestClient, world: World
) -> None:
    page = _as(client, "leser").get(world.page).text
    assert _items(page) == [
        "Wartungsfenster: 22:00-00:00 srv-app-01",
        "Wartungsfenster: 22:00-00:00 srv-app-01",
        "Zertifikat: betrieb.firma.example",
        "Lizenz: Datenbank (Hersteller A)",
        "Aufgabe: Firewall prüfen",
        "Wartung: 08:00-10:30 srv-app-01",
        # Wartungsfenster für alle Server oder ein Sachgebiet sieht im Monitoring jeder.
        "Wartungsfenster: 22:00-00:00 Alle Server",
        "Wartungsfenster: 22:00-00:00 Sachgebiet Netz",
    ]
    for hidden in ("netz.firma.example", "svc-backup", "srv-net-01", "Switch tauschen"):
        assert hidden not in page, hidden
    # Zur Auswahl stehen die eigenen Sachgebiete; ein fremdes in der Adresse filtert nicht.
    assert '<option value="Betrieb">Betrieb</option>' in page
    assert '<option value="Netz"' not in page
    assert _items(client.get(world.page + "&team=Netz").text) == _items(page)


def test_filters_live_in_the_address(client: TestClient, world: World) -> None:
    _as(client, "admin")
    key = month_key(world.month)
    page = client.get(world.page + "&aus=wartung,aufgaben").text
    assert _items(page) == [
        "Zertifikat: betrieb.firma.example",
        "Lizenz: Datenbank (Hersteller A)",
        "Zertifikat: netz.firma.example",
        "Zugang: svc-backup",
    ]
    # Jeder Knopf schaltet seine Quelle um und behält den Rest der Adresse.
    assert f'tone-monitoring pcal-off" href="/calendar?monat={key}&amp;aus=aufgaben"' in page
    assert (
        f'tone-certmanager pcal-on" href="/calendar?monat={key}&amp;aus=zertifikate%2Cwartung'
        '%2Caufgaben"' in page
    )
    assert 'Wartung<span class="visually-hidden">: ausgeblendet, einblenden</span>' in page
    assert 'Zertifikate<span class="visually-hidden">: eingeblendet, ausblenden</span>' in page
    assert '<input type="hidden" name="aus" value="wartung,aufgaben">' in page
    assert f'<a href="/calendar?monat={key}">Alles anzeigen</a>' in page

    netz = client.get(world.page + "&team=netz").text
    assert _items(netz) == [
        "Wartungsfenster: 22:00-00:00 srv-net-01",
        "Zertifikat: netz.firma.example",
        "Zugang: svc-backup",
        "Wartung: 08:00-10:30 srv-net-01",
        "Aufgabe: Switch tauschen",
        "Wartungsfenster: 22:00-00:00 Alle Server",
        "Wartungsfenster: 22:00-00:00 Sachgebiet Netz",
    ]
    assert '<option value="Netz" selected>Netz</option>' in netz
    assert f'href="/calendar?monat={key}&amp;aus=wartung&amp;team=Netz"' in netz
    both = client.get(world.page + "&team=Netz&aus=wartung").text
    assert _items(both) == [
        "Zertifikat: netz.firma.example",
        "Zugang: svc-backup",
        "Aufgabe: Switch tauschen",
    ]


def test_many_entries_on_one_day_fold(client: TestClient, world: World) -> None:
    tasks = TaskRepository(world.database)
    for number in range(5):
        tasks.create(
            TaskInput(title=f"Sammeltag {number}", team="Betrieb", due_on=world.day(10)),
            actor="admin",
            now=datetime.now(UTC),
        )
    page = _as(client, "admin").get(world.page).text
    # Am 10. stehen Zertifikat, Lizenz und sechs Aufgaben: drei sichtbar, fünf klappen auf.
    assert '<summary>+ 5 weitere<span class="visually-hidden"> am 10. ' in page
    folded = page.split('<details class="pcal-more">')[1].split("</details>")[0]
    assert _items(folded) == [f"Aufgabe: Sammeltag {n}" for n in range(5)]
    assert page.count('<details class="pcal-more">') == 1


def test_empty_month(client: TestClient, world: World) -> None:
    page = _as(client, "admin").get("/calendar?monat=2031-02").text
    assert "Februar 2031" in page
    assert "(0 Einträge)" in page
    assert "In diesem Monat steht nichts an." in page
    assert _items(page) == []
    assert page.count("pcal-empty") >= 28
    # Unlesbare Angaben fallen auf den laufenden Monat zurück statt zu scheitern.
    assert client.get("/calendar?monat=Quatsch&aus=,,&team=%00").status_code == 200


def test_done_tasks_and_disabled_credentials_stay_out(client: TestClient, world: World) -> None:
    with world.database.transaction() as conn:
        conn.execute("UPDATE tasks SET status = 'erledigt', done_at = ? WHERE id = 1", (STAMP,))
        conn.execute("UPDATE credentials SET disabled = 1")
    items = _items(_as(client, "admin").get(world.page).text)
    assert "Aufgabe: Firewall prüfen" not in items
    assert "Zugang: svc-backup" not in items
    assert "Aufgabe: Switch tauschen" in items


def test_planned_silence_is_not_listed_twice(client: TestClient, world: World) -> None:
    """Die Stummschaltung eines Wartungsfensters steht gespiegelt in ``maintenance``; der
    Kalender zeigt den Termin einmal, auch wenn die Zuordnung schon aufgeräumt ist."""
    zone = world.settings.display_timezone
    start = datetime.combine(world.day(3), time(22, 0), zone)
    silences = [
        Silence(
            key,
            (("server", "srv-app-01", False),),
            start + timedelta(days=offset),
            start + timedelta(days=offset, hours=2),
            "admin",
            "Wartungsfenster: Updates",
            "active",
        )
        for key, offset in (("plan-1", 0), ("plan-2", 1))
    ]
    AvailabilityRepository(world.database).mirror(silences)
    # Der erste Termin ist dem Plan zugeordnet, die Zuordnung des zweiten fehlt schon.
    PlanRepository(world.database).record(1, world.day(3), "plan-1", start, "srv-app-01")
    items = _items(_as(client, "admin").get(world.page).text)
    assert items.count("Wartungsfenster: 22:00-00:00 srv-app-01") == 2
    assert "Wartung: 22:00-00:00 srv-app-01" not in items


# --- Abo ------------------------------------------------------------------------------------


def _create_feed(client: TestClient, page: str = "/calendar") -> str:
    html = client.get(page).text
    created = client.post(f"/account/kalender/{FEED_ALL}", data={"csrf_token": csrf_from(html)})
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    assert "Kalender-Abo: Portal: alle Termine" in created.text
    assert '<a href="/calendar">← Zurück zum Kalender</a>' in created.text
    match = re.search(rf'value="{BASE}(/kalender/alle/[^"]+\.ics)"', created.text)
    assert match, created.text
    return match[1]


def _fetch(client: TestClient, path: str):
    client.cookies.clear()
    return client.get(path)


def test_feed_carries_all_sources(client: TestClient, world: World) -> None:
    _as(client, "admin")
    assert "Noch kein Abo eingerichtet." in client.get("/calendar").text
    path = _create_feed(client)
    feed = _fetch(client, path)
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("text/calendar")
    assert feed.headers["content-disposition"] == 'inline; filename="alle.ics"'
    body = feed.text.replace("\r\n ", "").replace(DASH, "-")
    assert "X-WR-CALNAME:Portal: alle Termine" in body
    for summary in (
        "Zertifikat läuft ab: betrieb.firma.example",
        "Lizenz läuft ab: Datenbank (Hersteller A)",
        "Zugang läuft ab: svc-backup",
        "Wartungsfenster 22:00-00:00: srv-app-01",
        "Wartungsfenster 22:00-00:00: Alle Server",
        "Wartung 08:00-10:30: srv-net-01",
        "Aufgabe fällig: Firewall prüfen",
    ):
        assert f"SUMMARY:{summary}" in body, summary
    assert body.count("BEGIN:VEVENT") == 13
    assert f"DTSTART;VALUE=DATE:{world.day(10):%Y%m%d}" in body
    assert f"URL:{BASE}/tasks/1" in body
    assert f"URL:{BASE}/certmanager/certificates/1" in body
    # Seit 4.13.0 steht die Adresse auch im Text: Outlook zeigt die Eigenschaft URL nicht.
    assert f"\\nSachgebiet: Betrieb\\nIm Portal öffnen: {BASE}/tasks/1\r\n" in body
    assert body.count("Im Portal öffnen: ") == 13
    assert "Sachgebiet: Betrieb" in body
    uids = re.findall(r"UID:(\S+)", body)
    assert len(set(uids)) == len(uids) == 13
    assert all(uid.endswith("@portal.example.test") for uid in uids)
    # Dieselben Kennungen beim nächsten Abruf: Das Kalenderprogramm erkennt die Termine wieder.
    assert (
        re.findall(r"UID:(\S+)", _fetch(client, path).text.replace("\r\n ", "").replace(DASH, "-"))
        == uids
    )

    # Das Abo der Zertifikate bleibt ein eigenes; die Schlüssel gelten nicht über Kreuz.
    assert _fetch(client, path.replace("/alle/", "/zertifikate/")).status_code == 404
    feeds = CalendarFeeds(world.database)
    assert feeds.state(1, FEED_ALL) is not None
    assert feeds.state(1, FEED_CERTIFICATES) is None

    _as(client, "admin")
    page = client.get("/calendar").text
    assert '<summary class="button">Kalender-Abo verwalten</summary>' in page
    assert "zuletzt abgerufen" in page
    ended = client.post(
        f"/account/kalender/{FEED_ALL}/loeschen",
        data={"csrf_token": csrf_from(page)},
        follow_redirects=False,
    )
    assert ended.status_code == 303
    assert ended.headers["location"] == "/calendar?msg=feed_revoked"
    back = client.get(ended.headers["location"]).text
    assert "Das Kalender-Abo ist beendet" in back
    assert '<details class="create-fold" id="kalender-abo" open>' in back
    assert _fetch(client, path).status_code == 404
    with world.database.connect() as conn:
        actions = [row[0] for row in conn.execute("SELECT action, target FROM audit_log")]
    assert "Kalender-Abo: Link erzeugen" in actions
    assert "Kalender-Abo: beenden" in actions


def test_feed_follows_rights_at_the_time_of_the_fetch(client: TestClient, world: World) -> None:
    users = Repository(world.database)
    path = _create_feed(_as(client, "leser"))
    body = _fetch(client, path).text.replace("\r\n ", "").replace(DASH, "-")
    assert "betrieb.firma.example" in body
    assert "Wartungsfenster 22:00-00:00: Alle Server" in body
    for hidden in ("netz.firma.example", "svc-backup", "srv-net-01", "Switch tauschen"):
        assert hidden not in body, hidden

    tina = _create_feed(_as(client, "tina"))
    body = _fetch(client, tina).text.replace("\r\n ", "").replace(DASH, "-")
    assert body.count("BEGIN:VEVENT") == 2
    assert "SUMMARY:Aufgabe fällig: Switch tauschen" in body
    assert "Zertifikat" not in body
    # Ohne Zugang zu einer Quelle liefert der Link nichts mehr, ein neuer lässt sich nicht erzeugen.
    with world.database.transaction() as conn:
        conn.execute("DELETE FROM user_app_roles WHERE user_id = 3")
    assert _fetch(client, tina).status_code == 404
    _as(client, "ohne")
    page = client.get("/account").text
    denied = client.post(f"/account/kalender/{FEED_ALL}", data={"csrf_token": csrf_from(page)})
    assert denied.status_code == 403

    users.set_disabled("leser", True)
    assert _fetch(client, path).status_code == 404
    assert client.get("/kalender/alle/" + "x" * 43 + ".ics").status_code == 404


def _summaries(feed) -> list[str]:
    assert feed.status_code == 200, feed.text
    assert feed.headers["content-type"].startswith("text/calendar")
    body = feed.text.replace("\r\n ", "").replace(DASH, "-")
    assert body.startswith("BEGIN:VCALENDAR\r\n")
    assert body.endswith("END:VCALENDAR\r\n")
    return sorted(re.findall(r"SUMMARY:([^\r]+)", body))


def _name(feed) -> str:
    found = re.findall(r"X-WR-CALNAME:([^\r]+)", feed.text.replace("\r\n ", ""))
    assert len(found) == 1
    return found[0]


LICENSES = ["Lizenz läuft ab: Datenbank (Hersteller A)", "Zugang läuft ab: svc-backup"]
CERTIFICATES = [
    "Zertifikat läuft ab: betrieb.firma.example",
    "Zertifikat läuft ab: netz.firma.example",
]
TASKS = ["Aufgabe fällig: Firewall prüfen", "Aufgabe fällig: Switch tauschen"]


def test_feed_filters_on_the_link(client: TestClient, world: World) -> None:
    path = _create_feed(_as(client, "admin"))
    plain = _fetch(client, path)
    everything = _summaries(plain)
    assert len(everything) == 13

    # nur: eine oder mehrere Quellen; Name und Datei folgen dem Filter.
    feed = _fetch(client, path + "?nur=lizenzen")
    assert _summaries(feed) == LICENSES
    assert _name(feed) == "Portal: Lizenzen und Zugänge"
    assert feed.headers["content-disposition"] == 'inline; filename="alle-lizenzen.ics"'
    assert feed.headers["cache-control"] == "private, no-store"
    feed = _fetch(client, path + "?nur=aufgaben,zertifikate")
    assert _summaries(feed) == sorted(CERTIFICATES + TASKS)
    assert _name(feed) == "Portal: Zertifikate\\, Aufgaben"
    assert feed.headers["content-disposition"] == 'inline; filename="alle-zertifikate-aufgaben.ics"'
    # Groß und klein, Leerzeichen und Unbekanntes stören nicht.
    feed = _fetch(client, path + "?nur=%20LIZENZEN%20,gibtesnicht")
    assert _summaries(feed) == LICENSES
    assert _name(feed) == "Portal: Lizenzen und Zugänge"

    # aus: alles außer diesen, wie auf der Seite.
    feed = _fetch(client, path + "?aus=wartung,aufgaben")
    assert _summaries(feed) == sorted(CERTIFICATES + LICENSES)
    assert _name(feed) == "Portal: Zertifikate\\, Lizenzen und Zugänge"
    assert feed.headers["content-disposition"] == 'inline; filename="alle-zertifikate-lizenzen.ics"'
    # nur hat Vorrang vor aus, auch wenn beide dieselbe Quelle nennen.
    feed = _fetch(client, path + "?nur=lizenzen&aus=lizenzen,zertifikate")
    assert _summaries(feed) == LICENSES
    assert _name(feed) == "Portal: Lizenzen und Zugänge"

    # team: wie auf der Seite; Wartungen für alle Server gehören zu jedem Sachgebiet.
    feed = _fetch(client, path + "?team=netz")
    assert _summaries(feed) == [
        "Aufgabe fällig: Switch tauschen",
        "Wartung 08:00-10:30: srv-net-01",
        "Wartungsfenster 22:00-00:00: Alle Server",
        "Wartungsfenster 22:00-00:00: Sachgebiet Netz",
        "Wartungsfenster 22:00-00:00: srv-net-01",
        "Zertifikat läuft ab: netz.firma.example",
        "Zugang läuft ab: svc-backup",
    ]
    assert _name(feed) == "Portal: alle Termine (Netz)"
    assert feed.headers["content-disposition"] == 'inline; filename="alle-sachgebiet.ics"'
    feed = _fetch(client, path + "?nur=zertifikate,lizenzen&team=Betrieb")
    assert _summaries(feed) == [
        "Lizenz läuft ab: Datenbank (Hersteller A)",
        "Zertifikat läuft ab: betrieb.firma.example",
    ]
    assert _name(feed) == "Portal: Zertifikate\\, Lizenzen und Zugänge (Betrieb)"
    assert (
        feed.headers["content-disposition"]
        == 'inline; filename="alle-zertifikate-lizenzen-sachgebiet.ics"'
    )

    # Ohne wirksamen Filter bleibt alles wie ohne Zusatz.
    for query in ("?nur=", "?aus=gibtesnicht", "?aus=&team=", "?monat=2027-01"):
        feed = _fetch(client, path + query)
        assert _summaries(feed) == everything, query
        assert _name(feed) == "Portal: alle Termine", query
        assert feed.headers["content-disposition"] == 'inline; filename="alle.ics"', query


def test_feed_filter_that_matches_nothing_is_an_empty_calendar(
    client: TestClient, world: World
) -> None:
    path = _create_feed(_as(client, "admin"))
    for query, name, filename in (
        ("?nur=gibtesnicht", "Portal: keine Quelle", "alle-leer.ics"),
        ("?nur=,", "Portal: keine Quelle", "alle-leer.ics"),
        (
            "?aus=zertifikate,lizenzen,wartung,aufgaben",
            "Portal: keine Quelle",
            "alle-leer.ics",
        ),
        (
            "?team=Gibtesnicht",
            "Portal: alle Termine (unbekanntes Sachgebiet)",
            "alle-sachgebiet.ics",
        ),
    ):
        feed = _fetch(client, path + query)
        assert _summaries(feed) == [], query
        assert "BEGIN:VEVENT" not in feed.text, query
        assert _name(feed) == name, query
        assert feed.headers["content-disposition"] == f'inline; filename="{filename}"', query

    # Eine Eingabe steht nie im Kalender oder in einer Kopfzeile, auch keine überlange.
    evil = 'x"\r\nX-Injected: 1;,' + "ä" * 400
    feed = client.get(path, params={"team": evil, "nur": "a" * 5000, "aus": evil})
    assert _summaries(feed) == []
    assert _name(feed) == "Portal: keine Quelle (unbekanntes Sachgebiet)"
    assert feed.headers["content-disposition"] == 'inline; filename="alle-leer-sachgebiet.ics"'
    assert "Injected" not in feed.text
    assert "x-injected" not in feed.headers
    assert "ä" not in feed.text


def test_feed_filter_never_widens_the_rights(client: TestClient, world: World) -> None:
    # tina darf nur die Aufgaben öffnen: Eine andere Quelle zu verlangen liefert nichts.
    tina = _create_feed(_as(client, "tina"))
    feed = _fetch(client, tina + "?nur=lizenzen")
    assert _summaries(feed) == []
    assert _name(feed) == "Portal: Lizenzen und Zugänge"
    feed = _fetch(client, tina + "?nur=lizenzen,aufgaben")
    assert _summaries(feed) == TASKS
    assert _summaries(_fetch(client, tina + "?aus=aufgaben")) == []
    assert _summaries(_fetch(client, tina + "?aus=lizenzen")) == TASKS

    # leser ist auf Betrieb eingeschränkt: Ein fremdes Sachgebiet liefert nichts, auch nicht
    # die Wartungen für alle Server; das eigene engt weiter ein.
    leser = _create_feed(_as(client, "leser"))
    own = _summaries(_fetch(client, leser))
    feed = _fetch(client, leser + "?team=Netz")
    assert _summaries(feed) == []
    assert _name(feed) == "Portal: alle Termine (unbekanntes Sachgebiet)"
    feed = _fetch(client, leser + "?team=betrieb")
    assert _name(feed) == "Portal: alle Termine (Betrieb)"
    narrowed = _summaries(feed)
    assert "Wartungsfenster 22:00-00:00: Sachgebiet Netz" in own
    assert narrowed == [s for s in own if s != "Wartungsfenster 22:00-00:00: Sachgebiet Netz"]
    body = _fetch(client, leser + "?nur=zertifikate,lizenzen").text
    assert "betrieb.firma.example" in body
    for hidden in ("netz.firma.example", "svc-backup"):
        assert hidden not in body, hidden

    # Ohne jede Quelle bleibt es bei 404, mit und ohne Filter.
    with world.database.transaction() as conn:
        conn.execute("DELETE FROM user_app_roles WHERE user_id = 3")
    assert _fetch(client, tina + "?nur=aufgaben").status_code == 404
    assert _fetch(client, "/kalender/alle/" + "x" * 43 + ".ics?nur=aufgaben").status_code == 404


def test_created_link_comes_with_ready_made_filters(client: TestClient, world: World) -> None:
    _as(client, "admin")
    page = client.get("/calendar").text
    assert "?nur=lizenzen" in page
    assert "Abo-Link erzeugen" in page
    assert 'name="aus"' not in page
    created = client.post(f"/account/kalender/{FEED_ALL}", data={"csrf_token": csrf_from(page)})
    links = dict(
        re.findall(
            r'<input id="feed-url-([a-z]+)" class="mono" type="text" value="([^"]+)"', created.text
        )
    )
    plain = re.search(
        rf'<input id="feed-url" class="mono" type="text" value="({BASE}[^"]+)"', created.text
    )
    assert plain
    assert links == {
        **{source.key: f"{plain[1]}?nur={source.key}" for source in SOURCES},
        "meine": f"{plain[1]}?nur=aufgaben&amp;meine=1",
    }
    for key in links:
        assert f'data-copy="feed-url-{key}"' in created.text
    assert _summaries(_fetch(client, links["lizenzen"].removeprefix(BASE))) == LICENSES

    # Von der Seite mit Filtern: zusätzlich ein Link für genau diese Ansicht.
    _as(client, "admin")
    page = client.get(world.page + "&aus=wartung,aufgaben,gibtesnicht&team=netz").text
    assert '<input type="hidden" name="aus" value="wartung,aufgaben">' in page
    assert '<input type="hidden" name="team" value="Netz">' in page
    assert "dazu einer für die Ansicht mit den Filtern oben" in page
    assert "Den bestehenden Link zeigt das Portal nicht noch einmal" in page
    created = client.post(
        f"/account/kalender/{FEED_ALL}",
        data={"csrf_token": csrf_from(page), "aus": "wartung,aufgaben", "team": "Netz"},
    )
    view = re.search(
        r'<input id="feed-url-ansicht" class="mono" type="text" value="([^"]+)"', created.text
    )
    assert view
    assert view[1].endswith(".ics?aus=wartung,aufgaben&amp;team=Netz")
    assert '<label for="feed-url-ansicht">Abo für die aktuelle Ansicht</label>' in created.text
    feed = _fetch(client, view[1].removeprefix(BASE).replace("&amp;", "&"))
    assert _summaries(feed) == [
        "Zertifikat läuft ab: netz.firma.example",
        "Zugang läuft ab: svc-backup",
    ]
    assert _name(feed) == "Portal: Zertifikate\\, Lizenzen und Zugänge (Netz)"

    # Nur Quellen, die der Benutzer öffnen darf; ein fremdes Sachgebiet kommt nicht in den Link.
    _as(client, "tina")
    page = client.get("/calendar").text
    created = client.post(
        f"/account/kalender/{FEED_ALL}",
        data={"csrf_token": csrf_from(page), "aus": "lizenzen", "team": "Ein Sachgebiet"},
    )
    assert re.findall(r'id="feed-url-([a-z]+)"', created.text) == ["ansicht", "aufgaben", "meine"]
    assert '.ics?team=Ein%20Sachgebiet"' in created.text
    client.cookies.clear()
    _as(client, "leser")
    page = client.get("/calendar").text
    created = client.post(
        f"/account/kalender/{FEED_ALL}",
        data={"csrf_token": csrf_from(page), "team": "Netz"},
    )
    assert "feed-url-ansicht" not in created.text
    assert "team=" not in created.text.split("<h2>Einrichten</h2>")[0].split("</h1>")[1].replace(
        '<span class="mono">team=</span>', ""
    )


def _own_tasks(world: World) -> None:
    """tina: eine Aufgabe verantwortlich, an einer von admin mitwirkend, eine erledigt."""
    users = {name: _user_id(world.database, name) for name in ("admin", "tina")}
    tasks = TaskRepository(world.database)
    for title, assignee, others, status in (
        ("Eigene", "tina", (), "offen"),
        ("Mitwirken", "admin", (users["tina"],), "offen"),
        ("Fertig", "tina", (), "erledigt"),
        ("Fremde", "admin", (), "offen"),
    ):
        tasks.create(
            TaskInput(
                title=title,
                team="Netz",
                due_on=world.day(12),
                assignee_id=users[assignee],
                contributor_ids=others,
                status=status,
            ),
            actor="admin",
            now=datetime.now(UTC),
        )


def _user_id(database: Database, name: str) -> int:
    with database.connect() as conn:
        return conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]


OWN = ["Aufgabe fällig: Eigene", "Aufgabe fällig: Mitwirken"]


def test_only_own_tasks_on_the_page(client: TestClient, world: World) -> None:
    _own_tasks(world)
    key = month_key(world.month)
    _as(client, "tina")
    page = client.get(world.page).text
    assert "Aufgabe: Fremde" in _items(page)
    assert f'pcal-off" href="/calendar?monat={key}&amp;meine=1"' in page
    page = client.get(world.page + "&meine=1").text
    assert _items(page) == ["Aufgabe: Eigene", "Aufgabe: Mitwirken"]
    assert f'pcal-on" href="/calendar?monat={key}"' in page
    assert "Aufgaben nur, wenn du verantwortlich bist oder mitwirkst." in page
    # Teamauswahl und Abo behalten den Filter.
    assert page.count('<input type="hidden" name="meine" value="1">') == 2

    # Die anderen Quellen bleiben; ohne die Aufgaben gibt es weder Knopf noch Filter.
    client.cookies.clear()
    _as(client, "admin")
    items = _items(client.get(world.page + "&meine=1").text)
    assert "Zertifikat: netz.firma.example" in items
    assert [item for item in items if item.startswith("Aufgabe:")] == [
        "Aufgabe: Fremde",
        "Aufgabe: Mitwirken",
    ]
    page = client.get(world.page + "&aus=aufgaben&meine=1").text
    assert "Nur meine Aufgaben" not in page
    assert 'name="meine"' not in page


def test_only_own_tasks_in_the_feed(client: TestClient, world: World) -> None:
    _own_tasks(world)
    _as(client, "tina")
    page = client.get(world.page + "&meine=1").text
    created = client.post(
        f"/account/kalender/{FEED_ALL}", data={"csrf_token": csrf_from(page), "meine": "1"}
    )
    links = dict(re.findall(r'<input id="feed-url-([a-z]+)"[^>]* value="([^"]+)"', created.text))
    assert links["ansicht"].endswith(".ics?meine=1")
    path = links["aufgaben"].removeprefix(BASE).split("?")[0]

    feed = _fetch(client, links["meine"].removeprefix(BASE).replace("&amp;", "&"))
    assert _summaries(feed) == OWN
    assert _name(feed) == "Portal: Meine Aufgaben"
    assert feed.headers["content-disposition"] == 'inline; filename="alle-aufgaben-meine.ics"'
    feed = _fetch(client, path + "?meine=1")
    assert _summaries(feed) == OWN
    assert _name(feed) == "Portal: alle Termine\\, nur meine Aufgaben"
    # Nur „1“ schaltet ein; ein Abo ohne Zusatz bleibt, wie es war.
    for query in ("", "?meine=0", "?meine="):
        assert "Aufgabe fällig: Fremde" in _summaries(_fetch(client, path + query))
    assert _summaries(_fetch(client, path + "?nur=aufgaben&meine=1&team=Betrieb")) == []


def test_own_tasks_filter_never_shows_foreign_teams(client: TestClient, world: World) -> None:
    """leser ist auf Betrieb eingeschränkt: Mitwirken in Netz öffnet ihm die Aufgabe nicht."""
    TaskRepository(world.database).create(
        TaskInput(
            title="Im fremden Bereich",
            team="Netz",
            due_on=world.day(12),
            contributor_ids=(_user_id(world.database, "leser"),),
        ),
        actor="admin",
        now=datetime.now(UTC),
    )
    path = _create_feed(_as(client, "leser"))
    assert _summaries(_fetch(client, path + "?nur=aufgaben&meine=1")) == []
    # Ohne die Aufgaben im Filter ändert „meine“ nichts, auch nicht am Namen.
    feed = _fetch(client, path + "?nur=lizenzen&meine=1")
    assert _summaries(feed) == ["Lizenz läuft ab: Datenbank (Hersteller A)"]
    assert _name(feed) == "Portal: Lizenzen und Zugänge"


def test_feed_needs_the_csrf_token(client: TestClient) -> None:
    _as(client, "admin")
    assert client.post(f"/account/kalender/{FEED_ALL}", data={}).status_code == 403
    assert client.post(f"/account/kalender/{FEED_ALL}/loeschen", data={}).status_code == 403


# --- Migration 128 --------------------------------------------------------------------------


def test_migration_128_keeps_feeds_and_allows_the_new_one(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:127]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 127")
        for name in ("erika", "max"):
            conn.execute(
                "INSERT INTO users (username, password_hash, role, created_at)"
                " VALUES (?, 'x', 'user', ?)",
                (name, STAMP),
            )
        conn.execute(
            "INSERT INTO calendar_feeds (user_id, feed, key_hash, created_at, used_at)"
            " VALUES (1, 'zertifikate', 'hash-1', ?, ?), (2, 'zertifikate', 'hash-2', ?, NULL)",
            (STAMP, STAMP, STAMP),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO calendar_feeds (user_id, feed, key_hash, created_at)"
                " VALUES (1, 'alle', 'hash-3', ?)",
                (STAMP,),
            )
    assert latest_schema_version() >= 128

    Database(path).migrate()

    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        rows = conn.execute(
            "SELECT user_id, feed, key_hash, created_at, used_at FROM calendar_feeds"
            " ORDER BY user_id"
        ).fetchall()
        assert rows == [
            (1, "zertifikate", "hash-1", STAMP, STAMP),
            (2, "zertifikate", "hash-2", STAMP, None),
        ]
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "calendar_feeds_new" not in names
        conn.execute(
            "INSERT INTO calendar_feeds (user_id, feed, key_hash, created_at)"
            " VALUES (1, 'alle', 'hash-3', ?)",
            (STAMP,),
        )
        # Die Regeln der Tabelle gelten weiter: ein Abo je Benutzer und Kalender, Schlüssel
        # eindeutig, unbekannter Kalender abgelehnt, Abos gehen mit dem Benutzer.
        for values in ("(1, 'alle', 'hash-4', ?)", "(2, 'alle', 'hash-3', ?)", "(2, 'x', 'h', ?)"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO calendar_feeds (user_id, feed, key_hash, created_at)"  # noqa: S608
                    f" VALUES {values}",
                    (STAMP,),
                )
        conn.execute("DELETE FROM users WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM calendar_feeds").fetchone()[0] == 1
    # Ein zweiter Lauf (Tests älterer Migrationen spielen 128 erneut ab) lässt die Abos stehen.
    with closing(sqlite3.connect(path)) as conn, conn:
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 127")
    Database(path).migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM calendar_feeds").fetchone()[0] == 1

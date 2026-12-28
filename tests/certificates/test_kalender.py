"""Seit 3.68.0: Kalender der Abläufe (Monatsraster, Zeitstrahl) und Kalender-Abo als ICS."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from infraportal.calendarfeed import (
    FEED_CERTIFICATES,
    AllDayEvent,
    CalendarFeeds,
    ics_calendar,
)
from infraportal.certificates.calendar import (
    STRIP_MONTHS,
    add_months,
    month_grid,
    parse_month,
    year_strip,
)
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata, CertificateRecord
from infraportal.certificates.repository import Repository as CertRepo
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_VIEWER
from infraportal.repository import Repository as UserRepo

from ..conftest import TEST_PASSWORD
from .conftest import PrefixedClient, csrf_from, login, make_bundle

BERLIN = ZoneInfo("Europe/Berlin")
FEED_FORM = "http://testserver/account/kalender/zertifikate"


def _add(
    database: Database,
    name: str,
    not_after: datetime,
    *,
    team: str = "",
    serial: int = 0x100,
) -> int:
    users = UserRepo(database)
    creator = users.active_user(1)
    assert creator is not None
    parsed = parse_certificate_file(make_bundle(name, not_after=not_after, serial=serial).leaf_pem)
    return CertRepo(database).add_certificate(
        parsed.certificate,
        metadata=CertificateMetadata(team=team),
        source_filename=f"{name}.pem",
        created_by=creator,
    )


def _records(database: Database) -> list[CertificateRecord]:
    return CertRepo(database).list_certificates()


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "kalender.sqlite3")
    database.migrate()
    UserRepo(database).create_user("admin", TEST_PASSWORD)
    return database


# --- Monate, Raster, Zeitstrahl ------------------------------------------------------------


def test_parse_and_add_months() -> None:
    today = date(2026, 12, 17)
    assert parse_month("2027-03", today) == date(2027, 3, 1)
    assert parse_month("", today) == date(2026, 12, 1)
    assert parse_month("2027-13", today) == date(2026, 12, 1)
    assert parse_month("1999-01", today) == date(2026, 12, 1)
    assert parse_month("März", today) == date(2026, 12, 1)
    assert add_months(date(2026, 12, 1), 1) == date(2027, 1, 1)
    assert add_months(date(2027, 1, 1), -1) == date(2026, 12, 1)
    assert add_months(date(2026, 1, 1), 23) == date(2027, 12, 1)


def test_grid_uses_display_timezone(tmp_path: Path) -> None:
    database = _database(tmp_path)
    # 23:30 UTC am 31. März ist in Berlin schon der 1. April.
    _add(database, "spaet.firma.example", datetime(2027, 3, 31, 23, 30, tzinfo=UTC), serial=1)
    _add(database, "mitte.firma.example", datetime(2027, 4, 15, 10, 0, tzinfo=UTC), serial=2)
    records = _records(database)
    april = month_grid(records, date(2027, 4, 1), date(2027, 4, 15), BERLIN)
    days = {cell.day: cell for week in april for cell in week}
    assert all(len(week) == 7 for week in april)
    assert april[0][0].day.weekday() == 0
    assert [c.display_name for c in days[date(2027, 4, 1)].certificates] == ["spaet.firma.example"]
    assert days[date(2027, 4, 15)].today
    assert [c.display_name for c in days[date(2027, 4, 15)].certificates] == ["mitte.firma.example"]
    # Tage des Vormonats im Raster bleiben leer.
    assert days[date(2027, 3, 31)].in_month is False
    assert days[date(2027, 3, 31)].certificates == ()
    march = month_grid(records, date(2027, 3, 1), date(2027, 4, 15), BERLIN)
    assert not any(cell.certificates for week in march for cell in week)


def test_year_strip_counts(tmp_path: Path) -> None:
    database = _database(tmp_path)
    for serial, day in enumerate((5, 6, 7), start=10):
        _add(
            database,
            f"jan{serial}.firma.example",
            datetime(2027, 1, day, tzinfo=UTC),
            serial=serial,
        )
    _add(database, "mai.firma.example", datetime(2027, 5, 2, tzinfo=UTC), serial=20)
    _add(database, "spaeter.firma.example", datetime(2028, 1, 2, tzinfo=UTC), serial=21)
    strip = year_strip(_records(database), date(2026, 12, 1), date(2027, 5, 1), BERLIN)
    assert len(strip) == STRIP_MONTHS
    assert [bar.count for bar in strip] == [0, 3, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]
    assert strip[0].path == ""
    assert strip[1].path.startswith("M")
    assert [bar.selected for bar in strip].index(True) == 5
    assert strip[1].key == "2027-01"
    assert strip[1].short == "Jan 27"
    # Die höchste Säule füllt die Höhe, die kleinere ist kürzer, aber sichtbar.
    assert strip[1].label_y < strip[5].label_y


# --- ICS ------------------------------------------------------------------------------------


def test_ics_escapes_folds_and_uses_crlf() -> None:
    long_name = "sehr-lang-" * 12 + "ü.firma.example"
    text = ics_calendar(
        "Zertifikate, Abläufe",
        [
            AllDayEvent(
                uid="zertifikat-1@portal",
                day=date(2027, 4, 1),
                summary=f"Zertifikat läuft ab: {long_name}",
                description="Server / System: a, b\nSachgebiet: Betrieb; Netz",
                url="https://portal.example/certmanager/certificates/1",
            )
        ],
        datetime(2026, 12, 17, 8, 0, tzinfo=UTC),
    )
    assert text.startswith("BEGIN:VCALENDAR\r\n")
    assert text.endswith("END:VCALENDAR\r\n")
    assert "\n" not in text.replace("\r\n", "")
    for line in text.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    unfolded = text.replace("\r\n ", "")
    assert "X-WR-CALNAME:Zertifikate\\, Abläufe" in unfolded
    assert "DTSTART;VALUE=DATE:20270401" in unfolded
    assert "DTEND;VALUE=DATE:20270402" in unfolded
    assert "DTSTAMP:20261217T080000Z" in unfolded
    assert f"SUMMARY:Zertifikat läuft ab: {long_name}" in unfolded
    # Seit 4.13.0: die Adresse auch als letzte Zeile im Text, weil Outlook ``URL`` nicht zeigt.
    assert (
        "DESCRIPTION:Server / System: a\\, b\\nSachgebiet: Betrieb\\; Netz"
        "\\nIm Portal öffnen: https://portal.example/certmanager/certificates/1\r\n" in unfolded
    )
    assert "URL:https://portal.example/certmanager/certificates/1\r\n" in unfolded


def test_ics_link_in_the_text_only_for_an_absolute_address() -> None:
    def text(description: str, url: str) -> str:
        event = AllDayEvent("a@portal", date(2027, 4, 1), "Titel", description, url)
        return ics_calendar("Name", [event], datetime(2026, 12, 17, 8, 0, tzinfo=UTC))

    assert "DESCRIPTION:Im Portal öffnen: https://portal.example.test/tasks/1\r\n" in text(
        "", "https://portal.example.test/tasks/1"
    )
    assert "DESCRIPTION" not in text("", "")
    relative = text("Status: offen", "/tasks/1")
    assert "DESCRIPTION:Status: offen\r\n" in relative
    assert "Im Portal öffnen" not in relative


def test_feed_keys(tmp_path: Path) -> None:
    database = _database(tmp_path)
    feeds = CalendarFeeds(database)
    now = datetime(2026, 12, 17, 8, 0, tzinfo=UTC)
    assert feeds.state(1, FEED_CERTIFICATES) is None
    first = feeds.create(1, FEED_CERTIFICATES, now)
    assert feeds.user_for(first, FEED_CERTIFICATES, now) == 1
    state = feeds.state(1, FEED_CERTIFICATES)
    assert state is not None
    assert state.used_at == now
    # Nur stündlich nachgeführt.
    feeds.user_for(first, FEED_CERTIFICATES, now + timedelta(minutes=10))
    state = feeds.state(1, FEED_CERTIFICATES)
    assert state is not None
    assert state.used_at == now
    with database.connect() as conn:
        stored = conn.execute("SELECT key_hash FROM calendar_feeds").fetchone()[0]
    assert first not in stored
    second = feeds.create(1, FEED_CERTIFICATES, now)
    assert second != first
    assert feeds.user_for(first, FEED_CERTIFICATES, now) is None
    assert feeds.user_for(second, FEED_CERTIFICATES, now) == 1
    assert feeds.user_for("kurz", FEED_CERTIFICATES, now) is None
    assert feeds.user_for(second + "/../x", FEED_CERTIFICATES, now) is None
    assert feeds.revoke(1, FEED_CERTIFICATES)
    assert not feeds.revoke(1, FEED_CERTIFICATES)
    assert feeds.user_for(second, FEED_CERTIFICATES, now) is None


# --- Seiten und Abruf -----------------------------------------------------------------------


def _create_feed(client: PrefixedClient) -> str:
    page = client.get("/kalender")
    assert page.status_code == 200
    created = client.post(FEED_FORM, data={"csrf_token": csrf_from(page.text)})
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    match = re.search(
        r'value="(https://certs\.example\.test/kalender/zertifikate/[^"]+\.ics)"', created.text
    )
    assert match, created.text
    return match[1]


def _fetch(client: PrefixedClient, url: str):
    path = url.removeprefix("https://certs.example.test")
    client.cookies.clear()
    return client.get("http://testserver" + path)


def test_calendar_page_and_feed(logged_in: PrefixedClient, settings: Settings) -> None:
    database = Database(settings.database_path)
    soon = datetime.now(UTC) + timedelta(days=3)
    _add(database, "bald.firma.example", soon, team="Betrieb", serial=0x31)
    month = soon.astimezone(BERLIN).strftime("%Y-%m")
    page = logged_in.get(f"/kalender?monat={month}")
    assert page.status_code == 200
    assert "bald.firma.example" in page.text
    assert "cal-critical" in page.text
    assert "Abläufe in den nächsten zwölf Monaten" in page.text
    assert 'href="/certmanager/kalender"' in logged_in.get("/").text
    assert "Noch kein Abo eingerichtet." in page.text

    url = _create_feed(logged_in)
    feed = _fetch(logged_in, url)
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("text/calendar")
    body = feed.text.replace("\r\n ", "")
    assert "SUMMARY:Zertifikat läuft ab: bald.firma.example" in body
    assert "URL:https://certs.example.test/certmanager/certificates/" in body
    assert "Sachgebiet: Betrieb" in body

    # Wieder angemeldet: Der Kalender zeigt das Abo; ein neuer Link macht den alten ungültig.
    assert login(logged_in).status_code == 303
    assert "zuletzt abgerufen" in logged_in.get("/kalender").text
    newer = _create_feed(logged_in)
    assert _fetch(logged_in, url).status_code == 404
    assert _fetch(logged_in, newer).status_code == 200

    assert login(logged_in).status_code == 303
    page = logged_in.get("/kalender")
    ended = logged_in.post(
        FEED_FORM + "/loeschen",
        data={"csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert ended.status_code == 303
    assert ended.headers["location"] == "/kalender?msg=feed_revoked"
    assert _fetch(logged_in, newer).status_code == 404
    with database.connect() as conn:
        actions = [row[0] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Kalender-Abo: Link erzeugen" in actions
    assert "Kalender-Abo: beenden" in actions


def test_feed_unknown_or_wrong(client: PrefixedClient) -> None:
    assert (
        client.get("http://testserver/kalender/zertifikate/" + "x" * 43 + ".ics").status_code == 404
    )
    assert client.get("http://testserver/kalender/anderes/" + "x" * 43 + ".ics").status_code == 404
    form = client.post(FEED_FORM, data={}, follow_redirects=False)
    assert form.status_code in (303, 403)


def test_viewer_and_team_scope(client: PrefixedClient, settings: Settings) -> None:
    database = Database(settings.database_path)
    users = UserRepo(database)
    _add(
        database,
        "betrieb.firma.example",
        datetime.now(UTC) + timedelta(days=20),
        team="Betrieb",
        serial=0x41,
    )
    _add(
        database,
        "netz.firma.example",
        datetime.now(UTC) + timedelta(days=21),
        team="Netz",
        serial=0x42,
    )
    users.create_user("leser", TEST_PASSWORD, ROLE_VIEWER)
    users.set_teams("leser", ("Betrieb",), restricted=True)
    assert login(client, "leser").status_code == 303
    url = _create_feed(client)
    body = _fetch(client, url).text
    assert "betrieb.firma.example" in body
    assert "netz.firma.example" not in body
    # Gesperrt: Der Link liefert nichts mehr.
    users.set_disabled("leser", True)
    assert _fetch(client, url).status_code == 404


def test_the_feed_is_a_button_at_the_top(logged_in: PrefixedClient) -> None:
    """Das Abo klappt oben auf, statt unter dem Raster zu
    stehen. Zu, außer die Seite kommt von „Abo beenden“ zurück."""
    page = logged_in.get("/kalender").text
    assert '<details class="create-fold" id="kalender-abo">' in page
    assert '<summary class="button">Im eigenen Kalender abonnieren</summary>' in page
    assert page.index('id="kalender-abo"') < page.index('class="cal-strip"')
    assert page.index("Noch kein Abo eingerichtet.") < page.index('class="cal-grid"')
    _create_feed(logged_in)
    page = logged_in.get("/kalender").text
    assert '<details class="create-fold" id="kalender-abo">' in page
    assert '<summary class="button">Kalender-Abo verwalten</summary>' in page
    back = logged_in.get("/kalender?msg=feed_revoked").text
    assert '<details class="create-fold" id="kalender-abo" open>' in back

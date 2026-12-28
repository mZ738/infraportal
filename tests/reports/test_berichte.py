"""Seit 3.27.0: Monats- und Wochenbericht über alle Anwendungen, Schwachstellenbericht. Seit
3.30.0 eine eigene Anwendung unter /reports/, die alten Adressen leiten um.

Ein Monatsbericht, dazu ein Wochenbericht, für die
Schwachstellen beides eigens; als PDF speicherbar über das Drucklayout.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings, load_settings
from infraportal.db import Database, utc_now
from infraportal.reports.overview import BETTER, DOWN, MINUS, SAME, UP, WORSE, Series
from infraportal.reports.period import (
    MONTH,
    WEEK,
    month_period,
    period_nav,
    read_period,
    recent_months,
    recent_weeks,
    week_period,
)
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import base_env, login

OTHER = "Ein-anderes-Passwort-2026!"
TODAY = date(2026, 11, 28)


def insert(conn: sqlite3.Connection, table: str, **values: object) -> int:
    """Eine Zeile mit den genannten Werten; Pflichtspalten ohne Vorgabe bekommen leer bzw. 0,
    Verweise auf andere Tabellen die 1."""
    row = dict(values)
    references = {entry[3] for entry in conn.execute(f"PRAGMA foreign_key_list({table})")}
    for _, name, kind, notnull, default, primary in conn.execute(f"PRAGMA table_info({table})"):
        if name in row or not notnull or default is not None or primary:
            continue
        number = "INT" in kind.upper() or "REAL" in kind.upper()
        row[name] = 1 if name in references else 0 if number else ""
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    cursor = conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))  # noqa: S608
    return cursor.lastrowid or 0


# --- Zeitraum -----------------------------------------------------------------------------------


def test_month_and_week_have_their_bounds() -> None:
    november = month_period("2026-11", TODAY)
    assert november is not None
    assert (november.kind, november.first, november.last, november.running) == (
        MONTH,
        date(2026, 11, 1),
        TODAY,
        True,
    )
    assert (november.name, november.title, november.query) == (
        "Monatsbericht",
        "November 2026",
        "month=2026-11",
    )
    october = month_period("2026-10", TODAY)
    assert october is not None
    assert (october.last, october.running) == (date(2026, 10, 31), False)
    december = month_period("2025-12", TODAY)
    assert december is not None
    assert december.last == date(2025, 12, 31)
    week = week_period("2026-W48", TODAY)
    assert week is not None
    assert (week.kind, week.first, week.last, week.running) == (
        WEEK,
        date(2026, 11, 23),
        TODAY,
        True,
    )
    assert (week.name, week.title, week.query) == ("Wochenbericht", "KW 48/2026", "week=2026-W48")
    full = week_period("2026-W47", TODAY)
    assert full is not None
    assert (full.first, full.last, full.running) == (date(2026, 11, 16), date(2026, 11, 22), False)
    # Die erste Woche eines Jahres kann im alten Jahr beginnen.
    assert week_period("2026-W01", TODAY).first == date(2025, 12, 29)  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "key", ["", "2026", "2026-13", "2026-00", "x-y", "2027-01", "1999-01", "2026-11-01"]
)
def test_unknown_months_are_refused(key: str) -> None:
    assert month_period(key, TODAY) is None


@pytest.mark.parametrize("key", ["", "2026-48", "2026-W54", "2026-W00", "2026-Wxx", "2027-W02"])
def test_unknown_weeks_are_refused(key: str) -> None:
    assert week_period(key, TODAY) is None


def test_the_choice_is_limited_to_the_last_twelve() -> None:
    months, weeks = recent_months(TODAY), recent_weeks(TODAY)
    assert [m.key for m in months][:3] == ["2026-11", "2026-10", "2026-09"]
    assert (len(months), months[-1].key) == (12, "2025-12")
    assert [w.key for w in weeks][:2] == ["2026-W48", "2026-W47"]
    assert len(weeks) == 12
    assert read_period({}, TODAY).key == "2026-11"
    assert read_period({"month": "2026-09"}, TODAY).key == "2026-09"
    assert read_period({"week": "2026-W47"}, TODAY).key == "2026-W47"
    # Unbekanntes und zu Altes: der laufende Monat.
    assert read_period({"month": "2024-01"}, TODAY).key == "2026-11"
    assert read_period({"week": "unsinn", "month": "2026-10"}, TODAY).key == "2026-10"


def test_a_series_knows_its_change_and_its_line() -> None:
    series = Series(
        "x", (date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)), (10.0, 14.0, 7.0)
    )
    assert (series.first, series.last, series.change, series.drawable) == (
        10.0,
        7.0,
        f"{MINUS}3",
        True,
    )
    points = [tuple(map(float, point.split(","))) for point in series.points.split(" ")]
    assert points[0][0] < points[1][0] < points[2][0]
    # Der höchste Wert steht oben, der niedrigste unten.
    assert points[1][1] < points[0][1] < points[2][1]
    assert series.end == tuple(series.points.split(" ")[-1].split(","))
    assert Series("x", (TODAY,), (5.0,)).change == "unverändert"
    assert not Series("x", (TODAY,), (5.0,)).drawable
    assert Series("x", (TODAY, TODAY), (5.0, 8.0)).change == "+3"
    # Je Tag ein Streifen mit Datum und Wert, für den Hinweis unter der Maus.
    assert [mark[2] for mark in series.marks] == ["01.11.: 10", "02.11.: 14", "03.11.: 7"]
    assert series.area.startswith("5.0,56 ")
    assert series.area.endswith(" 275.0,56")


def test_a_series_says_in_words_whether_it_got_better() -> None:
    days = (date(2026, 11, 1), date(2026, 11, 2))

    def trend(values: tuple[float, float], unit: str = "", good: str = "") -> tuple[str, str]:
        found = Series("x", days, values, unit, good).trend("zu Monatsbeginn")
        assert found is not None
        return found.kind, found.text

    assert trend((84.0, 75.0), good=DOWN) == (BETTER, "9 weniger als zu Monatsbeginn")
    assert trend((75.0, 84.0), good=DOWN) == (WORSE, "9 mehr als zu Monatsbeginn")
    assert trend((73.0, 74.0), " %", UP) == (BETTER, "1 Punkt höher als zu Monatsbeginn")
    assert trend((74.0, 71.5), " %", UP) == (WORSE, "2,5 Punkte niedriger als zu Monatsbeginn")
    assert trend((8.0, 8.0), good=DOWN) == (SAME, "wie zu Monatsbeginn")
    # Ohne Richtung keine Wertung: nur die Veränderung in Worten.
    assert trend((99.0, 100.0), " %") == ("", "1 Punkt höher als zu Monatsbeginn")
    assert Series("x", days[:1], (5.0,), good=UP).trend("zu Monatsbeginn") is None


def test_the_head_knows_earlier_later_and_the_other_kind() -> None:
    october = month_period("2026-10", TODAY)
    assert october is not None
    nav = period_nav(october, TODAY)
    assert (nav.older.key, nav.newer.key) == ("2026-09", "2026-11")  # type: ignore[union-attr]
    assert len(nav.choices) == 12
    assert nav.month == october
    # „Woche“ führt vom Oktober in die Woche, in der er endet (31.10. liegt in KW 44).
    assert nav.week.key == "2026-W44"
    current = period_nav(read_period({}, TODAY), TODAY)
    assert current.newer is None
    assert current.older is not None
    week = week_period("2026-W45", TODAY)
    assert week is not None
    assert period_nav(week, TODAY).month.key == "2026-11"
    oldest = recent_months(TODAY)[-1]
    assert period_nav(oldest, TODAY).older is None


# --- Seiten -------------------------------------------------------------------------------------


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(base_env(tmp_path))


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings, start_scheduler=False)
    today = utc_now().astimezone(settings.display_timezone).date()
    first = today.replace(day=1)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        with Database(settings.database_path).transaction() as conn:
            system = insert(conn, "systems", name="web01", fqdn="web01.firma.example")
            host = insert(
                conn, "vuln_hosts", key="h1", name="web01", ip="10.0.0.1", system_id=system
            )
            insert(
                conn,
                "vuln_plugins",
                plugin_id=4711,
                name="Framework veraltet",
                cve="CVE-2026-1",
                severity=4,
            )
            insert(conn, "vuln_plugins", plugin_id=4712, name="Schwache Chiffren", severity=3)
            insert(
                conn,
                "vuln_findings",
                host_id=host,
                plugin_id=4711,
                severity=4,
                state="open",
                first_seen=today.isoformat(),
            )
            insert(
                conn,
                "vuln_findings",
                host_id=host,
                plugin_id=4712,
                severity=3,
                state="open",
                first_seen="2026-01-01",
            )
            insert(
                conn,
                "vuln_findings",
                host_id=host,
                plugin_id=4712,
                port=8443,
                severity=3,
                state="fixed",
                first_seen="2026-01-01",
                fixed_at=today.isoformat(),
            )
            day = first
            while day <= today:
                number = day.day
                insert(
                    conn,
                    "maturity_daily",
                    day=day.isoformat(),
                    servers=9,
                    rated=9,
                    average=60 + number,
                    good=3,
                    fair=4,
                    weak=2,
                )
                insert(
                    conn,
                    "vuln_daily",
                    day=day.isoformat(),
                    severity=4,
                    automatic=0,
                    open_count=30 - number,
                )
                insert(
                    conn, "vuln_daily", day=day.isoformat(), severity=3, automatic=0, open_count=50
                )
                insert(
                    conn, "vuln_daily", day=day.isoformat(), severity=2, automatic=1, open_count=200
                )
                insert(
                    conn,
                    "vuln_changes",
                    day=day.isoformat(),
                    severity=4,
                    new_count=1,
                    closed_count=2,
                )
                insert(
                    conn,
                    "board_counts",
                    day=day.isoformat(),
                    project="Projekt A",
                    stale=5 + number,
                    due_passed=2,
                    unassigned=1,
                )
                insert(
                    conn,
                    "availability_daily",
                    day=day.isoformat(),
                    system_id=system,
                    samples=1440,
                    up=1430,
                    maintenance=0,
                )
                day += timedelta(days=1)
            insert(
                conn,
                "ticket_orders",
                created_at=f"{today.isoformat()}T08:00:00Z",
                username="admin",
                work_item_id=1,
                project="P",
                parent_id=1,
                path="",
                title="x",
                tenants="",
                assigned_to="",
            )
            group = insert(conn, "adwatch_groups", domain="firma.test", name="Gruppe-Admins")
            insert(
                conn,
                "adwatch_changes",
                group_id=group,
                at=f"{today.isoformat()}T08:00:00Z",
                kind="added",
                sam="geheim-konto",
                display_name="Geheim, Name",
            )
        yield test_client


def today_of(settings: Settings) -> date:
    return utc_now().astimezone(settings.display_timezone).date()


def test_the_monthly_report_shows_every_app(client: TestClient, settings: Settings) -> None:
    assert client.get("/reports/", follow_redirects=False).status_code == 303
    login(client)
    today = today_of(settings)
    page = client.get("/reports/").text
    assert "<h1>Monatsbericht " in page
    assert (
        f"01.{today.month:02d}.{today.year} bis {today.strftime('%d.%m.%Y')}"
        ' <span class="pill">läuft noch</span>'
    ) in page
    for title in (
        "Server / Systeme",
        "Schwachstellen",
        "Zertifikatsinventar",
        "Monitoring",
        "Ticket-Übersicht",
        "AD-Gruppen-Wächter",
    ):
        assert f">{title}</a>" in page
    # Keine Dopplungen: Die große Zahl steht nicht noch einmal als Zeile da,
    # und eine Anwendung mit Kennzahl oben hat unten keine Karte.
    assert "Reifegrad am Monatsende" not in page
    assert "Kritisch und hoch am Monatsende" not in page
    assert "3 gut, 4 mittel, 2 schwach" in page
    below = page.split('<div class="report-grid">', 1)[1]
    assert ">Zertifikatsinventar</a></h3>" in below
    assert ">AD-Gruppen-Wächter</a></h3>" in below
    for title in ("Server / Systeme", "Schwachstellen", "Monitoring", "Ticket-Übersicht"):
        assert f">{title}</a></h3>" not in below
    assert page.count('<dd class="report-value">99,31 %</dd>') == 1  # nur web01 als Zeile
    assert ">Weitere Anwendungen</h2>" in page
    assert f'<dd class="report-value">{today.day} / {2 * today.day}</dd>' in page
    assert (
        '<dt>web01 <span class="muted">am niedrigsten</span></dt>'
        '<dd class="report-value">99,31 %</dd>'
    ) in page
    assert f'<p class="report-big">{5 + today.day} <span class="trend' in page or today.day == 1
    assert '<dd class="report-value">1 / 0</dd>' in page
    assert 'href="/reports/schwachstellen?month=' in page
    # Personen kommen nicht vor, auch nicht aus dem Wächter.
    assert "geheim-konto" not in page
    assert "Geheim, Name" not in page
    # Drucken: Knopf (erst mit Skript sichtbar) und Skript.
    assert (
        '<button type="button" class="button primary" data-print hidden>Als PDF speichern</button>'
        in page
    )
    assert "/reports/static/print.js?v=" in page
    assert client.get("/reports/static/print.js").status_code == 200
    # Das Wichtigste: vier Kennzahlen, jede mit ihrer Linie; die Wertung steht als Wort da.
    top = page.split('<div class="report-highlights">', 1)[1].split('<div class="report-grid">')[0]
    assert top.count('<section class="card report-highlight tone-') == 4
    for app in ("systems", "vulnerabilities", "monitoring", "ticketboard"):
        assert f'report-highlight tone-{app}">' in top
    assert f'<p class="report-big">{60 + today.day} %' in top
    assert f'<p class="report-big">{80 - today.day}' in top
    assert '<p class="report-big">99,31 %</p>' in top
    assert '<p class="report-trend">im Monat, ohne Wartungszeiten</p>' in top
    assert 'href="/reports/schwachstellen?month=' in top
    if today.day > 1:
        assert top.count('<polyline class="report-line"') == 4
        assert top.count('<span class="trend better">') == 2
        assert top.count('<span class="trend worse">') == 1
        assert f"{today.day - 1} weniger als zu Monatsbeginn" in top
        assert "höher als zu Monatsbeginn" in top
        assert "<title>01." in top
    # Zeitraum: Monat oder Woche, früher und später, die letzten zwölf zur Auswahl.
    assert '<a href="/reports/?month=' in page
    assert 'aria-current="true">Monat</a>' in page
    assert '<a href="/reports/?week=' in page
    assert 'title="Früher: ' in page
    assert 'title="Später: ' not in page
    assert page.count('<li><a href="/reports/?month=') == 12
    # Reiter: die Berichte, die dieser Benutzer öffnen darf, mit dem Zeitraum.
    bar = page.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
    assert 'aria-current="page">Übersicht</a>' in bar
    assert 'href="/reports/schwachstellen?month=' in bar
    assert 'href="/reports/tickets?month=' in bar
    assert "So liest man den Bericht" in page


def test_the_weekly_report_covers_monday_to_today(client: TestClient, settings: Settings) -> None:
    login(client)
    today = today_of(settings)
    year, week, _ = today.isocalendar()
    monday = today - timedelta(days=today.weekday())
    key = f"{year:04d}-W{week:02d}"
    page = client.get("/reports/", params={"week": key}).text
    assert f'<h1>Wochenbericht <span class="report-when">KW {week}/{year}</span></h1>' in page
    assert f"{monday.strftime('%d.%m.%Y')} bis {today.strftime('%d.%m.%Y')}" in page
    # Ein Vergleich braucht zwei Tage mit Stand in der Woche. Die Testdaten beginnen am
    # Monatsersten: Am 1. eines Monats, der nicht an einem Montag beginnt, hat die Woche nur
    # einen (etwa wenn der Erste ein Dienstag ist).
    first_with_data = max(monday, today.replace(day=1))
    assert "als zu Wochenbeginn" in page or first_with_data == today
    assert "in der Woche</span>" in page
    assert f'<li><a href="/reports/?week={key}" aria-current="true">KW {week}/{year}' in page
    assert 'aria-current="true">Woche</a>' in page
    assert 'href="/reports/schwachstellen?week=' in page
    # Ein leerer Zeitraum sagt, dass es nichts gibt.
    old = (monday - timedelta(weeks=8)).isocalendar()
    empty = client.get("/reports/", params={"week": f"{old[0]:04d}-W{old[1]:02d}"}).text
    assert "report-highlights" not in empty
    assert "Für diesen Zeitraum ist kein Reifegrad festgehalten." in empty
    assert "Für diesen Zeitraum gibt es keinen Stand der Schwachstellen." in empty


def test_sections_only_for_apps_the_user_may_open(client: TestClient, settings: Settings) -> None:
    Repository(Database(settings.database_path)).create_user(
        "liest", OTHER, ROLE_VIEWER, apps=["ticketboard"]
    )
    assert login(client, "liest", OTHER).status_code == 303
    # Ohne Recht an der Anwendung Berichte gibt es sie nicht, auch nicht mit Ticket-Übersicht.
    assert client.get("/reports/").status_code == 403
    assert ">Berichte<" not in client.get("/").text
    Repository(Database(settings.database_path)).set_app_role("liest", "reports", ROLE_VIEWER)
    page = client.get("/reports/").text
    assert ">Zu Ticket-Übersicht</a>" in page
    assert page.count('<section class="card report-section tone-') == 0
    assert page.count('<section class="card report-highlight tone-') == 1
    assert "Schwachstellen" not in page.split("</header>", 1)[1].split("report-notes", 1)[0]
    bar = page.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
    assert ">Tickets</a>" in bar
    assert "Schwachstellen" not in bar
    assert client.get("/reports/schwachstellen").status_code == 403
    assert client.get("/reports/tickets").status_code == 200


def test_the_vulnerability_report(client: TestClient, settings: Settings) -> None:
    assert client.get("/reports/schwachstellen", follow_redirects=False).status_code == 303
    login(client)
    today = today_of(settings)
    page = client.get("/reports/schwachstellen").text
    assert "<h1>Schwachstellenbericht " in page
    assert 'aria-current="page">Schwachstellen</a>' in page
    end = 30 - today.day
    critical = page[page.index('<th scope="row">Kritisch</th>') :].split("</tr>", 1)[0]
    change = f'<span class="report-down">{MINUS}{29 - end}</span>' if today.day > 1 else "0"
    assert f'<td class="num">29</td><td class="num"><strong>{end}</strong></td>' in critical
    assert f'<td class="num">{change}</td>' in critical
    assert f'<td class="num">{today.day}</td><td class="num">{2 * today.day}</td>' in critical
    assert critical.endswith('<td class="num">1</td><td class="num">0</td>')
    # Seit 3.31.0 „davon unverändert“: schon vor dem Zeitraum gesehen und am Ende noch offen.
    # Der kritische Fund ist von heute; von den beiden hohen aus dem Januar ist einer behoben.
    assert f'<strong>{end}</strong></td><td class="num">0</td>' in critical
    high = page[page.index('<th scope="row">Hoch</th>') :].split("</tr>", 1)[0]
    assert (
        '<td class="num">50</td><td class="num"><strong>50</strong></td><td class="num">1</td>'
        '<td class="num">0</td>' in high
    )
    assert high.endswith('<td class="num">0</td><td class="num">1</td>')
    ages = page.split("<h2>Wie lange offen</h2>", 1)[1].split("</section>", 1)[0]
    assert "unter 30 Tage</th>" in ages
    assert "über 90 Tage</th>" in ages
    assert "ohne Datum" not in ages
    cells = '<td class="num">{}</td><td class="num">{}</td><td class="num">{}</td>'
    assert cells.format(1, 0, 0) in ages.split('<th scope="row">Kritisch</th>', 1)[1][:120]
    assert cells.format(0, 0, 1) in ages.split('<th scope="row">Hoch</th>', 1)[1][:120]
    assert "<tfoot>" in ages
    assert "<strong>2</strong>" in ages.split("<tfoot>", 1)[1]
    overview = client.get("/reports/").text
    assert (
        'Unverändert offen <span class="muted">schon vor Monatsbeginn gesehen</span></dt>'
        '<dd class="report-value">1</dd>' in overview
    )
    total = page[page.index("<tfoot>") :].split("</tfoot>", 1)[0]
    assert f"<strong>{end + 250}</strong>" in total
    # Ranglisten: der heutige Stand, kritisch vor hoch.
    assert page.index("Framework veraltet") < page.index("Schwache Chiffren")
    assert 'href="/vulnerabilities/plugins/4711"' in page
    assert 'href="/vulnerabilities/hosts/1"' in page
    assert "Die beiden Ranglisten zeigen den heutigen Stand" in page
    year, week, _ = today.isocalendar()
    weekly = client.get("/reports/schwachstellen", params={"week": f"{year:04d}-W{week:02d}"}).text
    assert f'Schwachstellenbericht <span class="report-when">KW {week}/{year}</span>' in weekly
    assert f'href="/reports/?week={year:04d}-W{week:02d}"' in weekly


def test_reports_are_an_app_with_tile_and_bar_entry(client: TestClient) -> None:
    login(client)
    home = client.get("/").text
    # Kachel in der eigenen Gruppe, in der Leiste ein einzelner Eintrag statt eines Menüs.
    assert ">Auswertung</h2>" in home
    assert '<a class="tile" href="/reports/">' in home
    assert '<span class="tile-icon tone-reports"><svg class="app-icon"' in home
    bar = home[home.index('aria-label="Anwendungen"') : home.index('class="portal-user"')]
    assert '<a href="/reports/">Berichte</a>' in bar
    assert "Auswertung" not in bar
    more = home[home.index('aria-label="Weitere Bereiche"') :].split("</nav>", 1)[0]
    assert "Berichte" not in more
    page = client.get("/reports/").text
    assert '<a href="/reports/" aria-current="page">Berichte</a>' in page
    assert '<a class="brand tone-reports" href="/reports/"><svg class="app-icon"' in page
    assert client.get("/reports", follow_redirects=False).headers["location"] == "/reports/"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("/report", "/reports/"),
        ("/report?week=2026-W48", "/reports/?week=2026-W48"),
        ("/report/schwachstellen?month=2026-11", "/reports/schwachstellen?month=2026-11"),
        ("/report/tickets", "/reports/tickets"),
    ],
)
def test_old_addresses_lead_to_the_app(client: TestClient, old: str, new: str) -> None:
    """Lesezeichen und weitergegebene Adressen aus 3.27 bis 3.29; erst nach der Anmeldung."""
    before = client.get(old, follow_redirects=False)
    assert (before.status_code, before.headers["location"].split("?")[0]) == (303, "/login")
    login(client)
    answer = client.get(old, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (308, new)


def test_the_update_keeps_the_reports_for_everyone_who_had_them(tmp_path: Path) -> None:
    """Schema 53: Bis 3.29 sah jeder Angemeldete die Berichte."""
    database = Database(tmp_path / "alt.sqlite3")
    database.migrate()
    repository = Repository(database)
    repository.create_user("hat-apps", OTHER, ROLE_VIEWER, apps=["systems"])
    repository.create_user("hat-nichts", OTHER, ROLE_VIEWER, apps=[])
    # Nur Migration 53 noch einmal: Spätere Migrationen (seit 3.37.0 Schema 54 mit ALTER TABLE)
    # laufen nur einmal und scheiterten bei einem zweiten Durchlauf.
    from infraportal.db import _MIGRATIONS, _split_statements

    with database.transaction() as conn:
        conn.execute("DELETE FROM user_app_roles WHERE app = 'reports'")
        for statement in _split_statements(_MIGRATIONS[52]):
            conn.execute(statement)
    with database.connect() as conn:
        roles = {
            (row["username"], row["role"])
            for row in conn.execute(
                "SELECT u.username, r.role FROM user_app_roles r JOIN users u ON u.id = r.user_id"
                " WHERE r.app = 'reports'"
            )
        }
        noted = [
            row["target"]
            for row in conn.execute(
                "SELECT target FROM audit_log WHERE action = 'Rolle in Anwendung ändern'"
            )
        ]
    assert roles == {("hat-apps", "viewer")}
    assert len(noted) == 1
    assert noted[0].startswith("hat-apps: Berichte Nur-Lesen (Update auf 3.30.0")


def test_an_empty_portal_has_an_honest_report(tmp_path: Path) -> None:
    app = create_app(load_settings(base_env(tmp_path)), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as plain:
        login(plain)
        page = plain.get("/reports/").text
        assert "Das Wichtigste" not in page
        assert '<dd class="report-value">0</dd>' in page
        assert "Für diesen Zeitraum gibt es keine Messwerte der Verfügbarkeit." in page
        vuln = plain.get("/reports/schwachstellen").text
        assert "Für diesen Zeitraum gibt es keinen Stand der Schwachstellen." in vuln
        assert "Kein offener Fund der Stufen Kritisch oder Hoch." in vuln

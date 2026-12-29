"""Bestandszahlen der Berichte zum Stichtag (reports/stock.py, Tabelle ``report_daily``)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import (
    ADWATCH_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    SYSTEMS_APP,
    Settings,
    load_settings,
)
from infraportal.db import Database, utc_now
from infraportal.reports import overview, stock, summary
from infraportal.reports.period import Period, month_period
from infraportal.suggestions import SuggestionStore

from ..conftest import base_env, login, make_client
from .test_berichte import insert

TODAY = date(2026, 12, 15)
ALLOWED = {
    app: (app, f"/{app}/") for app in (SYSTEMS_APP, CERTIFICATES_APP, FIREWALL_APP, ADWATCH_APP)
}


def period(key: str) -> Period:
    found = month_period(key, TODAY)
    assert found is not None
    return found


NOVEMBER, DECEMBER = period("2026-11"), period("2026-12")


def server(conn: sqlite3.Connection, name: str, team: str, *results: str) -> int:
    """Ein Server mit System und je Ergebnis einer Regel samt Portprüfung."""
    system = insert(conn, "systems", name=name, fqdn=f"{name}.example.org")
    number = insert(conn, "servers", name=name, team=team, system_id=system)
    address = insert(
        conn, "server_addresses", server_id=number, position=0, ip_address=f"10.0.0.{number}"
    )
    for port, result in enumerate(results, start=443):
        rule = insert(
            conn,
            "firewall_rules",
            server_id=number,
            address_id=address,
            server_role="source",
            peer="192.0.2.1",
            protocol="tcp",
            ports=str(port),
            port_first=port,
        )
        insert(
            conn,
            "firewall_rule_checks",
            rule_id=rule,
            signature="x",
            result=result,
            checked_at="2026-11-01T00:00:00Z",
        )
    return system


def certificate(conn: sqlite3.Connection, name: str, team: str, not_after: str) -> None:
    insert(
        conn,
        "certificates",
        subject=name,
        team=team,
        not_after=not_after,
        fingerprint_sha256=name.ljust(64, "0"),
    )


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def fill(database: Database) -> dict[str, int]:
    with database.transaction() as conn:
        systems = {
            "app": server(conn, "app", "Betrieb", "closed", "open"),
            "web": server(conn, "web", "betrieb"),
            "db": server(conn, "db", "Basis", "error"),
            "frei": server(conn, "frei", ""),
        }
        certificate(conn, "alt", "Betrieb", "2026-11-20")
        certificate(conn, "bald", "Basis", "2026-12-20")
        certificate(conn, "gut", "", "2027-06-01")
        insert(conn, "adwatch_groups", domain="example.org", name="Gruppe", team="Basis")
    return systems


def test_a_past_period_keeps_its_numbers(database: Database) -> None:
    systems = fill(database)
    # Zwei Schreibweisen eines Teams zählen als eines.
    assert stock.record(database, date(2026, 11, 29), [(systems["app"], 50)]) == 2
    scores = [(systems["app"], 90), (systems["web"], 61), (systems["db"], 70), (4711, None)]
    stock.record(database, NOVEMBER.last, scores)
    with database.transaction() as conn:
        server(conn, "neu", "Betrieb", "closed", "closed")
        certificate(conn, "neu", "Betrieb", "2026-11-21")

    found = stock.at(database, NOVEMBER)
    assert (found.day, found.missing, found.label) == (date(2026, 11, 30), False, "am 30.11.2026")
    assert dict(found.values) == {
        stock.SYSTEMS: 4,
        stock.CERTIFICATES: 3,
        stock.CERTIFICATES_EXPIRED: 1,
        stock.CERTIFICATES_SOON: 1,
        stock.FIREWALL_RULES: 3,
        stock.CHECKS: 3,
        stock.CHECKS_CLOSED: 1,
        stock.CHECKS_FAILED: 1,
        stock.WATCHED_GROUPS: 1,
        stock.RATED: 3,
        stock.SCORES: 221,
        stock.GOOD: 1,
        stock.FAIR: 1,
        stock.WEAK: 1,
    }
    # Der laufende Zeitraum bleibt live, ohne Kennzeichnung.
    now = stock.at(database, DECEMBER)
    assert (now[stock.SYSTEMS], now[stock.CERTIFICATES_EXPIRED], now.label) == (5, 2, "")


def test_teams_and_restricted_readers(database: Database) -> None:
    systems = fill(database)
    stock.record(database, NOVEMBER.last, [(systems["app"], 90), (systems["db"], 71)])
    team = stock.at(database, NOVEMBER, "Betrieb")
    assert (team[stock.SYSTEMS], team[stock.CERTIFICATES], team[stock.CHECKS]) == (2, 1, 2)
    # Wer beide Teams sieht, bekommt ihre Summe, ohne den Server ohne Team.
    with teamscope.restricted(("Betrieb", "Basis")):
        both = stock.at(database, NOVEMBER)
        assert (both[stock.SYSTEMS], both[stock.CERTIFICATES], both[stock.RATED]) == (3, 2, 2)
        (day,) = stock.maturity_days(database, NOVEMBER)
        assert (day["value"], day["good"], day["fair"], day["weak"]) == (81, 1, 1, 0)
    with teamscope.restricted(("Basis",)):
        own = stock.at(database, NOVEMBER)
        assert (own[stock.SYSTEMS], own[stock.WATCHED_GROUPS]) == (1, 1)
        # Ein fremdes Team und die Zeile über alle bleiben verborgen.
        assert stock.at(database, NOVEMBER, "Betrieb")[stock.SYSTEMS] == 0
        with database.connect() as conn:
            teams = {row[0] for row in conn.execute("SELECT DISTINCT team FROM report_daily")}
        assert teams == {"Basis"}
    # Ein Team ohne Einträge: Der Stand ist bekannt und null, nicht „heute“.
    with teamscope.restricted(("Leer",)):
        empty = stock.at(database, NOVEMBER)
        assert (empty.missing, empty[stock.SYSTEMS]) == (False, 0)


def test_without_a_record_the_report_says_so(database: Database) -> None:
    fill(database)
    held = stock.at(database, NOVEMBER)
    assert (held.missing, held.label, held[stock.SYSTEMS]) == (True, "heute", 4)
    report = overview.build(database, NOVEMBER, ALLOWED)
    assert report.notes == (stock.MISSING_NOTE,)
    figures = {f.label: f for s in report.sections for f in s.figures}
    assert figures["Server im Portal"].note == "heute"
    assert overview.build(database, DECEMBER, ALLOWED).notes == ()
    areas = {a.app: a for a in summary.build(database, NOVEMBER, ALLOWED).areas}
    assert areas[CERTIFICATES_APP].sentences[-1].startswith("Gezählt am heutigen Bestand")
    assert areas[FIREWALL_APP].sentences[-1] == "Stand der letzten Prüfung, nicht des Zeitraums."

    stock.record(database, date(2026, 11, 28))
    report = overview.build(database, NOVEMBER, ALLOWED)
    assert report.notes == ()
    figures = {f.label: f for s in report.sections for f in s.figures}
    assert figures["Server im Portal"].note == "am 28.11.2026"
    assert figures["Laufen in den 30 Tagen danach ab"].value == "1"
    areas = {a.app: a for a in summary.build(database, NOVEMBER, ALLOWED).areas}
    assert areas[FIREWALL_APP].sentences[-1] == "Stand am 28.11.2026."


def test_maturity_of_a_team_in_the_summary(database: Database) -> None:
    systems = fill(database)
    stock.record(database, date(2026, 11, 1), [(systems["app"], 60), (systems["db"], 10)])
    stock.record(database, NOVEMBER.last, [(systems["app"], 92), (systems["db"], 10)])
    (area,) = summary.build(
        database, NOVEMBER, {SYSTEMS_APP: ALLOWED[SYSTEMS_APP]}, "Betrieb"
    ).areas
    assert (area.light, area.value) == (summary.OK, "92 %")
    assert area.sentences[-1] == "Das sind 32 Punkte höher als zu Monatsbeginn."


def test_a_capped_server_counts_as_fair(database: Database) -> None:
    systems = fill(database)
    scores = [(systems["app"], 95), (systems["db"], 95)]
    stock.record(database, NOVEMBER.last, scores, {systems["app"]})
    values = stock.at(database, NOVEMBER)
    assert (values[stock.GOOD], values[stock.FAIR], values[stock.WEAK]) == (1, 1, 0)
    # Der Durchschnitt bleibt beim Prozentwert.
    assert values[stock.SCORES] == 190


def test_the_second_run_replaces_the_day_and_old_days_go(database: Database) -> None:
    fill(database)
    stock.record(database, TODAY - timedelta(days=stock.KEEP_DAYS + 1))
    stock.record(database, TODAY - timedelta(days=stock.KEEP_DAYS))
    stock.record(database, TODAY)
    stock.record(database, TODAY)
    with database.connect() as conn:
        days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM report_daily ORDER BY day")]
    assert days == [(TODAY - timedelta(days=stock.KEEP_DAYS)).isoformat(), TODAY.isoformat()]


def test_the_record_follows_a_renamed_team(database: Database) -> None:
    fill(database)
    stock.record(database, NOVEMBER.last)
    names = SuggestionStore(database, (FIREWALL_APP,))
    names.rename("team", "Betrieb", "Plattform", apply_to_records=True)
    assert stock.at(database, NOVEMBER, "Plattform")[stock.SYSTEMS] == 2
    assert stock.at(database, NOVEMBER, "Betrieb")[stock.SYSTEMS] == 0
    # Zusammengelegt mit einem Team, das es schon gab: beide zählen zusammen.
    names.rename("team", "Plattform", "Basis", apply_to_records=True)
    assert stock.at(database, NOVEMBER, "Basis")[stock.SYSTEMS] == 3
    assert stock.at(database, NOVEMBER)[stock.SYSTEMS] == 4


def test_the_page_marks_todays_numbers(tmp_path: Path) -> None:
    settings: Settings = load_settings(base_env(tmp_path))
    client: TestClient
    with make_client(settings) as client:
        login(client)
        today = utc_now().astimezone(settings.display_timezone).date()
        key = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        page = client.get("/reports/", params={"month": key}).text
        assert stock.MISSING_NOTE in page
        assert 'Server im Portal <span class="muted">heute</span>' in page
        assert stock.MISSING_NOTE not in client.get("/reports/").text

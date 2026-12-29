"""Seit 4.7.0: Verläufe über alle Sachgebiete sehen Eingeschränkte nicht.

``vuln_daily``, ``vuln_changes`` und ``maturity_daily`` halten je Tag einen Stand für alle
Sachgebiete zusammen fest. Bis 4.6.0 sah ein auf Sachgebiete Eingeschränkter darin Summen über
fremde Sachgebiete: in den Berichten, der Management-Summary (Seite, PDF, Abo), der Übersicht
der Schwachstellen und beim Reifegrad. Jetzt sind die Tabellen für ihn leer (``teamscope``), und
an der Stelle des Verlaufs steht ein Hinweis. Was aus gefilterten Tabellen kommt, bleibt.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import REPORTS_APP, SYSTEMS_APP, VULNERABILITIES_APP, Settings
from infraportal.db import Database
from infraportal.notifications.report_abo import ReportAbo, ReportAboRunner
from infraportal.notifications.store import UserReceiverStore
from infraportal.reports import overview, summary, vuln
from infraportal.reports.period import month_period
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox

from ..conftest import login
from .test_berichte import OTHER, client, insert, settings, today_of  # noqa: F401 - Fixtures
from .test_management_summary import ALL, pdf_text

NOTE = teamscope.overall_note()
OVERALL = ("vuln_daily", "vuln_changes", "maturity_daily")


def own_server(settings: Settings) -> Database:  # noqa: F811
    """Der Server der Fixture gehört dem Sachgebiet SG-A; daneben ein fremder mit einem Fund."""
    database = Database(settings.database_path)
    with database.transaction() as conn:
        insert(conn, "servers", name="web01.firma.example", team="SG-A", system_id=1)
        other = insert(conn, "systems", name="db01", fqdn="db01.firma.example")
        insert(conn, "servers", name="db01.firma.example", team="SG-B", system_id=other)
        host = insert(conn, "vuln_hosts", key="h2", name="db01", ip="10.0.0.2", system_id=other)
        insert(
            conn,
            "vuln_findings",
            host_id=host,
            plugin_id=4711,
            severity=4,
            state="open",
            first_seen="2026-01-01",
        )
        # Die Seiten der Anwendungen lesen Zeitstempel; die Fixture der Berichte braucht keine.
        conn.execute(
            "UPDATE systems SET first_report_at = '2026-01-01T00:00:00Z',"
            " last_report_at = '2026-01-01T00:00:00Z'"
        )
        for column in ("first_seen", "fixed_at"):
            conn.execute(
                f"UPDATE vuln_findings SET {column} = {column} || 'T00:00:00Z'"  # noqa: S608
                f" WHERE length({column}) = 10"
            )
    return database


def period_of(settings: Settings):  # noqa: F811
    today = today_of(settings)
    period = month_period(today.strftime("%Y-%m"), today)
    assert period is not None
    return period


def figures(report: overview.Overview, app: str) -> dict[str, str]:
    """Zahlen einer Anwendung, ob sie oben als Kennzahl oder unten als Abschnitt steht."""
    (found,) = [item for item in (*report.highlights, *report.sections) if item.app == app]
    return {figure.label: figure.value for figure in found.figures}


def test_the_tables_are_empty_for_restricted_connections(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    database = own_server(settings)
    with database.connect() as conn:
        for table in OVERALL:
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0, table  # noqa: S608
    with teamscope.restricted(("SG-A",)):
        assert teamscope.overall_hidden()
        with database.connect() as conn:
            for table in OVERALL:
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table  # noqa: S608
        # Abrufe und der Zeitplan schreiben weiter, auch von einem Eingeschränkten angestoßen.
        with teamscope.unrestricted(), database.transaction() as conn:
            conn.execute("UPDATE maturity_daily SET rated = rated")
    assert not teamscope.overall_hidden()


def test_management_summary_drops_the_histories(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    database = own_server(settings)
    period = period_of(settings)
    free = summary.build(database, period, ALL)
    areas = {area.app: area for area in free.areas}
    assert SYSTEMS_APP in areas
    assert areas[VULNERABILITIES_APP].value == "3"  # beide Server
    if today_of(settings).day > 1:
        assert areas[VULNERABILITIES_APP].trend is not None
    assert not any(NOTE in note for note in free.notes)

    with teamscope.restricted(("SG-A",)):
        found = summary.build(database, period, ALL)
    areas = {area.app: area for area in found.areas}
    # Der Reifegrad über alle fehlt; je Sachgebiet ist hier noch keiner festgehalten.
    assert areas[SYSTEMS_APP].light == summary.NONE
    assert areas[SYSTEMS_APP].value == ""
    vulns = areas[VULNERABILITIES_APP]
    assert vulns.value == "2"  # der heutige Stand der eigenen Server bleibt
    assert vulns.trend is None
    assert not any("Tagesstand" in sentence for sentence in vulns.sentences)
    assert found.notes == (f"Schwachstellen ohne Trend: {NOTE}",)


def test_overview_report_drops_the_histories(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    database = own_server(settings)
    period = period_of(settings)
    free = overview.build(database, period, ALL)
    assert {"Reifegrad", "Schwachstellen"} <= {h.title for h in free.highlights}
    assert "Neu / geschlossen" in figures(free, VULNERABILITIES_APP)
    assert "Server im Portal" in figures(free, SYSTEMS_APP)

    with teamscope.restricted(("SG-A",)):
        found = overview.build(database, period, ALL)
    assert not {"Reifegrad", "Schwachstellen"} & {h.title for h in found.highlights}
    vulns = figures(found, VULNERABILITIES_APP)
    assert "Neu / geschlossen" not in vulns
    assert not any(label.startswith("Kritisch und hoch") for label in vulns)
    assert vulns["Unverändert offen"] == "1"  # aus den Funden des eigenen Servers
    systems = figures(found, SYSTEMS_APP)
    assert systems["Server im Portal"] == "1"
    assert not any(label.startswith("Reifegrad") for label in systems)
    notes = {s.app: s.note for s in found.sections}
    assert notes[SYSTEMS_APP] == "Für diesen Zeitraum ist kein Reifegrad festgehalten."
    assert notes[VULNERABILITIES_APP] == f"Stand und Verlauf im Zeitraum: {NOTE}"


def test_vulnerability_report_drops_the_histories(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    database = own_server(settings)
    period = period_of(settings)
    free = vuln.build(database, period)
    assert free.days > 0
    assert not free.history_hidden
    assert free.total.new > 0
    assert free.total.start is not None

    with teamscope.restricted(("SG-A",)):
        found = vuln.build(database, period)
    assert found.history_hidden
    assert (found.days, found.series) == (0, [])
    total = found.total
    assert (total.start, total.end, total.new, total.closed) == (None, None, 0, 0)
    # Aus den Funden selbst, gefiltert: je einer neu gesehen, behoben und schon vorher offen.
    assert (total.found, total.fixed, total.unchanged) == (1, 1, 1)
    assert [host["name"] for host in found.hosts] == ["web01"]


def as_viewer(client: TestClient, settings: Settings, teams: tuple[str, ...] | None) -> None:  # noqa: F811
    users = Repository(Database(settings.database_path))
    users.create_user("liest", OTHER, ROLE_VIEWER)
    users.set_teams("liest", teams, restricted=True)
    assert login(client, "liest", OTHER).status_code == 303


PAGES = (
    "/reports/",
    "/reports/schwachstellen",
    "/reports/zusammenfassung",
    "/vulnerabilities/",
    "/systems/reifegrad",
)


def test_pages_show_the_note_to_restricted_users(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    own_server(settings)
    as_viewer(client, settings, ("SG-A",))
    for path in PAGES:
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert NOTE in answer.text, path
    report = client.get("/reports/schwachstellen").text
    assert "Verlauf im Zeitraum" not in report
    assert '<th scope="col" class="num">Beginn</th>' not in report
    assert '<th scope="col" class="num">geschlossen</th>' not in report
    assert '<th scope="col" class="num">erstmals gesehen</th>' in report
    assert "db01" not in report
    assert "Durchschnittlicher Reifegrad je Tag" not in client.get("/systems/reifegrad").text
    assert "Offene Funde je Tag" not in client.get("/vulnerabilities/").text
    document = client.get("/reports/zusammenfassung.pdf")
    assert document.status_code == 200
    content = pdf_text(document.content)
    assert b"Schwachstellen ohne Trend" in content
    assert b"Reifegrad: Keine Daten" in content
    assert b"Reifegrad: Handeln" not in content
    assert b"Reifegrad: Beobachten" not in content
    assert "Reifegrad: In Ordnung ·".encode("cp1252") not in content


def test_pages_are_unchanged_for_unrestricted_users(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    own_server(settings)
    as_viewer(client, settings, None)
    for path in PAGES:
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert NOTE not in answer.text, path
    report = client.get("/reports/schwachstellen").text
    assert '<th scope="col" class="num">Beginn</th>' in report
    assert '<th scope="col" class="num">geschlossen</th>' in report
    assert "Durchschnittlicher Reifegrad je Tag" in client.get("/systems/reifegrad").text
    assert "Offene Funde je Tag" in client.get("/vulnerabilities/").text
    assert "Reifegrad" in client.get("/reports/").text
    # Zugehörigkeit ohne Einschränkung: wie bisher.
    Repository(Database(settings.database_path)).set_teams("liest", ("SG-A",), restricted=False)
    assert NOTE not in client.get("/reports/schwachstellen").text


def test_the_subscription_of_a_restricted_owner_drops_them_too(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    tmp_path,
) -> None:
    database = own_server(settings)
    users = Repository(database)
    users.create_user("anna", OTHER, ROLE_VIEWER)
    receivers = UserReceiverStore(database, lambda: SecretBox(tmp_path / "abo.key"))
    runner = ReportAboRunner(database, settings, user_receivers=receivers)
    with database.connect() as conn:
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    abo = ReportAbo(1, anna, 1, "month", "", True, "", None, False, "")
    period = period_of(settings)

    def built():
        owner = runner.owner(anna)
        assert owner is not None
        assert REPORTS_APP not in owner.allowed
        found = runner.content(abo, owner, period)
        assert isinstance(found, summary.Summary)
        return found

    def light_of_maturity(found: summary.Summary) -> str:
        return {area.app: area.light for area in found.areas}[SYSTEMS_APP]

    assert light_of_maturity(built()) != summary.NONE
    users.set_teams("anna", ("SG-A",), restricted=True)
    found = built()
    assert light_of_maturity(found) == summary.NONE
    assert found.notes[-1] == f"Schwachstellen ohne Trend: {NOTE}"


# --- Protokolle, deren Zahlen über alle Sachgebiete zählen -------------------------------------


def run_log(settings: Settings) -> None:  # noqa: F811
    """Ein gelungener und ein gescheiterter Abruf, dazu ein Bericht eines SAP-Skripts."""
    with Database(settings.database_path).transaction() as conn:
        insert(
            conn,
            "vuln_runs",
            started_at="2026-01-02T06:00:00Z",
            finished_at="2026-01-02T06:01:00Z",
            ok=1,
            open_rows=4711047,
            fixed_rows=8150815,
            message="4711047 offene, 8150815 behobene Funde",
        )
        insert(
            conn,
            "vuln_runs",
            started_at="2026-01-03T06:00:00Z",
            finished_at="2026-01-03T06:00:05Z",
            ok=0,
            message="nicht erreichbar (TimeoutError)",
        )
        insert(
            conn,
            "sap_reports",
            received_at="2026-01-02T06:00:00Z",
            collector="sammler01.firma.example",
            script_version="7",
            databases=4711047,
            unreachable=8150815,
            query_errors=4242042,
        )


def restricted_reader(settings: Settings) -> None:  # noqa: F811
    users = Repository(Database(settings.database_path))
    users.create_user("eng", OTHER, ROLE_VIEWER)
    users.set_teams("eng", ("SG-A",), restricted=True)


def test_run_logs_hide_totals_from_restricted_users(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    """Bis 4.11.0 standen in „Abrufe“ und in den SAP-Berichten Zahlen aller Sachgebiete."""
    own_server(settings)
    run_log(settings)
    restricted_reader(settings)
    login(client)
    runs = client.get("/vulnerabilities/runs").text
    assert "4711047" in runs
    assert "8150815" in runs
    assert teamscope.totals_note() not in runs
    reports = client.get("/sap/reports").text
    assert "4711047" in reports
    assert "4242042" in reports
    assert teamscope.totals_note() not in reports

    client.cookies.clear()
    assert login(client, "eng", OTHER).status_code == 303
    runs = client.get("/vulnerabilities/runs").text
    assert teamscope.totals_note() in runs
    assert "4711047" not in runs
    assert "8150815" not in runs
    assert "<th" in runs
    assert "Offen</th>" not in runs
    assert "Behoben</th>" not in runs
    # Ob ein Abruf gelang und warum er scheiterte, betrifft jeden.
    assert "in Ordnung" in runs
    assert "gescheitert" in runs
    assert "nicht erreichbar (TimeoutError)" in runs
    reports = client.get("/sap/reports").text
    assert teamscope.totals_note() in reports
    for number in ("4711047", "8150815", "4242042"):
        assert number not in reports, number
    assert "Datenbanken</th>" not in reports
    assert "sammler01.firma.example" in reports
    assert "Version 7" in reports

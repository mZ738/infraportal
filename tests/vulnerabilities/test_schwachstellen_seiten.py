"""Seit 3.5.0: Seiten der Anwendung „Schwachstellen“ - Listen, Filter, Rechte, Abruf."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.integrations.prometheus.exposition import render
from infraportal.monitoring import metrics
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.vulnerabilities.client import SOURCE_FIXED, SOURCE_OPEN, parse_row
from infraportal.vulnerabilities.repository import (
    STATE_FIXED,
    STATE_OPEN,
    VulnerabilityRepository,
)
from infraportal.vulnerabilities.sync import VulnerabilitySync

from ..conftest import base_env, csrf_from, load_settings_api, login, make_client
from .test_schwachstellen_kern import BS, NOW, SETTINGS, _system, row, transport

OTHER = "Ein-anderes-Passwort-2026!"
PAGES = (
    "/vulnerabilities/",
    "/vulnerabilities/findings",
    "/vulnerabilities/findings?tab=auto",
    "/vulnerabilities/findings?tab=fixed",
    "/vulnerabilities/hosts",
    "/vulnerabilities/plugins",
    "/vulnerabilities/runs",
)


def fill(settings) -> VulnerabilityRepository:
    """Drei offene Funde (einer davon automatisch behoben) und ein behobener."""
    database = Database(settings.database_path)
    database.migrate()
    repository = VulnerabilityRepository(database)
    open_rows = [
        parse_row(row(plugin=1001, pluginName="Apache Tomcat 10 veraltet")),
        parse_row(
            row(
                plugin=1002,
                host="db01.firma.example",
                ip="192.0.2.20",
                netbiosName="FIRMA" + BS + "DB01",
                pluginName="KB5040000: Sicherheitsupdate",
                family={"id": "10", "name": "Windows : Microsoft Bulletins", "type": "active"},
                severity={"id": "4", "name": "Critical", "description": ""},
                exploitAvailable="Yes",
            )
        ),
        parse_row(
            row(
                plugin=1003,
                host="db01.firma.example",
                ip="192.0.2.20",
                netbiosName="FIRMA" + BS + "DB01",
                pluginName="OpenSSL veraltet",
                severity={"id": "2", "name": "Medium", "description": ""},
                pluginText="<plugin_output>Path : /opt/app/lib/libssl.so</plugin_output>",
            )
        ),
    ]
    fixed_rows = [parse_row(row(plugin=1004, pluginName="Behobene Sache"))]
    repository.store(open_rows, fixed_rows, SETTINGS, now=NOW)
    return repository


def as_admin(client: TestClient) -> str:
    assert login(client).status_code == 303
    return csrf_from(client.get("/account").text)


def as_user(client: TestClient, settings, name: str, role: str) -> str:
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user(name, OTHER, role, apps=["vulnerabilities"])
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def test_pages_need_a_session(client: TestClient) -> None:
    for path in PAGES:
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code in (303, 307), path
        assert "/login" in answer.headers["location"], path


def test_pages_render_without_data(client: TestClient) -> None:
    as_admin(client)
    for path in PAGES:
        answer = client.get(path)
        assert answer.status_code == 200, path
    assert "nicht eingerichtet" in client.get("/vulnerabilities/").text
    assert client.get("/vulnerabilities/hosts/1").status_code == 404
    assert client.get("/vulnerabilities/plugins/1").status_code == 404
    assert client.get("/vulnerabilities/hosts/99999999999999999999999").status_code == 404


def test_overview_counts_each_finding(client: TestClient, settings) -> None:
    fill(settings)
    as_admin(client)
    page = client.get("/vulnerabilities/").text
    assert "(3 offen auf 2 Servern)" in page
    assert 'findings?tab=manual&amp;severity=3">1</a>' in page
    assert 'findings?tab=auto&amp;severity=4">1</a>' in page
    assert "1 behobene Funde" in page


def test_findings_tabs_split_manual_automatic_and_fixed(client: TestClient, settings) -> None:
    fill(settings)
    as_admin(client)
    manual = client.get("/vulnerabilities/findings").text
    assert "Apache Tomcat 10 veraltet" in manual
    assert "OpenSSL veraltet" in manual
    assert "KB5040000" not in manual
    automatic = client.get("/vulnerabilities/findings?tab=auto").text
    assert "KB5040000" in automatic
    assert "Apache Tomcat" not in automatic
    assert ">Exploit<" in automatic
    fixed = client.get("/vulnerabilities/findings?tab=fixed").text
    assert "Behobene Sache" in fixed
    assert "Apache Tomcat" not in fixed
    # Ein unbekannter Reiter fällt auf die Vorgabe zurück, statt zu scheitern.
    assert "Apache Tomcat" in client.get("/vulnerabilities/findings?tab=x&page=abc").text


def test_findings_filter_by_severity_path_and_exploit(client: TestClient, settings) -> None:
    fill(settings)
    as_admin(client)
    medium = client.get("/vulnerabilities/findings?severity=2").text
    assert "OpenSSL veraltet" in medium
    assert "Apache Tomcat" not in medium
    by_path = client.get("/vulnerabilities/findings?q=/opt/app/lib").text
    assert "OpenSSL veraltet" in by_path
    assert "Apache Tomcat" not in by_path
    by_host = client.get("/vulnerabilities/findings?q=web01").text
    assert "Apache Tomcat" in by_host
    assert "OpenSSL" not in by_host
    assert "Keine Funde" in client.get("/vulnerabilities/findings?exploit=1").text
    assert "KB5040000" in client.get("/vulnerabilities/findings?tab=auto&exploit=1").text
    # Platzhalter der Suche sind Text, keine Muster.
    assert "Keine Funde" in client.get("/vulnerabilities/findings?q=%25").text


def test_findings_export_follows_the_filters(client: TestClient, settings) -> None:
    fill(settings)
    as_admin(client)
    answer = client.get("/vulnerabilities/findings.csv?tab=auto")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/csv")
    assert "KB5040000" in answer.text
    assert "automatisch" in answer.text
    assert "Apache Tomcat" not in answer.text


def test_host_and_plugin_pages_show_output_and_links(client: TestClient, settings) -> None:
    repository = fill(settings)
    as_admin(client)
    hosts = {item.name: item for item in repository.hosts()}
    listing = client.get("/vulnerabilities/hosts").text
    assert "db01" in listing
    assert "web01" in listing
    only = client.get("/vulnerabilities/hosts?q=db01").text
    assert "web01" not in only
    host = next(item for name, item in hosts.items() if name.startswith("db01"))
    page = client.get(f"/vulnerabilities/hosts/{host.id}").text
    assert "(2 offen)" in page
    assert "/opt/app/lib/libssl.so" in page
    assert "nicht im Portal" in page
    plugins = client.get("/vulnerabilities/plugins?q=tomcat").text
    assert "Apache Tomcat 10 veraltet" in plugins
    assert "OpenSSL" not in plugins
    plugin = client.get("/vulnerabilities/plugins/1001").text
    assert "manuelle Behebung" in plugin
    assert "web01" in plugin
    assert "automatische Behebung" in client.get("/vulnerabilities/plugins/1002").text


def test_plugin_output_is_escaped(client: TestClient, settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    VulnerabilityRepository(database).store(
        [parse_row(row(pluginText="<plugin_output><script>alert(1)</script></plugin_output>"))],
        [],
        SETTINGS,
        now=NOW,
    )
    as_admin(client)
    page = client.get("/vulnerabilities/plugins/1001").text
    assert "<script>alert(1)" not in page
    assert "&lt;script&gt;alert(1)" in page


def test_read_only_users_read_but_start_nothing(client: TestClient, settings) -> None:
    fill(settings)
    token = as_user(client, settings, "liest", ROLE_VIEWER)
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    assert "Jetzt abrufen" not in client.get("/vulnerabilities/runs").text
    for path in ("/vulnerabilities/runs/start", "/vulnerabilities/runs/check"):
        assert client.post(path, data={"csrf_token": token}).status_code == 403, path


def test_start_and_check_need_the_token_and_a_setup(client: TestClient, settings) -> None:
    token = as_user(client, settings, "schreibt", ROLE_USER)
    assert client.post("/vulnerabilities/runs/start", data={}).status_code == 403
    answer = client.post(
        "/vulnerabilities/runs/start", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    assert answer.headers["location"].endswith("msg=run_off")
    check = client.post("/vulnerabilities/runs/check", data={"csrf_token": token})
    assert check.status_code == 200
    assert "nicht vollständig eingetragen" in check.text


def test_check_and_run_with_a_security_center(client: TestClient, settings) -> None:
    token = as_admin(client)
    app = client.app.state.vulnerabilities
    database = Database(settings.database_path)
    pages = {SOURCE_OPEN: [row(plugin=1001), row(plugin=1002)], SOURCE_FIXED: [row(plugin=1003)]}
    sync = VulnerabilitySync(database, replace(SETTINGS), transport=transport(pages))
    app.state.sync = sync
    assert sync.run() == (True, "2 offene, 1 behobene Funde")
    runs = client.get("/vulnerabilities/runs").text
    assert "2 offene, 1 behobene Funde" in runs
    assert "in Ordnung" in runs
    assert "täglich um 06:00 Uhr" in runs
    # Die Seite nennt den Termin nur, wenn der Abruf in der Verwaltung eingerichtet ist.
    assert "Nächster Abruf:" not in runs
    assert "(2 offen auf 1 Server)" in client.get("/vulnerabilities/").text
    assert token


def test_external_flag_on_the_server_filters_and_links(client: TestClient, settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    system_id = _system(database)
    fill(settings)
    token = as_admin(client)
    page = client.get(f"/systems/systems/{system_id}").text
    assert "Extern erreichbar" in page
    # Die Zeile der Übersicht öffnet den Reiter; der Weg in die Anwendung steht dort.
    assert '<a href="#schwachstellen">1 offen</a>' in page
    assert "/vulnerabilities/hosts/" in page
    assert "Extern erreichbar (" not in client.get("/systems/").text
    assert "Keine Funde" in client.get("/vulnerabilities/findings?external=1").text
    before = VulnerabilityRepository(database).findings(SETTINGS, text="web01")[0].due

    path = f"/systems/systems/{system_id}/external"
    assert client.post(path, data={"external": "1"}).status_code == 403
    assert client.post(path, data={"external": "x", "csrf_token": token}).status_code == 400
    answer = client.post(path, data={"external": "1", "csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"].endswith("msg=external")

    assert "Extern erreichbar (1)" in client.get("/systems/").text
    listed = client.get("/systems/?status=external").text
    assert "web01.firma.example" in listed
    found = client.get("/vulnerabilities/findings?external=1").text
    assert "Apache Tomcat 10 veraltet" in found
    assert ">extern<" in found
    after = VulnerabilityRepository(database).findings(SETTINGS, text="web01")[0].due
    assert before is not None
    assert after is not None
    assert after < before


def test_read_only_users_cannot_set_the_external_flag(client: TestClient, settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    system_id = _system(database)
    Repository(database).create_user("liest", OTHER, ROLE_VIEWER, apps=["systems"])
    assert login(client, "liest", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get(f"/systems/systems/{system_id}").text
    assert "Extern erreichbar" in page
    assert f"/systems/{system_id}/external" not in page
    # Ohne die Anwendung „Schwachstellen“ kein Querverweis dorthin.
    assert "/vulnerabilities/" not in page
    answer = client.post(
        f"/systems/systems/{system_id}/external", data={"external": "1", "csrf_token": token}
    )
    assert answer.status_code == 403


# --- API ----------------------------------------------------------------------------------------

READ_TOKEN = "r" * 40
READ_AUTH = {"Authorization": f"Bearer {READ_TOKEN}"}


def test_api_lists_findings_and_hosts(tmp_path) -> None:
    settings = load_settings_api({**base_env(tmp_path), "API_READ_TOKEN": READ_TOKEN})
    fill(settings)
    with make_client(settings) as client:
        assert client.get("/api/v1/vulnerabilities/findings").status_code == 401
        findings = client.get("/api/v1/vulnerabilities/findings", headers=READ_AUTH).json()
        assert len(findings) == 3
        assert {item["state"] for item in findings} == {"open"}
        automatic = client.get(
            "/api/v1/vulnerabilities/findings?remediation=automatic", headers=READ_AUTH
        ).json()
        assert [item["plugin_id"] for item in automatic] == [1002]
        assert automatic[0]["severity"] == "critical"
        assert automatic[0]["exploit"] is True
        assert automatic[0]["due"] is not None
        fixed = client.get("/api/v1/vulnerabilities/findings?state=fixed", headers=READ_AUTH).json()
        assert [item["plugin_id"] for item in fixed] == [1004]
        by_path = client.get(
            "/api/v1/vulnerabilities/findings?q=/opt/app/lib", headers=READ_AUTH
        ).json()
        assert [item["plugin_id"] for item in by_path] == [1003]
        wrong = client.get("/api/v1/vulnerabilities/findings?severity=x", headers=READ_AUTH)
        assert wrong.status_code == 422
        hosts = client.get("/api/v1/vulnerabilities/hosts", headers=READ_AUTH).json()
        assert sorted(item["open"] for item in hosts) == [1, 2]
        assert all(item["system_id"] is None for item in hosts)
        # Die Ausgabe der Plugins bleibt in der Oberfläche; die API gibt sie nicht heraus.
        assert "libssl" not in str(findings)


# --- Messwerte (seit 3.6.0) ---------------------------------------------------------------------


def _rows(settings, limit: int = 2000) -> metrics.VulnerabilityRows:
    repository = fill(settings)
    return metrics.VulnerabilityRows(
        open=repository.findings(SETTINGS, state=STATE_OPEN),
        fixed=repository.findings(SETTINGS, state=STATE_FIXED),
        last_success=NOW,
        limit=limit,
    )


def test_metrics_count_each_finding_per_server(settings) -> None:
    text = render(metrics.vulnerability_families(_rows(settings), NOW))
    count = "portal_system_vulnerabilities{"
    assert (
        f'{count}remediation="manual",server="web01.firma.example",server_id="",severity="high"}} 1'
        in text
    )
    assert (
        f'{count}remediation="auto",server="db01.firma.example",server_id="",'
        'severity="critical"} 1' in text
    )
    assert 'portal_vulnerabilities_fixed{remediation="manual",severity="high"} 1' in text
    assert f"portal_vulnerabilities_last_success_timestamp_seconds {int(NOW.timestamp())}" in text
    assert 'portal_vulnerabilities_listed{state="open"} 3' in text
    assert 'portal_vulnerabilities_listed{state="fixed"} 1' in text
    # Am Stichtag ist nur der kritische Fund mit Exploit überfällig (Frist 4 Tage), später alle.
    assert text.count("portal_system_vulnerabilities_overdue{") == 1
    later = render(metrics.vulnerability_families(_rows(settings), NOW + timedelta(days=120)))
    assert later.count("portal_system_vulnerabilities_overdue{") == 3


def test_metrics_list_single_findings_up_to_the_limit(settings) -> None:
    text = render(metrics.vulnerability_families(_rows(settings), NOW))
    due = [line for line in text.splitlines() if line.startswith("portal_vulnerability_due_")]
    assert len(due) == 3
    critical = next(line for line in due if 'plugin_id="1002"' in line)
    assert 'exploit="1"' in critical
    assert 'remediation="auto"' in critical
    assert 'first_seen="2026-11-14"' in critical
    # Kritisch mit Exploit: 7 Tage halbiert, aufgerundet 4 Tage nach der ersten Sichtung.
    first = datetime(2026, 11, 14, 10, 0, tzinfo=UTC)
    assert critical.endswith(f" {int((first + timedelta(days=4)).timestamp())}")
    assert "portal_vulnerability_fixed_timestamp_seconds{" in text
    # Die Grenze lässt die dringendsten stehen; die Zählung bleibt vollständig.
    capped = render(metrics.vulnerability_families(_rows(settings, limit=1), NOW))
    due = [line for line in capped.splitlines() if line.startswith("portal_vulnerability_due_")]
    assert len(due) == 1
    assert 'severity="critical"' in due[0]
    assert capped.count("portal_system_vulnerabilities{") == 3
    off = render(metrics.vulnerability_families(_rows(settings, limit=0), NOW))
    assert "portal_vulnerability_due_timestamp_seconds{" not in off
    assert 'portal_vulnerabilities_listed{state="open"} 0' in off


def test_metrics_are_part_of_the_scrape_only_with_the_app() -> None:
    assert "portal_system_vulnerabilities" not in metrics.collect(metrics.MetricSources(), NOW)
    empty = metrics.VulnerabilityRows(open=[], fixed=[], last_success=None, limit=10)
    text = metrics.collect(metrics.MetricSources(vulnerabilities=lambda: empty), NOW)
    assert "# TYPE portal_system_vulnerabilities gauge" in text
    lines = text.splitlines()
    assert not [x for x in lines if x.startswith("portal_vulnerabilities_last_success")]


# --- Neu, geschlossen, unverändert je Tag (seit 3.7.0) ------------------------------------------


def test_changes_count_new_and_closed_findings_per_day(settings) -> None:
    repository = fill(settings)
    day = NOW.date().isoformat()
    # Der erste Abruf ist der Ausgangsstand: nichts gilt als neu.
    assert repository.changes(3650)[day] == {1: (0, 0), 2: (0, 0), 3: (0, 0), 4: (0, 0)}
    kept = parse_row(row(plugin=1001, pluginName="Apache Tomcat 10 veraltet"))
    added = parse_row(
        row(
            plugin=1010,
            pluginName="Neuer Fund",
            severity={"id": "4", "name": "", "description": ""},
        )
    )
    repository.store([kept, added], [], SETTINGS, now=NOW)
    # 1002 (kritisch) und 1003 (mittel) fehlen jetzt, 1010 (kritisch) ist dazugekommen.
    assert repository.changes(3650)[day] == {1: (0, 0), 2: (0, 1), 3: (0, 0), 4: (1, 1)}
    # Ein zweiter Abruf am selben Tag ohne Änderung zählt nichts dazu.
    repository.store([kept, added], [], SETTINGS, now=NOW)
    assert repository.changes(3650)[day][4] == (1, 1)
    later = NOW + timedelta(days=1)
    repository.store([kept], [], SETTINGS, now=later)
    assert repository.changes(3650)[later.date().isoformat()][4] == (0, 1)


def test_metrics_report_new_closed_and_unchanged_for_today(settings) -> None:
    rows = _rows(settings)
    rows = replace(rows, changes={4: (1, 2), 3: (0, 1)})
    text = render(metrics.vulnerability_families(rows, NOW))
    today = "portal_vulnerabilities_today{"
    assert f'{today}change="new",severity="critical"}} 1' in text
    assert f'{today}change="closed",severity="critical"}} 2' in text
    # Ein kritischer Fund ist offen und gilt heute als neu: unverändert 0.
    assert f'{today}change="unchanged",severity="critical"}} 0' in text
    assert f'{today}change="unchanged",severity="high"}} 1' in text
    assert f'{today}change="closed",severity="high"}} 1' in text
    assert f'{today}change="new",severity="low"}} 0' in text


def test_overview_shows_new_and_closed_per_day(client: TestClient, settings) -> None:
    # Mit dem heutigen Datum: Die Übersicht zeigt nur die letzten 30 Tage.
    today = datetime.now(UTC)
    database = Database(settings.database_path)
    database.migrate()
    repository = VulnerabilityRepository(database)
    both = [parse_row(row(plugin=1001)), parse_row(row(plugin=1002))]
    repository.store(both, [], SETTINGS, now=today)
    repository.store([both[0], parse_row(row(plugin=1003))], [], SETTINGS, now=today)
    as_admin(client)
    page = client.get("/vulnerabilities/").text
    assert '<td class="num" data-label="Neu">1</td>' in page
    assert '<td class="num" data-label="Geschlossen">1</td>' in page


# --- Alarm: Abruf gelingt seit Tagen nicht (seit 3.8.0) -----------------------------------------


def test_fetch_age_is_reported_only_for_a_configured_fetch(settings) -> None:
    rows = _rows(settings)
    text = render(metrics.vulnerability_families(rows, NOW))
    assert not [x for x in text.splitlines() if x.startswith("portal_vulnerabilities_fetch_age")]
    since = NOW - timedelta(days=3, hours=1)
    text = render(metrics.vulnerability_families(replace(rows, fetch_since=since), NOW))
    assert f"portal_vulnerabilities_fetch_age_seconds {3 * 86400 + 3600}" in text


def test_rule_for_a_failing_fetch_follows_the_setting(tmp_path) -> None:
    from infraportal.monitoring.config import MonitoringSettings
    from infraportal.monitoring.rules import RuleInputs, rule_file

    def groups(days: int) -> dict:
        inputs = RuleInputs(
            MonitoringSettings(),
            "https://portal.example.test",
            30,
            False,
            False,
            False,
            vulnerability_fetch_days=days,
        )
        return {group["name"]: group["rules"] for group in rule_file(inputs)["groups"]}

    assert "portal-schwachstellen" not in groups(0)
    rule = groups(2)["portal-schwachstellen"][0]
    assert rule["alert"] == "SchwachstellenAbrufScheitert"
    assert rule["expr"] == "portal_vulnerabilities_fetch_age_seconds > 172800"
    assert rule["labels"] == {"source": "portal", "severity": "warning", "bereich": "sicherheit"}
    assert "mehr als 2 Tagen" in rule["annotations"]["summary"]
    assert rule["annotations"]["url"] == "https://portal.example.test/vulnerabilities/runs"
    assert "mehr als 1 Tag " in groups(1)["portal-schwachstellen"][0]["annotations"]["summary"]


def test_first_run_is_the_start_of_the_oldest_run(settings) -> None:
    repository = fill(settings)
    assert repository.first_run() is None
    repository.record_run(NOW - timedelta(days=5), ok=False, message="Fehler")
    repository.record_run(NOW, ok=False, message="Fehler")
    assert repository.first_run() == NOW - timedelta(days=5)
    assert repository.last_success() is None

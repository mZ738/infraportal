"""Seit 3.5.0: Kern der Anwendung „Schwachstellen“ - Abruf, Regeln, Speicher, Zuordnung."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.vulnerabilities import rules
from infraportal.vulnerabilities import sync as sync_module
from infraportal.vulnerabilities.client import (
    PAGE_SIZE,
    SOURCE_FIXED,
    SOURCE_OPEN,
    SecurityCenterClient,
    SecurityCenterError,
    parse_row,
)
from infraportal.vulnerabilities.config import (
    VulnerabilitySettings,
    load_vulnerability_settings,
)
from infraportal.vulnerabilities.repository import (
    MATCH_AMBIGUOUS,
    MATCH_FQDN,
    MATCH_IP,
    MATCH_NONE,
    MATCH_SHORT,
    STATE_FIXED,
    STATE_OPEN,
    SystemIndex,
    VulnerabilityRepository,
)
from infraportal.vulnerabilities.sync import VulnerabilitySync

NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
BS = chr(92)
SETTINGS = VulnerabilitySettings(
    url="https://sc.example.test", access_key="a" * 32, secret_key="s" * 32
)


def row(plugin: int = 1001, host: str = "web01.firma.example", **changes: object) -> dict:
    """Eine Zeile, wie die Doku des Herstellers sie für „vulndetails“ zeigt."""
    data: dict = {
        "pluginID": str(plugin),
        "pluginName": f"Beispiel-Schwachstelle {plugin}",
        "family": {"id": "20", "name": "Windows", "type": "active"},
        "severity": {"id": "3", "name": "High", "description": "High Severity"},
        "ip": "192.0.2.10",
        "dnsName": host,
        "netbiosName": "FIRMA" + BS + "WEB01",
        "hostUUID": "",
        "operatingSystem": "Microsoft Windows Server 2022 Standard",
        "repository": {"id": "1", "name": "Server", "dataFormat": "IPv4"},
        "port": "0",
        "protocol": "TCP",
        "firstSeen": str(int((NOW - timedelta(days=10)).timestamp())),
        "lastSeen": str(int((NOW - timedelta(days=1)).timestamp())),
        "cve": "CVE-2026-0001,CVE-2026-0002",
        "baseScore": "7.5",
        "cvssV3BaseScore": "8.1",
        "vprScore": "6.7",
        "exploitAvailable": "No",
        "synopsis": "Kurzbeschreibung",
        "solution": "Aktualisieren",
        "pluginText": "<plugin_output>Path : C:"
        + BS
        + "Program Files"
        + BS
        + "Java</plugin_output>",
        "acceptRisk": "0",
        "recastRisk": "0",
    }
    data.update(changes)
    return data


def transport(pages: dict[str, list[dict]], seen: list | None = None):
    """Attrappe des Security Center: liefert je Art die Zeilen seitenweise."""

    def send(url: str, headers: dict, body: bytes, timeout: float, verify: bool):
        request = json.loads(body)
        if seen is not None:
            seen.append((url, headers, request))
        query = request["query"]
        rows = pages.get(query["sourceType"], [])
        part = rows[query["startOffset"] : query["endOffset"]]
        answer = {
            "type": "regular",
            "error_code": 0,
            "response": {"totalRecords": str(len(rows)), "results": part},
        }
        return 200, json.dumps(answer).encode()

    return send


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


# --- Einstellungen ------------------------------------------------------------------------------


def test_settings_are_off_without_address_and_hide_the_keys() -> None:
    assert not load_vulnerability_settings({}).enabled
    full = load_vulnerability_settings(
        {
            "VULN_SC_URL": "https://sc.example.test/",
            "VULN_SC_ACCESS_KEY": "zugang-geheim",
            "VULN_SC_SECRET_KEY": "schluessel-geheim",
        }
    )
    assert full.enabled
    assert full.url == "https://sc.example.test"
    assert "geheim" not in repr(full)
    assert full.due_days == (90, 30, 14, 7)


@pytest.mark.parametrize(
    "raw",
    [
        {"VULN_SC_URL": "http://sc.example.test"},
        {"VULN_SC_URL": "https://benutzer:passwort@sc.example.test"},
        {"VULN_MIN_SEVERITY": "schlimm"},
    ],
)
def test_invalid_settings_are_rejected(raw: dict) -> None:
    with pytest.raises(ConfigError):
        load_vulnerability_settings(raw)


# --- Abruf --------------------------------------------------------------------------------------


def test_row_is_parsed_from_text_and_object_fields() -> None:
    found = parse_row(row(exploitAvailable="Yes"))
    assert (found.plugin_id, found.severity, found.family) == (1001, 3, "Windows")
    assert found.netbios_name == "web01"
    assert found.repository == "Server"
    assert found.exploit
    assert found.first_seen == NOW - timedelta(days=10)
    assert "Program Files" in found.output
    assert parse_row(row(firstSeen="-1")).first_seen is None
    with pytest.raises(SecurityCenterError):
        parse_row({"severity": "3"})


def test_fetch_pages_through_and_sends_the_key_only_in_the_header() -> None:
    rows = [row(plugin=number) for number in range(PAGE_SIZE + 5)]
    seen: list = []
    client = SecurityCenterClient(SETTINGS, transport=transport({SOURCE_OPEN: rows}, seen))
    assert len(list(client.fetch(SOURCE_OPEN))) == PAGE_SIZE + 5
    assert [call[2]["query"]["startOffset"] for call in seen] == [0, PAGE_SIZE]
    url, headers, body = seen[0]
    assert url == "https://sc.example.test/rest/analysis"
    assert headers["x-apikey"] == f"accesskey={'a' * 32}; secretkey={'s' * 32};"
    assert "a" * 32 not in json.dumps(body)
    assert body["query"]["tool"] == "vulndetails"
    assert body["wasVuln"] == "excludeWas"
    assert body["query"]["filters"] == [
        {"filterName": "severity", "operator": "=", "value": "4,3,2,1"}
    ]


def test_fetch_drops_rows_below_the_wanted_severity() -> None:
    rows = [row(severity={"id": "0", "name": "Info"}), row(plugin=2)]
    client = SecurityCenterClient(SETTINGS, transport=transport({SOURCE_OPEN: rows}))
    assert [found.plugin_id for found in client.fetch(SOURCE_OPEN)] == [2]


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (403, b"", "Anmeldung abgelehnt"),
        (500, b"", "HTTP 500"),
        (200, b"kein json", "kein JSON"),
        (200, b'{"response": []}', "erwarteten Aufbau"),
        (200, b'{"error_code": 146, "response": {}}', "Fehler 146"),
    ],
)
def test_errors_name_the_cause_without_the_answer(status: int, body: bytes, message: str) -> None:
    client = SecurityCenterClient(SETTINGS, transport=lambda *args: (status, body))
    with pytest.raises(SecurityCenterError, match=message):
        list(client.fetch(SOURCE_OPEN))


# --- Regeln -------------------------------------------------------------------------------------


def test_automatic_follows_the_pattern_list() -> None:
    patterns = SETTINGS.auto_patterns
    assert rules.is_automatic(patterns, "Microsoft Edge (Chromium) < 157.0 Multiple", "Windows")
    assert rules.is_automatic(
        patterns, "RHEL 9 : glib2 (RHSA-2026:1)", "Red Hat Local Security Checks"
    )
    assert rules.is_automatic(patterns, "Irgendwas", "windows : microsoft bulletins")
    assert not rules.is_automatic(patterns, "Apache Tomcat 10.1.55 < 10.1.61", "Web Servers")
    assert rules.is_automatic(("*tomcat*",), "Apache Tomcat 10", "Web Servers")
    assert not rules.is_automatic((), "RHEL 9 : glib2", "Red Hat Local Security Checks")


def test_due_days_follow_severity_exploit_and_exposure() -> None:
    def days(severity: int, exploit: bool = False, external: bool = False) -> int:
        return rules.due_days(SETTINGS, severity, exploit=exploit, external=external)

    assert [days(level) for level in (4, 3, 2, 1)] == [7, 14, 30, 90]
    assert days(3, exploit=True) == 7
    assert days(3, external=True) == 7
    assert days(3, exploit=True, external=True) == 4  # 3,5 aufgerundet
    assert days(4, exploit=True, external=True) == 2
    seen = NOW - timedelta(days=10)
    assert rules.due_at(SETTINGS, seen, 4, exploit=False, external=False) == seen + timedelta(7)
    assert rules.due_at(SETTINGS, None, 4, exploit=False, external=False) is None


# --- Zuordnung ----------------------------------------------------------------------------------


def test_host_is_matched_by_name_short_name_then_address() -> None:
    index = SystemIndex(
        by_name={"web01.firma.example": 1, "db01.firma.example": 2, "db01.test.example": 3},
        by_short={"web01": {1}, "db01": {2, 3}},
        by_ip={"192.0.2.10": {1}, "192.0.2.20": {2, 3}},
    )
    assert index.match("WEB01.firma.example", "", "") == (1, MATCH_FQDN)
    assert index.match("web01.andere.example", "", "") == (1, MATCH_SHORT)
    assert index.match("", "web01", "") == (1, MATCH_SHORT)
    assert index.match("", "", "192.0.2.10") == (1, MATCH_IP)
    # Zwei Systeme mit demselben Kurznamen oder derselben Adresse: nicht raten.
    assert index.match("db01.fremd.example", "", "192.0.2.20") == (None, MATCH_AMBIGUOUS)
    assert index.match("fremd.example.org", "", "198.51.100.1") == (None, MATCH_NONE)


# --- Speicher -----------------------------------------------------------------------------------


def _system(database: Database) -> int:
    report = parse_report(
        {
            "name": "web01.firma.example",
            "fqdn": "web01.firma.example",
            "os": {"family": "windows", "name": "Windows Server 2022"},
            "addresses": [{"ip": "192.0.2.10", "prefix": 24}],
            "software": [],
        }
    )
    return SystemRepository(database).store_report(report, now=NOW).system_id


def test_every_finding_counts_once_per_server_and_fixed_ones_are_kept(database: Database) -> None:
    system_id = _system(database)
    repository = VulnerabilityRepository(database)
    open_rows = [
        parse_row(row(plugin=1)),
        parse_row(row(plugin=1, host="db01.firma.example", ip="192.0.2.20", netbiosName="")),
        parse_row(
            row(
                plugin=2,
                pluginName="RHEL 9 : glib2",
                family={"name": "Red Hat Local Security Checks"},
            )
        ),
    ]
    fixed_rows = [parse_row(row(plugin=3))]
    stored = repository.store(open_rows, fixed_rows, SETTINGS, now=NOW)
    # Seit 3.72.0 mit den neuen kritischen Funden; der erste Abruf meldet keine.
    assert (stored.open_rows, stored.fixed_rows, stored.new_critical) == (3, 1, ())

    # Dieselbe Schwachstelle auf zwei Servern: zwei Funde.
    assert repository.count(STATE_OPEN) == 3
    assert repository.count(STATE_FIXED) == 1
    plugins = {item.plugin_id: item for item in repository.plugins()}
    assert plugins[1].hosts == 2
    assert plugins[2].automatic
    assert not plugins[1].automatic
    hosts = {item.name: item for item in repository.hosts()}
    assert hosts["web01.firma.example"].system_id == system_id
    assert hosts["web01.firma.example"].counts == {3: 2}
    assert hosts["db01.firma.example"].system_id is None
    assert hosts["db01.firma.example"].match_title == "nicht im Portal"
    assert repository.counts_by_system() == {system_id: {3: 2}}
    # Großes Fenster: NOW ist ein festes Datum, ``daily`` rechnet ab heute (rot ab 2026-11-26).
    assert repository.daily(36500) == [
        (NOW.date().isoformat(), 3, False, 2),
        (NOW.date().isoformat(), 3, True, 1),
    ]

    manual = repository.findings(SETTINGS, state=STATE_OPEN, automatic=False)
    assert len(manual) == 2
    assert manual[0].due == manual[0].first_seen + timedelta(days=14)
    assert not manual[0].overdue(NOW)
    assert manual[0].overdue(NOW + timedelta(days=30))
    assert manual[0].output == ""  # die Ausgabe nur auf Wunsch oder bei einer Suche


def test_next_run_replaces_open_findings_and_drops_old_fixed_ones(database: Database) -> None:
    repository = VulnerabilityRepository(database)
    old = parse_row(row(plugin=9, lastSeen=str(int((NOW - timedelta(days=200)).timestamp()))))
    repository.store([parse_row(row(plugin=1))], [parse_row(row(plugin=3)), old], SETTINGS, now=NOW)
    assert repository.count(STATE_FIXED) == 1  # älter als 90 Tage behoben: fällt weg
    repository.store([parse_row(row(plugin=2))], [parse_row(row(plugin=3))], SETTINGS, now=NOW)
    assert [f.plugin_id for f in repository.findings(SETTINGS, state=STATE_OPEN)] == [2]
    assert repository.count(STATE_FIXED) == 1
    assert {item.plugin_id for item in repository.plugins()} == {2, 3}
    assert len(repository.hosts()) == 1


def test_search_finds_a_path_in_the_plugin_output(database: Database) -> None:
    repository = VulnerabilityRepository(database)
    other = row(plugin=2, pluginText="Path : /opt/tomcat/lib")
    repository.store([parse_row(row(plugin=1)), parse_row(other)], [], SETTINGS, now=NOW)
    found = repository.findings(SETTINGS, text="Program Files" + BS + "Java")
    assert [f.plugin_id for f in found] == [1]
    assert "Program Files" in found[0].output
    assert [f.plugin_id for f in repository.findings(SETTINGS, text="/opt/tomcat")] == [2]
    assert [f.plugin_id for f in repository.findings(SETTINGS, text="CVE-2026-0002")] == [1, 2]
    # Eingegebene Platzhalter sind Text, kein Muster.
    assert repository.findings(SETTINGS, text="%") == []


def test_long_output_is_cut_and_marked(database: Database) -> None:
    repository = VulnerabilityRepository(database)
    settings = replace(SETTINGS, plugin_text_max=500)
    repository.store([parse_row(row(pluginText="x" * 2000))], [], settings, now=NOW)
    found = repository.findings(settings, with_output=True)[0]
    assert len(found.output) == 500
    assert found.output_cut


def test_external_server_halves_the_due_time(database: Database) -> None:
    system_id = _system(database)
    with database.transaction() as conn:
        conn.execute("UPDATE systems SET external = 1 WHERE id = ?", (system_id,))
    repository = VulnerabilityRepository(database)
    repository.store([parse_row(row(exploitAvailable="Yes"))], [], SETTINGS, now=NOW)
    found = repository.findings(SETTINGS)[0]
    assert found.external
    assert found.exploit
    assert found.due == found.first_seen + timedelta(days=4)


def test_changed_patterns_reclassify_stored_plugins(database: Database) -> None:
    repository = VulnerabilityRepository(database)
    repository.store([parse_row(row(pluginName="Apache Tomcat 10"))], [], SETTINGS, now=NOW)
    assert not repository.plugins()[0].automatic
    assert repository.reclassify(("name:Apache Tomcat*",)) == 1
    assert repository.plugins()[0].automatic


# --- Abruf als Ganzes ---------------------------------------------------------------------------


def test_run_stores_both_kinds_and_keeps_the_old_state_on_failure(database: Database) -> None:
    pages = {SOURCE_OPEN: [row(plugin=1), row(plugin=2)], SOURCE_FIXED: [row(plugin=3)]}
    sync = VulnerabilitySync(database, SETTINGS, transport=transport(pages))
    assert sync.due()
    assert sync.run() == (True, "2 offene, 1 behobene Funde")
    assert not sync.due()
    assert sync.check() == (True, "Verbindung in Ordnung: 2 offene Funde ab der gewählten Stufe.")

    broken = VulnerabilitySync(database, SETTINGS, transport=lambda *args: (500, b""))
    ok, message = broken.run()
    assert not ok
    assert "HTTP 500" in message
    repository = VulnerabilityRepository(database)
    assert repository.count(STATE_OPEN) == 2
    runs = repository.runs()
    assert [(run.ok, run.open_rows) for run in runs] == [(False, 0), (True, 2)]
    assert repository.last_success() == runs[1].finished_at


def test_nothing_runs_without_address_and_keys(database: Database) -> None:
    sync = VulnerabilitySync(database, VulnerabilitySettings())
    assert not sync.due()
    assert sync.run() == (False, "Der Abruf ist nicht eingerichtet.")
    assert sync.check()[0] is False


# --- Abruf zu festen Uhrzeiten (seit 3.14.0) ----------------------------------------------------

BERLIN = ZoneInfo("Europe/Berlin")


def _planned(
    database: Database, monkeypatch: pytest.MonkeyPatch, times: str = ""
) -> VulnerabilitySync:
    raw = {
        "VULN_SC_URL": "https://sc.example.test",
        "VULN_SC_ACCESS_KEY": "a" * 32,
        "VULN_SC_SECRET_KEY": "s" * 32,
    }
    if times:
        raw["VULN_FETCH_TIMES"] = times
    planned = VulnerabilitySync(database, load_vulnerability_settings(raw), timezone=BERLIN)
    planned.clock = lambda at: monkeypatch.setattr(sync_module, "utc_now", lambda: at)  # type: ignore[attr-defined]
    return planned


def _local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=BERLIN)


def test_fetch_times_are_read_sorted_and_checked() -> None:
    assert load_vulnerability_settings({}).fetch_times == (time(6, 0),)
    assert load_vulnerability_settings({"VULN_FETCH_TIMES": " "}).fetch_times == (time(6, 0),)
    several = load_vulnerability_settings({"VULN_FETCH_TIMES": "14:30, 6:00,14:30"})
    assert several.fetch_times == (time(6, 0), time(14, 30))
    for wrong in ("6", "24:00", "06:60", "06:5", "sechs", "06:00:00", "-1:00"):
        with pytest.raises(ConfigError, match="VULN_FETCH_TIMES"):
            load_vulnerability_settings({"VULN_FETCH_TIMES": wrong})
    with pytest.raises(ConfigError, match="höchstens"):
        load_vulnerability_settings(
            {
                "VULN_FETCH_TIMES": ",".join(
                    f"{hour:02d}:{minute:02d}" for hour in range(13) for minute in (0, 30)
                )
            }
        )


def test_the_fetch_runs_at_the_set_time_of_day(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = _planned(database, monkeypatch)
    planned.repository.record_run(_local(24, 6), ok=True)
    planned.clock(_local(25, 5, 59))
    assert not planned.due()
    assert planned.next_run() == _local(25, 6)
    planned.clock(_local(25, 6))
    assert planned.due()
    assert planned.next_run() == _local(25, 6)


def test_a_manual_fetch_does_not_move_the_plan(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = _planned(database, monkeypatch)
    planned.repository.record_run(_local(24, 15, 20), ok=True)
    planned.clock(_local(24, 23, 0))
    assert not planned.due()
    assert planned.next_run() == _local(25, 6)
    planned.clock(_local(25, 6, 1))
    assert planned.due()


def test_a_missed_time_is_caught_up_once(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = _planned(database, monkeypatch)
    planned.repository.record_run(_local(20, 6), ok=True)
    late = _local(24, 9, 30)
    planned.clock(late)
    assert planned.due()
    assert planned.next_run() == late
    planned.repository.record_run(late, ok=False, message="HTTP 500")
    assert not planned.due()
    assert planned.next_run() == _local(25, 6)


def test_several_times_a_day(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    planned = _planned(database, monkeypatch, "06:00, 14:00")
    planned.repository.record_run(_local(24, 6), ok=True)
    planned.clock(_local(24, 13, 59))
    assert not planned.due()
    assert planned.next_run() == _local(24, 14)
    planned.clock(_local(24, 14))
    assert planned.due()
    planned.repository.record_run(_local(24, 14), ok=True)
    assert planned.next_run() == _local(25, 6)


def test_the_time_follows_the_clock_change(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    planned = _planned(database, monkeypatch)
    before = datetime(2027, 3, 27, 6, 0, tzinfo=BERLIN)
    planned.repository.record_run(before, ok=True)
    planned.clock(before + timedelta(hours=1))
    after = datetime(2027, 3, 28, 6, 0, tzinfo=BERLIN)
    assert planned.next_run() == after
    assert after.astimezone(UTC) - before.astimezone(UTC) == timedelta(hours=23)


def test_no_plan_without_address_and_keys(database: Database) -> None:
    assert VulnerabilitySync(database, VulnerabilitySettings()).next_run() is None

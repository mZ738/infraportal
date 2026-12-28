"""Seit 3.10.0 (Heartbeat Stufe 3): Erreichbarkeit im Modus „extern“ über Zulieferer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal.db import Database
from infraportal.integrations.prometheus.exposition import render
from infraportal.monitoring import generate, metrics
from infraportal.monitoring.external import (
    STALE_SECONDS,
    ExternalProbes,
    HeartbeatError,
    clean_collector,
)
from infraportal.monitoring.probes import ProbeRepository
from infraportal.monitoring.rules import RuleInputs, rule_file
from infraportal.systems.models import INVENTORY_AUTO, INVENTORY_EXTERN
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, load_settings_api, login, make_client

NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)
TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
READ = {"Authorization": "Bearer " + "r" * 40}


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


def _system(
    database: Database, name: str, inventory: str = INVENTORY_EXTERN, family: str = "windows"
) -> int:
    report = parse_report(
        {
            "name": name,
            "fqdn": name,
            "os": {"family": family, "name": "Beispielsystem"},
            "addresses": [{"ip": "10.0.0.1", "prefix": 24}],
            "software": [],
        }
    )
    repository = SystemRepository(database)
    system_id = repository.store_report(report).system_id
    repository.set_inventory(system_id, inventory)
    return system_id


def _jobs(database: Database, collector: str):
    probes = ProbeRepository(database)
    return ExternalProbes(database).jobs(
        collector,
        SystemRepository(database).list_systems(),
        probes.all(),
        probes.methods(),
        winrm_port=5986,
        ssh_port=22,
    )


def result(server: str, check: str = "heartbeat", probe: str = "Port 5986", success: bool = True):
    return {
        "server": server,
        "check": check,
        "probe": probe,
        "success": success,
        "duration_seconds": 0.012,
    }


# --- Prüfaufträge -------------------------------------------------------------------------------


def test_collector_names_are_host_names() -> None:
    assert clean_collector(" Mgmt01.Example.Test ") == "mgmt01.example.test"
    for raw in ("", None, 5, "zwei worte", "a" * 300):
        with pytest.raises(HeartbeatError):
            clean_collector(raw)


def test_jobs_cover_external_servers_with_heartbeat_and_their_checks(database: Database) -> None:
    win = _system(database, "win01.example.test")
    _system(database, "lin01.example.test", family="linux")
    _system(database, "auto01.example.test", INVENTORY_AUTO)
    probes = ProbeRepository(database)
    probes.add(win, "tcp", "443")
    probes.add(win, "icmp", "")
    probes.add(win, "http", "https://win01.example.test/health", "alles gut")
    found = {item.server: item for item in _jobs(database, "mgmt01.example.test")}
    assert set(found) == {"win01.example.test", "lin01.example.test"}
    mine = found["win01.example.test"].jobs
    # Der Heartbeat zuerst, die eingetragenen Prüfungen danach.
    assert mine[0].check == "heartbeat"
    assert sorted((j.check, j.kind, j.target, j.probe, j.keyword) for j in mine) == [
        ("heartbeat", "tcp", "win01.example.test:5986", "Port 5986", ""),
        (
            "http",
            "http",
            "https://win01.example.test/health",
            "https://win01.example.test/health",
            "alles gut",
        ),
        ("ping", "icmp", "win01.example.test", "Ping", ""),
        ("port", "tcp", "win01.example.test:443", "Port 443", ""),
    ]
    # Ein Linux-Server ohne bekannten Weg der Abfrage bekommt den SSH-Port.
    assert found["lin01.example.test"].jobs[0].target == "lin01.example.test:22"


def test_first_report_assigns_the_server_to_its_collector(database: Database) -> None:
    system_id = _system(database, "win01.example.test")
    external = ExternalProbes(database)
    assert external.store("mgmt01.example.test", [result("WIN01.example.test")], now=NOW) == (1, 0)
    assert external.owners() == {system_id: "mgmt01.example.test"}
    # Ein zweiter Zulieferer bekommt den Server nicht mehr als Auftrag, seine Meldung zählt aber.
    assert _jobs(database, "mgmt02.example.test") == []
    assert [item.server for item in _jobs(database, "mgmt01.example.test")] == [
        "win01.example.test"
    ]
    assert external.store("mgmt02.example.test", [result("win01.example.test")], now=NOW) == (1, 0)
    assert external.owners() == {system_id: "mgmt01.example.test"}
    assert external.results(now=NOW)[0].collector == "mgmt02.example.test"
    external.set_owner(system_id, "")
    assert [item.server for item in _jobs(database, "mgmt02.example.test")] == [
        "win01.example.test"
    ]


def test_results_for_unknown_or_automatic_servers_do_not_count(database: Database) -> None:
    _system(database, "auto01.example.test", INVENTORY_AUTO)
    external = ExternalProbes(database)
    stored = external.store(
        "mgmt01.example.test",
        [result("auto01.example.test"), result("fremd.example.test")],
        now=NOW,
    )
    assert stored == (0, 2)
    assert external.results(now=NOW) == []
    # Auch ein Lauf ohne Ergebnis ist ein Lebenszeichen.
    assert [c.name for c in external.collectors()] == ["mgmt01.example.test"]


@pytest.mark.parametrize(
    "bad",
    [
        "kein-array",
        ["kein-objekt"],
        [{"server": "", "check": "heartbeat", "probe": "x", "success": True}],
        [{"server": "a.example.test", "check": "dns", "probe": "x", "success": True}],
        [{"server": "a.example.test", "check": "port", "probe": "", "success": True}],
        [{"server": "a.example.test", "check": "port", "probe": "x", "success": "ja"}],
        [
            {
                "server": "a.example.test",
                "check": "port",
                "probe": "x",
                "success": True,
                "duration_seconds": -1,
            }
        ],
        [
            {
                "server": "a.example.test",
                "check": "port",
                "probe": "x",
                "success": True,
                "duration_seconds": True,
            }
        ],
    ],
)
def test_malformed_results_are_refused(database: Database, bad: object) -> None:
    with pytest.raises(HeartbeatError):
        ExternalProbes(database).store("mgmt01.example.test", bad, now=NOW)
    assert ExternalProbes(database).collectors() == []


def test_results_are_replaced_and_expire(database: Database) -> None:
    _system(database, "win01.example.test")
    external = ExternalProbes(database)
    external.store("mgmt01.example.test", [result("win01.example.test")], now=NOW)
    external.store(
        "mgmt01.example.test",
        [result("win01.example.test", success=False)],
        now=NOW + timedelta(minutes=1),
    )
    found = external.results(now=NOW + timedelta(minutes=2))
    assert [(item.success, item.duration) for item in found] == [(False, 0.012)]
    # Nach drei ausgebliebenen Läufen zählt das Ergebnis nicht mehr.
    late = NOW + timedelta(minutes=1, seconds=STALE_SECONDS + 1)
    assert external.results(now=late) == []
    assert external.forget("mgmt01.example.test")
    assert external.collectors() == []
    assert external.owners() == {}


def test_the_interval_of_external_collectors_is_a_setting(database: Database) -> None:
    """Seit 3.34.0: MONITORING_HEARTBEAT_MINUTES; die Vorgabe ergibt die bisherigen 240 s."""
    from infraportal.monitoring.config import MonitoringSettings, load_monitoring_settings

    assert MonitoringSettings().collector_stale_seconds == STALE_SECONDS
    slow = load_monitoring_settings({"MONITORING_HEARTBEAT_MINUTES": "5"})
    assert slow.collector_stale_seconds == 16 * 60

    _system(database, "win01.example.test")
    external = ExternalProbes(database, slow.collector_stale_seconds)
    external.store("mgmt01.example.test", [result("win01.example.test")], now=NOW)
    assert len(external.results(now=NOW + timedelta(minutes=15))) == 1
    assert external.results(now=NOW + timedelta(minutes=16, seconds=1)) == []
    # Mit der Vorgabe wäre das Ergebnis nach vier Minuten weg.
    assert ExternalProbes(database).results(now=NOW + timedelta(minutes=5)) == []

    inputs = RuleInputs(slow, None, 30, True, False, False, probes=True)
    silent = next(
        rule
        for group in rule_file(inputs)["groups"]
        for rule in group["rules"]
        if rule.get("alert") == "ZuliefererMeldetNicht"
    )
    assert silent["expr"] == "time() - portal_collector_last_seen_timestamp_seconds > 960"


# --- Messwerte und Regeln -----------------------------------------------------------------------


def test_metrics_use_the_labels_of_the_blackbox_exporter(database: Database) -> None:
    system_id = _system(database, "win01.example.test")
    parent = _system(database, "host01.example.test")
    ProbeRepository(database).set_parent(system_id, parent)
    external = ExternalProbes(database)
    external.store(
        "mgmt01.example.test",
        [result("win01.example.test"), result("win01.example.test", "port", "Port 443", False)],
        now=NOW,
    )
    rows = metrics.ExternalRows(results=external.results(now=NOW), collectors=external.collectors())
    text = render(metrics.external_probe_families(rows))
    assert (
        'portal_probe_success{check="heartbeat",collector="mgmt01.example.test",'
        'parent="host01.example.test",probe="Port 5986",server="win01.example.test",'
        f'server_id="{system_id}"}} 1' in text
    )
    assert 'check="port"' in text
    assert "portal_probe_duration_seconds{" in text
    assert (
        'portal_collector_last_seen_timestamp_seconds{collector="mgmt01.example.test"} '
        f"{int(NOW.timestamp())}" in text
    )
    assert "portal_probe_success" not in metrics.collect(metrics.MetricSources(), NOW)
    assert "# TYPE portal_probe_success gauge" in metrics.collect(
        metrics.MetricSources(external_probes=lambda: rows), NOW
    )


def test_rules_cover_both_ways_and_a_silent_collector(tmp_path: Path) -> None:
    from infraportal.monitoring.config import MonitoringSettings

    settings = MonitoringSettings()
    inputs = RuleInputs(settings, None, 30, True, False, False, probes=True)
    rules = {
        (rule["alert"], rule["labels"].get("severity")): rule
        for group in rule_file(inputs)["groups"]
        if group["name"] == "portal-erreichbarkeit"
        for rule in group["rules"]
    }
    for name in ("ServerNichtErreichbar", "PortNichtErreichbar", "HttpPruefungScheitert"):
        assert "portal_probe_success{" in rules[(name, "critical")]["expr"], name
        assert 'probe_success{job="blackbox"' in rules[(name, "critical")]["expr"], name
    assert "portal_probe_success[30m]" in rules[("PruefungFlattert", "warning")]["expr"]
    silent = rules[("ZuliefererMeldetNicht", "critical")]
    assert silent["expr"] == "time() - portal_collector_last_seen_timestamp_seconds > 240"
    config = generate.alertmanager_config(
        generate.GenerateInputs(settings, inputs, [], lambda receiver: ("", ""), None, None),
        generate.Rendered(),
    )
    assert {
        "source_matchers": ['alertname="ZuliefererMeldetNicht"'],
        "target_matchers": ['source="portal"', 'alertname!="ZuliefererMeldetNicht"'],
        "equal": ["collector"],
    } in config["inhibit_rules"]


# --- API ----------------------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": "r" * 40}
    )
    database = Database(settings.database_path)
    database.migrate()
    with make_client(settings) as client:
        yield client, database


def test_api_hands_out_jobs_and_takes_results(portal) -> None:
    client, database = portal
    system_id = _system(database, "win01.example.test")
    ProbeRepository(database).add(system_id, "tcp", "443")
    checks = "/api/v1/systems/checks"
    assert client.get(checks, params={"collector": "mgmt01.example.test"}).status_code == 401
    assert (
        client.get(checks, params={"collector": "mgmt01.example.test"}, headers=READ).status_code
        == 403
    )
    assert client.get(checks, headers=AUTH).status_code == 422
    assert client.get(checks, params={"collector": "zwei worte"}, headers=AUTH).status_code == 422
    jobs = client.get(checks, params={"collector": "MGMT01.example.test"}, headers=AUTH).json()
    assert jobs["collector"] == "mgmt01.example.test"
    assert jobs["interval_seconds"] == 60
    assert [(j["check"], j["target"]) for j in jobs["servers"][0]["jobs"]] == [
        ("heartbeat", "win01.example.test:5986"),
        ("port", "win01.example.test:443"),
    ]
    # Aufträge enthalten nur Ziele.
    assert set(jobs["servers"][0]["jobs"][0]) == {
        "check",
        "kind",
        "target",
        "probe",
        "keyword",
        "status_codes",
        "absent",
        "follow_redirects",
        "verify_tls",
    }

    beat = "/api/v1/systems/heartbeat"
    body = {
        "collector": "mgmt01.example.test",
        "results": [result("win01.example.test"), result("fremd.example.test")],
    }
    assert client.post(beat, json=body).status_code == 401
    assert client.post(beat, json=body, headers=READ).status_code == 403
    assert client.post(beat, json=body, headers=AUTH).json() == {"stored": 1, "unknown": 1}
    # Mit BOM, wie Windows PowerShell 5.1 es schickt.
    raw = b"\xef\xbb\xbf" + b'{"collector": "mgmt01.example.test", "results": []}'
    assert client.post(beat, content=raw, headers=AUTH).json() == {"stored": 0, "unknown": 0}
    for bad in (
        b"kein json",
        b"[]",
        b'{"results": []}',
        b'{"collector": "mgmt01.example.test", "results": [{"server": "x"}]}',
    ):
        assert client.post(beat, content=bad, headers=AUTH).status_code == 422, bad
    big = client.post(beat, content=b"x" * (1024 * 1024 + 1), headers=AUTH)
    assert big.status_code == 413


def test_a_report_names_its_collector(portal) -> None:
    client, database = portal
    report = {
        "name": "win02.example.test",
        "fqdn": "win02.example.test",
        "os": {"family": "windows", "name": "Windows Server 2022"},
        "addresses": [{"ip": "10.0.0.2", "prefix": 24}],
        "software": [],
        "collector": "mgmt01.example.test",
    }
    answer = client.post("/api/v1/systems/report", json=report, headers=AUTH)
    assert answer.status_code == 200
    assert ExternalProbes(database).owners() == {answer.json()["id"]: "mgmt01.example.test"}
    # Ein anderer Absender ändert die Zuordnung nicht; ein ungültiger Name wird abgelehnt.
    report["collector"] = "mgmt02.example.test"
    assert client.post("/api/v1/systems/report", json=report, headers=AUTH).status_code == 200
    assert ExternalProbes(database).owners() == {answer.json()["id"]: "mgmt01.example.test"}
    report["collector"] = "zwei worte"
    assert client.post("/api/v1/systems/report", json=report, headers=AUTH).status_code == 422


def test_page_shows_external_results_and_collectors(portal) -> None:
    client, database = portal
    _system(database, "win01.example.test")
    client.post(
        "/api/v1/systems/heartbeat",
        json={
            "collector": "mgmt01.example.test",
            "results": [result("win01.example.test", success=False)],
        },
        headers=AUTH,
    )
    assert login(client).status_code == 303
    page = client.get("/monitoring/probes").text
    assert "win01.example.test" in page
    assert "nicht erreichbar" in page
    assert "<h2>Zulieferer" in page
    assert "mgmt01.example.test" in page
    assert "(1 Prüfung, 1 ohne Erfolg)" in page


def test_server_page_names_the_collector(portal) -> None:
    client, database = portal
    system_id = _system(database, "win01.example.test")
    assert login(client).status_code == 303
    assert "Noch hat keiner gemeldet" in client.get(f"/systems/systems/{system_id}").text
    ExternalProbes(database).store("mgmt01.example.test", [result("win01.example.test")])
    page = client.get(f"/systems/systems/{system_id}").text
    assert "Zulieferer: mgmt01.example.test." in page
    assert "(1 Prüfung)" in page


def test_metrics_endpoint_delivers_external_results(tmp_path: Path) -> None:
    settings = load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, "API_READ_TOKEN": "r" * 40}
    )
    database = Database(settings.database_path)
    database.migrate()
    _system(database, "win01.example.test")
    with make_client(settings) as client:
        client.post(
            "/api/v1/systems/heartbeat",
            json={"collector": "mgmt01.example.test", "results": [result("win01.example.test")]},
            headers=AUTH,
        )
        text = client.get("/api/v1/monitoring/metrics", headers=READ).text
    assert 'portal_probe_success{check="heartbeat",collector="mgmt01.example.test"' in text
    assert 'portal_collector_last_seen_timestamp_seconds{collector="mgmt01.example.test"}' in text

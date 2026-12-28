"""Seit 3.60.0: CPU- und Speicherauslastung je Server, Schwellen und Alarmregeln."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.integrations.prometheus.exposition import render
from infraportal.monitoring.config import MonitoringSettings, load_monitoring_settings
from infraportal.monitoring.generate import rule_file
from infraportal.monitoring.metrics_extra import LoadRow, load_families
from infraportal.monitoring.rules import CPU_DYNAMIC, RuleInputs
from infraportal.systems import inventory as inv
from infraportal.systems import linux
from infraportal.systems.load import (
    LimitError,
    Limits,
    Load,
    LoadStore,
    cpu_ratio,
    parse_limit,
    parse_load,
)
from infraportal.systems.report_parse import ReportError, parse_report, parse_state
from infraportal.systems.repositories import SystemRepository

from ..conftest import csrf_from, login
from .conftest import AUTH, READ_AUTH, REPORT, report

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
GB = 1024**3
DEFAULTS = Limits(90, 95, 10, 5)


def load(idle: int, total: int, available: int = 2 * GB) -> dict:
    return {
        "cpu_idle": str(idle),
        "cpu_total": str(total),
        "memory_total": str(8 * GB),
        "memory_available": str(available),
    }


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


# --- Meldung ----------------------------------------------------------------------------------


def test_load_is_read_from_report_and_state_and_may_be_missing() -> None:
    full = parse_report(report(load=load(100, 1000)))
    assert (full.load.cpu_idle, full.load.cpu_total) == (100, 1000)
    assert (full.load.memory_total, full.load.memory_available) == (8 * GB, 2 * GB)
    assert parse_state(report(load=load(1, 2))).load.cpu_total == 2
    # Älteres Skript ohne den Teil, oder nichts lesbar: kein Stand, kein Fehler.
    assert parse_report(report()).load is None
    assert parse_load({"cpu_idle": "", "cpu_total": "", "memory_available": ""}) is None
    # Nur der Arbeitsspeicher lesbar (Zähler ohne Rechte): Der Teil zählt trotzdem.
    partial = parse_load({"cpu_idle": "", "memory_total": "100", "memory_available": "250"})
    assert (partial.cpu_total, partial.memory_available) == (None, 100)
    with pytest.raises(ReportError, match=r"load\.cpu_idle"):
        parse_report(report(load={"cpu_idle": "viel", "cpu_total": "1"}))
    with pytest.raises(ReportError, match="load: Objekt"):
        parse_state(report(load=["x"]))


# --- Mittelwert -------------------------------------------------------------------------------


def test_cpu_is_the_mean_between_two_counter_readings() -> None:
    earlier = NOW - timedelta(minutes=5)
    # 1000 Einheiten Zeit, davon 250 Leerlauf: 75 % Auslastung über 300 Sekunden.
    assert cpu_ratio((1000, 5000, earlier), 1250, 6000, NOW) == (0.75, 300)
    assert cpu_ratio(None, 1250, 6000, NOW) is None
    # Neustart: Die Zähler beginnen neu.
    assert cpu_ratio((1000, 5000, earlier), 10, 50, NOW) is None
    # Stehende Zeit und zu lange Pause.
    assert cpu_ratio((1000, 5000, earlier), 1000, 5000, NOW) is None
    assert cpu_ratio((1000, 5000, NOW - timedelta(hours=3)), 1250, 6000, NOW) is None


def test_short_runs_update_load_and_a_reboot_leaves_a_gap(database: Database) -> None:
    repository = SystemRepository(database)
    store = LoadStore(database)
    start = NOW - timedelta(minutes=10)
    system_id = repository.store_report(
        parse_report(report(load=load(1000, 5000))), now=start
    ).system_id
    first = store.for_system(system_id)
    assert first.cpu_ratio is None
    assert (first.memory_percent, first.checked_at) == (25, start)
    assert first.memory_text == "2,0 von 8,0 GB"

    repository.store_state(
        parse_state(report(load=load(1100, 6000, available=GB))), now=NOW - timedelta(minutes=5)
    )
    second = store.for_system(system_id)
    assert (second.cpu_percent, second.cpu_window_minutes, second.memory_percent) == (90, 5, 12)

    # Nach einem Neustart sind die Zähler kleiner: kein Mittelwert, der Speicher bleibt aktuell.
    repository.store_state(parse_state(report(load=load(5, 20))), now=NOW)
    third = store.for_system(system_id)
    assert (third.cpu_ratio, third.memory_percent, third.checked_at) == (None, 25, NOW)

    # Ein Lauf ohne den Teil lässt den Stand stehen.
    repository.store_state(parse_state(report()), now=NOW + timedelta(minutes=5))
    assert store.for_system(system_id).checked_at == NOW
    assert store.for_system(999) == Load()


def test_only_a_recent_reading_counts() -> None:
    assert Load(checked_at=NOW - timedelta(minutes=59)).fresh(NOW)
    assert not Load(checked_at=NOW - timedelta(minutes=61)).fresh(NOW)
    assert not Load().fresh(NOW)


# --- Schwellen je Server ------------------------------------------------------------------------


def test_own_limits_replace_the_default_one_by_one(database: Database) -> None:
    repository = SystemRepository(database)
    system_id = repository.store_report(parse_report(report()), now=NOW).system_id
    store = LoadStore(database)
    assert store.for_system(system_id).limits(DEFAULTS) == DEFAULTS

    store.set_limits(
        system_id, off=False, cpu_warn=97, cpu_critical=None, memory_warn=3, memory_critical=None
    )
    own = store.for_system(system_id)
    assert own.own_limits
    # Kritisch bleibt nie milder als die Warnung, auch wenn nur die Warnung eigen ist.
    assert own.limits(DEFAULTS) == Limits(97, 97, 3, 3)
    with pytest.raises(LimitError, match="CPU"):
        store.set_limits(
            system_id,
            off=False,
            cpu_warn=95,
            cpu_critical=90,
            memory_warn=None,
            memory_critical=None,
        )
    with pytest.raises(LimitError, match="Arbeitsspeicher"):
        store.set_limits(
            system_id,
            off=False,
            cpu_warn=None,
            cpu_critical=None,
            memory_warn=5,
            memory_critical=8,
        )
    assert parse_limit(" ", "x", 1, 50) is None
    assert parse_limit("20", "x", 1, 50) == 20
    for bad in ("0", "51", "zehn", "-3"):
        with pytest.raises(LimitError):
            parse_limit(bad, "x", 1, 50)


def test_server_page_shows_load_and_saves_own_limits(client: TestClient) -> None:
    assert client.post(REPORT, json=report(load=load(1000, 5000)), headers=AUTH).status_code < 300
    state = report(load=load(1010, 6000, available=GB // 4))
    assert client.post("/api/v1/systems/state", json=state, headers=AUTH).status_code < 300, (
        "kurzer Lauf"
    )
    assert login(client).status_code == 303
    page = client.get("/systems/systems/1").text
    assert "noch kein Mittelwert" in page or "im Mittel über" in page
    assert "% verfügbar" in page
    assert "Alarm: CPU über 90 % (kritisch 95 %)" in page
    assert ", Vorgabe." in page

    answer = client.post(
        "/systems/systems/1/load-limits",
        data={"cpu_warn": "98", "memory_warn": "2", "csrf_token": csrf_from(page)},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"].endswith("?msg=load_saved#auslastung")
    page = client.get("/systems/systems/1").text
    assert "Alarm: CPU über 98 % (kritisch 98 %)" in page
    assert ", eigene Schwellen." in page

    bad = client.post(
        "/systems/systems/1/load-limits",
        data={"cpu_warn": "20", "csrf_token": csrf_from(page)},
        follow_redirects=False,
    )
    assert "msg=load_invalid" in bad.headers["location"]

    off = client.post(
        "/systems/systems/1/load-limits",
        data={"off": "1", "csrf_token": csrf_from(page)},
        follow_redirects=False,
    )
    assert off.status_code == 303
    assert (
        "Auslastung dieses Servers wird nicht überwacht." in client.get("/systems/systems/1").text
    )


def test_limits_need_write_permission(client: TestClient) -> None:
    client.post(REPORT, json=report(), headers=AUTH)
    answer = client.post(
        "/systems/systems/1/load-limits", data={"cpu_warn": "98"}, follow_redirects=False
    )
    assert answer.status_code in (303, 401, 403)
    assert "load_saved" not in answer.headers.get("location", "")


# --- Messwerte --------------------------------------------------------------------------------


def test_metrics_carry_values_and_thresholds_per_server() -> None:
    text = render(
        load_families(
            [
                LoadRow(
                    "web01.firma.example",
                    1,
                    cpu=0.75,
                    memory_available=0.125,
                    memory_available_bytes=GB,
                    thresholds={("cpu", "warning"): 0.9, ("memory", "critical"): 0.05},
                ),
                # Nicht überwacht: Werte ja, Schwellen nein.
                LoadRow("db01.firma.example", 2, cpu=0.99),
            ]
        )
    )
    assert 'portal_system_cpu_usage_ratio{server="web01.firma.example",server_id="1"} 0.75' in text
    assert (
        'portal_system_memory_available_ratio{server="web01.firma.example",server_id="1"} 0.125'
        in text
    )
    assert (
        'portal_system_load_threshold_ratio{level="warning",resource="cpu",'
        'server="web01.firma.example",server_id="1"} 0.9'
    ) in text
    assert 'portal_system_cpu_usage_ratio{server="db01.firma.example",server_id="2"} 0.99' in text
    assert (
        'portal_system_load_threshold_ratio{level="warning",resource="cpu",server="db01' not in text
    )


def test_metrics_endpoint_follows_the_server_settings(
    client: TestClient, settings: Settings
) -> None:
    client.post(REPORT, json=report(load=load(1000, 5000)), headers=AUTH)
    client.post("/api/v1/systems/state", json=report(load=load(1100, 6000)), headers=AUTH)
    text = client.get("/api/v1/monitoring/metrics", headers=READ_AUTH).text
    assert "portal_system_memory_available_ratio{" in text
    assert 'portal_system_load_threshold_ratio{level="critical",resource="cpu"' in text

    LoadStore(Database(settings.database_path)).set_limits(
        1, off=True, cpu_warn=None, cpu_critical=None, memory_warn=None, memory_critical=None
    )
    text = client.get("/api/v1/monitoring/metrics", headers=READ_AUTH).text
    assert "portal_system_memory_available_ratio{" in text
    assert "portal_system_load_threshold_ratio{" not in text


# --- Regeln -----------------------------------------------------------------------------------


def _rules(tmp_path: Path, **changes: object) -> list[dict]:
    settings = replace(
        MonitoringSettings(
            config_dir=str(tmp_path / "monitoring"),
            prometheus_url="http://prometheus:9090",
            alertmanager_url="http://alertmanager:9093",
            scrape_url="http://portal:8080/api/v1/monitoring/metrics",
        ),
        **changes,
    )
    inputs = RuleInputs(
        settings=settings,
        base_url="https://portal.example.test",
        forecast_warn_days=30,
        systems=True,
        certificates=False,
        endpoints=False,
    )
    return [rule for group in rule_file(inputs)["groups"] for rule in group["rules"]]


def test_rules_compare_each_server_with_its_own_threshold(tmp_path: Path) -> None:
    rules = {
        (r["alert"], r["labels"]["severity"]): r
        for r in _rules(tmp_path)
        if r["alert"] in ("CpuAuslastungHoch", "ArbeitsspeicherKnapp")
    }
    assert {key: rule["for"] for key, rule in rules.items()} == {
        ("CpuAuslastungHoch", "warning"): "15m",
        ("CpuAuslastungHoch", "critical"): "30m",
        ("ArbeitsspeicherKnapp", "warning"): "15m",
        ("ArbeitsspeicherKnapp", "critical"): "10m",
    }
    assert rules[("CpuAuslastungHoch", "critical")]["expr"] == (
        "(portal_system_cpu_usage_ratio > on(server_id) group_left()"
        ' portal_system_load_threshold_ratio{resource="cpu",level="critical"})'
        " * on(server_id) group_left(sachgebiet, mandanten) portal_system_info"
    )
    assert (
        "portal_system_memory_available_ratio < on(server_id) group_left()"
        in (rules[("ArbeitsspeicherKnapp", "warning")]["expr"])
    )
    changed = json.dumps(_rules(tmp_path, cpu_warn_minutes=5, memory_critical_minutes=0))
    assert '"for": "5m"' in changed


def test_dynamic_warning_is_off_until_a_factor_is_set(tmp_path: Path) -> None:
    assert CPU_DYNAMIC not in {r["alert"] for r in _rules(tmp_path)}
    rule = next(
        r
        for r in _rules(tmp_path, cpu_dynamic_factor=3, cpu_dynamic_min_percent=40)
        if r["alert"] == CPU_DYNAMIC
    )
    assert rule["labels"]["severity"] == "warning"
    assert rule["for"] == "30m"
    expr = rule["expr"]
    assert "portal_system_cpu_usage_ratio > 0.4" in expr
    assert "avg_over_time(portal_system_cpu_usage_ratio[7d])" in expr
    assert "+ 3 * stddev_over_time(portal_system_cpu_usage_ratio[7d])" in expr
    assert "count_over_time(portal_system_cpu_usage_ratio[7d:1h]) >= 72" in expr
    # Mindestabstand: Ein Server mit gleichbleibender Last meldet nicht bei kleiner Änderung.
    assert "> avg_over_time(portal_system_cpu_usage_ratio[7d]) + 0.15" in expr
    # Ein Server, dessen Auslastung nicht überwacht wird, fällt auch hier heraus.
    assert 'and on(server_id) portal_system_load_threshold_ratio{resource="cpu"' in expr


def test_settings_keep_critical_beyond_warning() -> None:
    defaults = load_monitoring_settings({})
    assert (defaults.cpu_warn_percent, defaults.cpu_critical_percent) == (90, 95)
    assert (defaults.memory_warn_percent, defaults.memory_critical_percent) == (10, 5)
    assert (defaults.cpu_warn_minutes, defaults.cpu_critical_minutes) == (15, 30)
    assert (defaults.memory_warn_minutes, defaults.memory_critical_minutes) == (15, 10)
    assert defaults.cpu_dynamic_factor == 0
    with pytest.raises(ConfigError, match="MONITORING_CPU_CRITICAL_PERCENT"):
        load_monitoring_settings(
            {"MONITORING_CPU_WARN_PERCENT": "95", "MONITORING_CPU_CRITICAL_PERCENT": "90"}
        )
    with pytest.raises(ConfigError, match="MONITORING_MEMORY_CRITICAL_PERCENT"):
        load_monitoring_settings(
            {"MONITORING_MEMORY_WARN_PERCENT": "5", "MONITORING_MEMORY_CRITICAL_PERCENT": "10"}
        )


# --- Skripte ----------------------------------------------------------------------------------


def test_windows_script_reads_counters_in_both_runs() -> None:
    for needle in (
        'PerformanceCounter("Processor", "% Processor Time", "_Total")',
        "Win32_PerfRawData_PerfOS_Processor",
        "AvailablePhysicalMemory",
        '$missing += "CPU-Auslastung"',
        "cpu_idle         = $cpuIdle",
    ):
        assert needle in inv.SCRIPT, needle
    # Die Messung steht außerhalb der Teile, die der kurze Lauf überspringt.
    block = inv.SCRIPT[inv.SCRIPT.index("# Auslastung (seit 3.60.0)") :]
    assert "$stateOnly" not in block[: block.index("$fqdn = if ($domain)")]


def test_linux_collector_and_parser_deliver_load() -> None:
    text = linux.COLLECTOR.decode("utf-8")
    assert "/proc/stat" in text
    assert "MemAvailable" in text
    rows = [
        ("version", "1"),
        ("host", "fqdn", "web01.firma.example"),
        ("host", "short", "web01"),
        ("hw", "memory_kb", "8388608"),
        ("load", "cpu_idle", "900"),
        ("load", "cpu_total", "1000"),
        ("load", "memory_available_kb", "2097152"),
        ("end",),
    ]
    data = linux.parse_output("\n".join("\t".join(row) for row in rows) + "\n", "web01")
    assert data["load"] == {
        "cpu_idle": "900",
        "cpu_total": "1000",
        "memory_total": str(8 * GB),
        "memory_available": str(2 * GB),
    }
    reading = parse_report({**data, "os": {**data["os"], "family": "linux"}}).load
    assert (reading.cpu_idle, reading.memory_available) == (900, 2 * GB)

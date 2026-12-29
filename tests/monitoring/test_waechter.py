"""Seit 4.13.0: Wächter der Monitoring-Dienste unter Windows (``monitoring/watchdog.py``).

Anlass: Nach einem Update stand der Alertmanager; seine Aufgabe startet nur beim
Hochfahren und durch den Installer. Das Portal zeigte „nicht erreichbar“, bis jemand die Aufgabe
von Hand startete.

Die Entscheidung ist eine reine Funktion. Der Lauf nimmt Port-Prüfung, Aufgabenplanung, Uhr und
Prozessliste als Parameter; kein Test legt eine Aufgabe an, startet oder beendet eine.
"""

from __future__ import annotations

import functools
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.audit import ACTOR_SYSTEM, AuditLog
from infraportal.db import Database
from infraportal.jobs import JOB_BUNDLE_WATCHDOG, JOB_TITLES
from infraportal.monitoring import watchdog
from infraportal.monitoring.config import MonitoringSettings, load_monitoring_settings
from infraportal.monitoring.watchdog import (
    ALERTMANAGER,
    BLACKBOX,
    FAILED_CHECKS,
    GRACE_SECONDS,
    GRAFANA,
    MAX_ATTEMPTS,
    PROMETHEUS,
    RETRY_SECONDS,
    Health,
    Process,
    Scan,
    Step,
    Watchdog,
    WatchdogState,
    decide,
    idle_reason,
)
from infraportal.runtime_settings import DEFINITIONS
from infraportal.shared import keep
from infraportal.web import create_app

from ..conftest import base_env, load_settings_api, login

ROOT = Path(__file__).parent.parent.parent
PROM, AM, BB, GRAF = (
    "http://127.0.0.1:9090",
    "http://127.0.0.1:9093",
    "http://127.0.0.1:9115",
    "http://127.0.0.1:3000",
)


def bundle(**changes: object) -> MonitoringSettings:
    return replace(
        MonitoringSettings(
            config_dir="C:/daten/monitoring",
            prometheus_url=PROM,
            alertmanager_url=AM,
            scrape_url="http://127.0.0.1:8080/api/v1/monitoring/metrics",
        ),
        **changes,
    )


# --- Entscheidung ------------------------------------------------------------------------------


def test_a_service_counts_as_failed_after_two_checks_in_a_row() -> None:
    health, step = decide(Health(), up=False, now=0)
    assert (step, health.failures, health.attempts) == (Step.NONE, 1, 0)
    health, step = decide(health, up=False, now=60)
    assert (step, health.failures, health.attempts) == (Step.START, FAILED_CHECKS, 1)
    assert health.last_attempt == 60


def test_one_missed_check_is_forgotten_when_the_service_answers() -> None:
    health, _ = decide(Health(), up=False, now=0)
    health, step = decide(health, up=True, now=60)
    assert (health, step) == (Health(), Step.NONE)
    # Die Zählung beginnt von vorn: wieder zwei Prüfungen bis zum Start.
    health, step = decide(health, up=False, now=120)
    assert step is Step.NONE


def test_at_most_one_start_in_five_minutes() -> None:
    health = Health(failures=2, attempts=1, last_attempt=60)
    for now in (120, 180, 240, 300, 60 + RETRY_SECONDS - 1):
        health, step = decide(health, up=False, now=now)
        assert step is Step.NONE, now
    health, step = decide(health, up=False, now=60 + RETRY_SECONDS)
    assert (step, health.attempts, health.last_attempt) == (Step.START, 2, 60 + RETRY_SECONDS)


def test_after_three_starts_the_watchdog_gives_up_once_until_the_service_answers() -> None:
    health, now, steps = Health(), 0.0, []
    for _ in range(40):
        health, step = decide(health, up=False, now=now)
        if step is not Step.NONE:
            steps.append((step, now))
        now += 60
    assert steps == [
        (Step.START, 60),
        (Step.START, 60 + RETRY_SECONDS),
        (Step.START, 60 + 2 * RETRY_SECONDS),
        (Step.GIVE_UP, 60 + 3 * RETRY_SECONDS),
    ]
    assert (health.attempts, health.given_up) == (MAX_ATTEMPTS, True)
    health, step = decide(health, up=True, now=now)
    assert (health, step) == (Health(), Step.RECOVERED)


def test_a_skipped_attempt_does_not_count_but_slows_the_next_query() -> None:
    health, step = decide(Health(failures=1), up=False, now=100)
    assert step is Step.START
    health = health.skipped()
    assert (health.attempts, health.last_attempt) == (0, 100)
    assert decide(health, up=False, now=160)[1] is Step.NONE
    assert decide(health, up=False, now=100 + RETRY_SECONDS)[1] is Step.START


@pytest.mark.parametrize(
    ("platform", "bundle_on", "switch", "uptime", "active"),
    [
        ("win32", True, True, GRACE_SECONDS, True),
        ("linux", True, True, 9999, False),  # Docker: eigene Neustart-Regel der Container
        ("darwin", True, True, 9999, False),
        ("win32", False, True, 9999, False),
        ("win32", True, False, 9999, False),
        ("win32", True, True, GRACE_SECONDS - 1, False),  # Hochfahren, Update durch install.ps1
    ],
)
def test_when_the_watchdog_checks_at_all(
    platform: str, bundle_on: bool, switch: bool, uptime: float, active: bool
) -> None:
    reason = idle_reason(platform=platform, bundle=bundle_on, switch=switch, uptime=uptime)
    assert (reason == "") is active


def test_only_the_services_of_this_installation_are_watched() -> None:
    assert watchdog.watched(MonitoringSettings()) == ()
    assert [s for s, _ in watchdog.watched(bundle())] == [PROMETHEUS, ALERTMANAGER]
    full = bundle(blackbox_url=BB, grafana_url=GRAF, grafana_public_url="https://portal.example")
    assert watchdog.watched(full) == (
        (PROMETHEUS, PROM),
        (ALERTMANAGER, AM),
        (BLACKBOX, BB),
        (GRAFANA, GRAF),
    )


# --- Lauf mit Testdoubles ----------------------------------------------------------------------


class Tool:
    """Steht für die Aufgabenplanung; merkt sich jeden Aufruf."""

    def __init__(self, *, missing: tuple[str, ...] = (), problem: str = "") -> None:
        self.calls: list[tuple[str, str]] = []
        self.order: list[str] = []
        self.missing = missing
        self.problem = problem

    def exists(self, task: str) -> bool:
        self.calls.append(("exists", task))
        return task not in self.missing

    def start(self, task: str) -> str:
        self.calls.append(("start", task))
        self.order.append(f"start {task}")
        return self.problem

    @property
    def started(self) -> list[str]:
        return [task for call, task in self.calls if call == "start"]


class Bench:
    def __init__(
        self,
        tmp_path: Path,
        config: MonitoringSettings | None = None,
        *,
        platform: str = "win32",
        tool: Tool | None = None,
        processes: list[Process] | None = None,
        hidden: tuple[str, ...] = (),
    ) -> None:
        database = Database(tmp_path / "portal.sqlite3")
        database.migrate()
        self.audit = AuditLog(database)
        self.tool = tool or Tool()
        self.down: set[str] = set()
        self.probed: list[str] = []
        self.now = float(GRACE_SECONDS)
        self.state = WatchdogState(since=0.0)
        self.running = list(processes or [])
        self.hidden = hidden
        self.ended: list[Process] = []
        self.home = tmp_path / "portal" / "monitoring" / "grafana"
        self.home_known = True
        self.config = config or bundle()
        self.watchdog = self.build(self.config, platform)

    def build(self, config: MonitoringSettings, platform: str = "win32") -> Watchdog:
        return Watchdog(
            config,
            self.state,
            audit=self.audit,
            platform=platform,
            probe=self._probe,
            tasks=self.tool,
            clock=lambda: self.now,
            grafana_home=lambda: self.home if self.home_known else None,
            processes=self._processes,
            end=self._end,
        )

    def _probe(self, url: str) -> bool:
        self.probed.append(url)
        return url not in self.down

    def _processes(self, folder: Path) -> Scan:
        assert folder == self.home
        return Scan(tuple(self.running), self.hidden)

    def _end(self, process: Process) -> bool:
        self.ended.append(process)
        self.tool.order.append(f"end {process.pid}")
        self.running.remove(process)
        return True

    def tick(self, seconds: float = 60) -> str:
        summary = self.watchdog.run()
        self.now += seconds
        return summary

    def entries(self) -> list[tuple[str, str, str, str]]:
        return [(e.actor, e.action, e.target, e.outcome) for e in reversed(self.audit.entries())]


def test_a_dead_service_is_started_once_and_the_restart_is_recorded(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    assert bench.tick() == "2 Dienste geprüft, alle antworten"
    bench.down.add(AM)
    assert bench.tick() == "2 Dienste geprüft, ohne Antwort: Alertmanager"
    assert bench.tool.calls == []  # eine Prüfung ohne Antwort reicht nicht (kurzer Reload)
    bench.tick()
    assert bench.tool.calls == [
        ("exists", "infraportal-alertmanager"),
        ("start", "infraportal-alertmanager"),
    ]
    note = bench.state.notes["alertmanager"]
    assert (note.down, note.attempts, note.problem) == (True, 1, "")
    started = note.started_at
    assert started is not None
    assert bench.entries() == [
        (
            ACTOR_SYSTEM,
            "Monitoring-Dienst neu starten",
            "Alertmanager (Aufgabe infraportal-alertmanager), Versuch 1",
            "ok",
        )
    ]
    # Bis zur nächsten Antwort kein zweiter Aufruf innerhalb von fünf Minuten.
    bench.tick()
    bench.tick()
    assert bench.tool.started == ["infraportal-alertmanager"]
    bench.down.clear()
    assert bench.tick() == "2 Dienste geprüft, alle antworten"
    note = bench.state.notes["alertmanager"]
    assert (note.down, note.restarted_at, note.problem) == (False, started, "")
    assert bench.entries()[-1] == (
        ACTOR_SYSTEM,
        "Monitoring-Dienst läuft wieder",
        "Alertmanager (Aufgabe infraportal-alertmanager)",
        "ok",
    )
    # Der andere Dienst blieb unberührt.
    assert "prometheus" not in bench.state.health or bench.state.health["prometheus"] == Health()


def test_three_failed_starts_end_in_a_message_and_no_further_call(tmp_path: Path) -> None:
    tool = Tool(problem="schtasks.exe meldet 1: FEHLER: Zugriff verweigert")
    bench = Bench(tmp_path, tool=tool)
    bench.down.add(PROM)
    for _ in range(40):
        bench.tick()
    assert tool.started == ["infraportal-prometheus"] * MAX_ATTEMPTS
    note = bench.state.notes["prometheus"]
    assert note.given_up
    assert note.problem == "schtasks.exe meldet 1: FEHLER: Zugriff verweigert"
    outcomes = [(target, outcome) for _a, _b, target, outcome in bench.entries()]
    assert outcomes == [
        (
            f"Prometheus (Aufgabe infraportal-prometheus), Versuch {n}: "
            "schtasks.exe meldet 1: FEHLER: Zugriff verweigert",
            "gescheitert",
        )
        for n in (1, 2, 3)
    ] + [
        ("Prometheus (Aufgabe infraportal-prometheus): aufgegeben nach 3 Versuchen", "gescheitert")
    ]
    # Antwortet der Dienst wieder, beginnt alles von vorn und die Meldung ist weg.
    bench.down.clear()
    bench.tick()
    note = bench.state.notes["prometheus"]
    assert (note.given_up, note.problem, note.restarted_at) == (False, "", None)


def test_a_started_task_that_never_answers_is_reported_too(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.down.add(AM)
    for _ in range(40):
        bench.tick()
    assert len(bench.tool.started) == MAX_ATTEMPTS
    note = bench.state.notes["alertmanager"]
    assert note.given_up
    assert note.problem == "antwortet nach 3 Startversuchen weiter nicht"


def test_without_the_task_nothing_is_started_and_nothing_reported(tmp_path: Path) -> None:
    tool = Tool(missing=("infraportal-alertmanager",))
    bench = Bench(tmp_path, tool=tool)
    bench.down.add(AM)
    for _ in range(12):
        bench.tick()
    assert tool.started == []
    # Gefragt wird im Abstand der Versuche, nicht jede Minute.
    assert tool.calls == [("exists", "infraportal-alertmanager")] * 3
    assert bench.entries() == []
    note = bench.state.notes["alertmanager"]
    assert (note.problem, note.given_up, note.attempts) == ("", False, 0)


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_outside_windows_the_watchdog_does_nothing(tmp_path: Path, platform: str) -> None:
    bench = Bench(tmp_path, platform=platform)
    bench.down.update({PROM, AM})
    for _ in range(10):
        assert bench.tick() == "keine Prüfung: nur unter Windows"
    assert (bench.probed, bench.tool.calls, bench.entries()) == ([], [], [])
    assert (bench.state.health, bench.state.notes) == ({}, {})


def test_switched_off_the_watchdog_does_nothing_and_drops_old_messages(tmp_path: Path) -> None:
    bench = Bench(tmp_path, tool=Tool(problem="Zugriff verweigert"))
    bench.down.add(AM)
    for _ in range(3):
        bench.tick()
    assert bench.state.notes["alertmanager"].problem
    calls = list(bench.tool.calls)
    bench.watchdog = bench.build(bundle(watchdog=False))
    bench.probed.clear()
    for _ in range(10):
        assert bench.tick() == "keine Prüfung: abgeschaltet"
    assert (bench.probed, bench.tool.calls) == ([], calls)
    assert (bench.state.health, bench.state.notes) == ({}, {})


def test_right_after_the_start_of_the_portal_nothing_is_started(tmp_path: Path) -> None:
    """Beim Hochfahren starten alle Aufgaben zugleich, und install.ps1 hält die Dienste während
    eines Updates an und startet sie erst nach dem Portal."""
    bench = Bench(tmp_path)
    bench.now = 0.0
    bench.down.update({PROM, AM})
    for _ in range(GRACE_SECONDS // 60):
        assert bench.tick() == "keine Prüfung: wartet nach dem Start des Portals"
    assert (bench.probed, bench.tool.calls) == ([], [])
    # Danach gilt wieder: zwei Prüfungen, dann der Start.
    bench.tick()
    assert bench.tool.calls == []
    bench.tick()
    assert bench.tool.started == ["infraportal-prometheus", "infraportal-alertmanager"]


def test_without_the_bundle_nothing_is_checked(tmp_path: Path) -> None:
    bench = Bench(tmp_path, MonitoringSettings())
    assert bench.tick() == "keine Prüfung: Bündel nicht eingerichtet"
    assert bench.probed == []


# --- Grafana: liegen gebliebene Plugin-Prozesse --------------------------------------------------


def grafana_bundle() -> MonitoringSettings:
    return bundle(grafana_url=GRAF, grafana_public_url="https://portal.example/grafana")


def test_leftover_plugin_processes_are_ended_before_grafana_starts(tmp_path: Path) -> None:
    home = tmp_path / "portal" / "monitoring" / "grafana"
    plugins = [
        Process(4711, str(home / "data" / "plugins" / "eins" / "gpx_eins_windows_amd64.exe")),
        Process(4712, str(home / "data" / "plugins" / "zwei" / "gpx_zwei_windows_amd64.exe")),
    ]
    bench = Bench(tmp_path, grafana_bundle(), processes=plugins)
    bench.down.add(GRAF)
    bench.tick()
    bench.tick()
    assert bench.tool.order == ["end 4711", "end 4712", "start infraportal-grafana"]
    assert bench.ended == plugins


def test_a_running_grafana_is_neither_ended_nor_started_again(tmp_path: Path) -> None:
    """grafana.exe läuft, lauscht aber noch nicht (Migration nach einem Update) oder hängt."""
    home = tmp_path / "portal" / "monitoring" / "grafana"
    running = [
        Process(4700, str(home / "bin" / "grafana.exe")),
        Process(4711, str(home / "data" / "plugins" / "eins" / "gpx_eins_windows_amd64.exe")),
    ]
    bench = Bench(tmp_path, grafana_bundle(), processes=running)
    bench.down.add(GRAF)
    for _ in range(40):
        bench.tick()
    assert bench.ended == []
    assert bench.tool.started == []
    note = bench.state.notes["grafana"]
    assert note.given_up
    assert note.problem == "grafana.exe läuft, lauscht aber nicht; nicht neu gestartet"


def _watchdog_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == "infraportal.monitoring.watchdog" and "Grafana-Ordner" in record.message
    ]


def test_every_start_of_grafana_notes_what_the_watchdog_saw(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Seit 4.14.1. Beendet der Wächter nichts und schreibt er nichts, ließe sich nicht sagen, ob er
    den Ordner nicht fand oder die Prozesse nicht sah."""
    caplog.set_level(logging.INFO, logger="infraportal.monitoring.watchdog")
    bench = Bench(tmp_path, grafana_bundle())
    bench.down.add(GRAF)
    bench.tick()
    assert _watchdog_lines(caplog) == []  # ohne Startversuch keine Zeile
    bench.tick()
    assert _watchdog_lines(caplog) == [
        (logging.INFO, f"Wächter: 0 Prozesse aus dem Grafana-Ordner {bench.home} gefunden")
    ]
    # Bis zum nächsten Versuch (fünf Minuten) kommt keine weitere Zeile, je Ausfall höchstens drei.
    for _ in range(4):
        bench.tick()
    assert len(_watchdog_lines(caplog)) == 1
    for _ in range(40):
        bench.tick()
    assert len(_watchdog_lines(caplog)) == MAX_ATTEMPTS


def test_processes_the_portal_may_not_read_are_named_and_left_alone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="infraportal.monitoring.watchdog")
    hidden = ("gpx_eins_windows_amd64.exe (PID 4711, Fehler 5)", "grafana.exe (PID 4700, Fehler 5)")
    bench = Bench(tmp_path, grafana_bundle(), hidden=hidden)
    bench.down.add(GRAF)
    bench.tick()
    bench.tick()
    warnings = [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "lesen" in r.msg
    ]
    assert warnings == [
        "Wächter: 2 Prozesse mit einem Namen von Grafana darf das Portal nicht lesen; "
        "nicht beendet: " + ", ".join(hidden)
    ]
    assert bench.ended == []
    # Gestartet wird trotzdem: Eine noch laufende Aufgabe startet die Aufgabenplanung nicht doppelt.
    assert bench.tool.started == ["infraportal-grafana"]


def test_a_process_that_does_not_end_is_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="infraportal.monitoring.watchdog")
    home = tmp_path / "portal" / "monitoring" / "grafana"
    plugin = Process(4711, str(home / "data" / "plugins" / "eins" / "gpx_eins_windows_amd64.exe"))
    bench = Bench(tmp_path, grafana_bundle(), processes=[plugin])
    bench.watchdog = replace_end(bench, lambda process: False)
    bench.down.add(GRAF)
    bench.tick()
    bench.tick()
    assert _watchdog_lines(caplog) == [
        (logging.INFO, f"Wächter: 1 Prozesse aus dem Grafana-Ordner {home} gefunden"),
        (
            logging.WARNING,
            "Wächter: gpx_eins_windows_amd64.exe (PID 4711) aus dem Grafana-Ordner nicht beendet",
        ),
    ]


def replace_end(bench: Bench, end: Callable[[Process], bool]) -> Watchdog:
    built = bench.build(bench.config)
    built._end = end
    return built


def test_outside_the_package_the_watchdog_says_that_it_checked_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="infraportal.monitoring.watchdog")
    bench = Bench(tmp_path, grafana_bundle(), processes=[Process(1, "C:/x/gpx_eins.exe")])
    bench.home_known = False
    bench.down.add(GRAF)
    bench.tick()
    bench.tick()
    assert [text for _level, text in _watchdog_lines(caplog)] == [
        f"Wächter: kein Grafana-Ordner des Pakets neben {Path(sys.executable).parent}; "
        "liegen gebliebene Prozesse nicht geprüft"
    ]
    assert bench.ended == []
    assert bench.tool.started == ["infraportal-grafana"]


def test_names_of_grafana_only_serve_the_log() -> None:
    assert watchdog.looks_like_grafana("grafana.exe")
    assert watchdog.looks_like_grafana("GPX_Beispiel_windows_amd64.exe")
    assert not watchdog.looks_like_grafana("grafana-alt.exe")
    assert not watchdog.looks_like_grafana("python.exe")


def test_other_services_never_touch_processes(tmp_path: Path) -> None:
    bench = Bench(tmp_path, processes=[Process(1, "C:/irgendwo/prometheus.exe")])
    bench.down.update({PROM, AM})
    bench.tick()
    bench.tick()
    assert bench.ended == []


def test_only_paths_inside_the_folder_count() -> None:
    folder = Path("C:/Programme/portal/monitoring/grafana")
    inside = str(folder / "data" / "plugins" / "gpx_eins.exe")
    assert watchdog.is_under(inside, folder)
    assert watchdog.is_under(inside.upper(), folder) is (sys.platform == "win32")
    # Ein Nachbarordner mit gleichem Anfang im Namen gehört nicht dazu, der Name allein auch nicht.
    assert not watchdog.is_under(str(Path(str(folder) + "-alt") / "gpx_eins.exe"), folder)
    assert not watchdog.is_under(str(Path("C:/Programme/anderes/gpx_eins.exe")), folder)


# --- Aufruf des Windows-Werkzeugs -----------------------------------------------------------------


def test_the_command_is_built_from_fixed_names_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    tool = str(Path(r"C:\Windows") / "System32" / "schtasks.exe")
    assert watchdog.schtasks_command("/Run", "infraportal-alertmanager") == [
        tool,
        "/Run",
        "/TN",
        "infraportal-alertmanager",
    ]
    assert watchdog.schtasks_command("/Query", "infraportal-grafana")[1:] == [
        "/Query",
        "/TN",
        "infraportal-grafana",
    ]
    assert sorted(watchdog.TASK_NAMES) == [
        "infraportal-alertmanager",
        "infraportal-blackbox",
        "infraportal-grafana",
        "infraportal-prometheus",
    ]
    # Weder das Portal selbst noch irgendeine andere Aufgabe, und nur Abfragen und Starten.
    for task in ("infraportal", "infraportal-alertmanager & calc", r"\Microsoft\Windows\x", ""):
        with pytest.raises(ValueError, match="unbekannte Aufgabe"):
            watchdog.schtasks_command("/Run", task)
    for action in ("/End", "/Delete", "/Create", "/Change"):
        with pytest.raises(ValueError, match="unbekannter Aufruf"):
            watchdog.schtasks_command(action, "infraportal-alertmanager")


def test_the_tool_runs_without_a_shell_and_with_a_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[list[str], dict[str, object]]] = []
    answer = subprocess.CompletedProcess([], 1, b"", b"FEHLER: Zugriff verweigert.\r\n")

    def run(command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        seen.append((command, options))
        return answer

    monkeypatch.setattr(watchdog.subprocess, "run", run)
    tool = watchdog.Schtasks()
    assert tool.start("infraportal-alertmanager") == (
        "schtasks.exe meldet 1: FEHLER: Zugriff verweigert."
    )
    assert not tool.exists("infraportal-alertmanager")
    answer.returncode = 0
    assert tool.start("infraportal-alertmanager") == ""
    assert tool.exists("infraportal-alertmanager")
    for command, options in seen:
        assert command[0].lower().endswith("schtasks.exe")
        assert command[2:] == ["/TN", "infraportal-alertmanager"]
        assert not options.get("shell")
        assert options["timeout"] == watchdog.TOOL_TIMEOUT
        assert options["stdin"] is subprocess.DEVNULL
        assert options["check"] is False


def test_a_hanging_or_missing_tool_is_a_failed_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(command: list[str], **options: object) -> None:
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(watchdog.subprocess, "run", hang)
    assert watchdog.Schtasks().start("infraportal-prometheus") == (
        "schtasks.exe meldet -1: schtasks.exe antwortet nicht (30 s)"
    )

    def gone(command: list[str], **options: object) -> None:
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(watchdog.subprocess, "run", gone)
    problem = watchdog.Schtasks().start("infraportal-prometheus")
    assert problem == "schtasks.exe meldet -1: schtasks.exe nicht aufrufbar (FileNotFoundError)"


def test_output_is_shortened_to_one_line() -> None:
    text = watchdog.short_output(b"FEHLER:\r\n  Zugriff   verweigert.\r\n" + b"x" * 500)
    assert text.startswith("FEHLER: Zugriff verweigert. xxx")
    assert len(text) == watchdog.OUTPUT_LIMIT
    assert "\n" not in text


def test_a_closed_port_counts_as_not_answering() -> None:
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        assert watchdog.port_open(f"http://127.0.0.1:{port}")
    assert not watchdog.port_open(f"http://127.0.0.1:{port}", timeout=3)
    assert not watchdog.port_open("")


# --- Windows: echte Prozesse (eigene Kopien von ping.exe, keine Aufgabe) --------------------------

needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="nur unter Windows prüfbar")


@needs_windows
def test_only_programs_from_the_folder_are_found_and_ended(tmp_path: Path) -> None:
    system32 = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32"
    home = tmp_path / "portal" / "monitoring" / "grafana"
    (home / "data" / "plugins").mkdir(parents=True)
    plugin = home / "data" / "plugins" / "gpx_beispiel.exe"
    shutil.copy2(system32 / "ping.exe", plugin)
    other = tmp_path / "portal" / "monitoring" / "grafana-alt"
    other.mkdir()
    neighbour = other / "gpx_beispiel.exe"
    shutil.copy2(system32 / "ping.exe", neighbour)
    running = [
        subprocess.Popen(  # noqa: S603 - eigene Kopie von ping.exe, feste Argumente
            [str(exe), "-n", "120", "127.0.0.1"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for exe in (plugin, neighbour)
    ]
    try:
        scan = watchdog.scan_folder(home)
        found = scan.found
        assert [(p.pid, os.path.normcase(p.path)) for p in found] == [
            (running[0].pid, os.path.normcase(str(plugin)))
        ]
        # Beide Kopien sind lesbar; der Name allein macht keinen Prozess zum Fund.
        assert (scan.hidden, scan.problem) == ((), "")
        # Stimmt der Pfad nicht mehr (Prozessnummer neu vergeben), wird nichts beendet.
        assert not watchdog.end_process(Process(running[1].pid, str(plugin)))
        assert running[1].poll() is None
        assert watchdog.end_process(found[0])
        assert running[0].wait(timeout=10) is not None
        assert running[1].poll() is None
        assert watchdog.scan_folder(home).found == ()
        # Sich selbst beendet das Portal nie.
        assert not watchdog.end_process(Process(os.getpid(), sys.executable))
    finally:
        for process in running:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


@needs_windows
def test_a_process_whose_path_is_not_readable_is_reported_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die Namen kommen aus der Prozessliste, der Pfad erst aus dem geöffneten Prozess. Lässt
    sich der Pfad nicht lesen (hier: Der Prozess ist schon beendet), nennt ihn die Liste
    ``hidden``, wenn er wie Grafana heißt, und sonst nicht."""
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=30)
    real = watchdog._process_names(watchdog._kernel32())
    assert real is not None
    assert any(pid == os.getpid() and name.lower().endswith(".exe") for pid, name in real)
    names = [(gone.pid, "gpx_beispiel_windows_amd64.exe"), (gone.pid, "anderes.exe")]
    monkeypatch.setattr(watchdog, "_process_names", lambda kernel32: names)
    scan = watchdog.scan_folder(tmp_path)
    assert scan.found == ()
    assert len(scan.hidden) == 1
    assert scan.hidden[0].startswith(f"gpx_beispiel_windows_amd64.exe (PID {gone.pid}, ")
    assert "Fehler " in scan.hidden[0]
    monkeypatch.setattr(watchdog, "_process_names", lambda kernel32: None)
    assert watchdog.scan_folder(tmp_path).problem.startswith("Prozessliste nicht lesbar")


def test_the_grafana_folder_is_only_known_inside_the_windows_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = tmp_path / "portal" / "python" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(python))
    assert watchdog.bundled_grafana_home() is None
    grafana = tmp_path / "portal" / "monitoring" / "grafana" / "bin" / "grafana.exe"
    grafana.parent.mkdir(parents=True)
    grafana.write_bytes(b"")
    assert watchdog.bundled_grafana_home() == (tmp_path / "portal" / "monitoring" / "grafana")


# --- Einstellung, Seite, Info, Doku ---------------------------------------------------------------


def test_the_switch_is_on_by_default_and_can_be_turned_off() -> None:
    assert load_monitoring_settings({}).watchdog is True
    assert load_monitoring_settings({"MONITORING_WATCHDOG": "false"}).watchdog is False
    definition = next(d for d in DEFINITIONS if d.key == "MONITORING_WATCHDOG")
    assert (definition.kind, definition.default, definition.app) == ("bool", "true", "monitoring")
    assert JOB_TITLES[JOB_BUNDLE_WATCHDOG] == "Wächter der Monitoring-Dienste (nur Windows)"


def _client(tmp_path: Path) -> TestClient:
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:9",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:9",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:8090/api/v1/monitoring/metrics",
    }
    return TestClient(create_app(load_settings_api(env), start_scheduler=False))


def test_the_status_page_shows_what_the_watchdog_did(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchdog, "view", functools.partial(watchdog.view, platform="win32"))
    with _client(tmp_path) as client:
        assert login(client).status_code == 303
        page = client.get("/monitoring/status")
        assert page.status_code == 200
        assert "Wächter der Dienste" in page.text
        # Derselbe Zustand, den die Anwendung hält (überlebt ihren Neuaufbau).
        state = keep(tmp_path / "portal.sqlite3", "monitoring.watchdog", WatchdogState)
        tool = Tool()
        # Eine Sekunde Abstand: (300 + since) - since ergibt gerundet manchmal knapp unter 300.
        clock = [GRACE_SECONDS + 1.0 + state.since]
        down = {"http://127.0.0.1:9"}
        runner = Watchdog(
            bundle(prometheus_url="http://127.0.0.1:9", alertmanager_url="http://127.0.0.1:9"),
            state,
            platform="win32",
            probe=lambda url: url not in down,
            tasks=tool,
            clock=lambda: clock[0],
            grafana_home=lambda: None,
        )
        for _ in range(2):
            runner.run()
            clock[0] += 60
        page = client.get("/monitoring/status").text
        assert "antwortet nicht; Aufgabe am " in page
        assert "(Versuch 1 von 3)" in page
        down.clear()
        runner.run()
        assert "von selbst neu gestartet" in client.get("/monitoring/status").text
        # Scheitert der Start, steht der Grund da.
        tool.problem = "schtasks.exe meldet 1: FEHLER: Zugriff verweigert."
        down.add("http://127.0.0.1:9")
        for _ in range(2):
            clock[0] += 60
            runner.run()
        page = client.get("/monitoring/status").text
        # Der Schlusspunkt der Ausgabe fällt weg, sonst stünde vor dem Zusatz ein doppelter Punkt.
        assert "FEHLER: Zugriff verweigert (Versuch 1 von 3)" in page
        assert "verweigert. (" not in page
        assert "verweigert.." not in page


def test_under_docker_the_status_page_says_nothing_about_a_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watchdog, "view", functools.partial(watchdog.view, platform="linux"))
    with _client(tmp_path) as client:
        assert login(client).status_code == 303
        page = client.get("/monitoring/status")
        assert page.status_code == 200
        assert "Wächter der Dienste" not in page.text


def test_the_watchdog_only_runs_on_windows() -> None:
    lifespan = (ROOT / "src" / "infraportal" / "web" / "lifespan.py").read_text(encoding="utf-8")
    start = lifespan.index("run_watchdog(apps.monitoring.state.watchdog, database)")
    assert 'if sys.platform == "win32":' in lifespan[start - 400 : start]


def test_the_documentation_describes_the_watchdog() -> None:
    text = (ROOT / "docs" / "monitoring.md").read_text(encoding="utf-8")
    assert "### Wächter der Dienste unter Windows (seit 4.13.0)" in text
    assert "MONITORING_WATCHDOG" in text
    for service in watchdog.SERVICES:
        assert f"`{service.task}`" in text
    # Seit 4.14.1: Plugin-Prozesse enden mit grafana.exe; der Wächter notiert, was er sah.
    assert "Seit 4.14.1\n  enden sie mit `grafana.exe`" in text
    assert "darf das Portal nicht lesen" in text

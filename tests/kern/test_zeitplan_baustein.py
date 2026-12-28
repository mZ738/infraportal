"""Der gemeinsame Baustein der Hintergrundschleifen (``jobs.run_periodic``).

Geprüft wird ohne zu warten: ``asyncio.sleep`` ist ersetzt und zeichnet die Wartezeiten auf. So
halten die Tests zugleich fest, dass Startzeitpunkt und Takt jeder Schleife bleiben, wie sie
vor dem Umbau waren.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections.abc import Callable, Coroutine, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.adwatch.sync import run_watch_scheduler
from infraportal.automic.sync import run_automic_scheduler
from infraportal.certificates.monitoring import run_monitor_scheduler
from infraportal.certificates.tickets import run_ticket_scheduler
from infraportal.db import Database
from infraportal.devopsreminder import run_reminder_scheduler
from infraportal.docs.review import run_review_scheduler
from infraportal.firewall import portcheck
from infraportal.firewall.portcheck import run_portcheck_scheduler
from infraportal.jobs import (
    JOB_ALERT_MEMORY,
    JOB_AVAILABILITY,
    JOB_BACKUP,
    JOB_DOCS_REVIEW,
    JOB_MATURITY,
    JOB_SOFTWARE,
    JOB_TICKET_ITEMS,
    JOB_TITLES,
    last_runs,
    log_failure,
    run_if_due,
    run_periodic,
)
from infraportal.licenses.sync import run_license_scheduler
from infraportal.monitoring import availability
from infraportal.monitoring.alertmanager import BundleError
from infraportal.monitoring.alertmemory import AlertMemory, run_alert_memory
from infraportal.software.scanner import run_software_scheduler
from infraportal.systems.inventory import run_inventory_scheduler, run_state_scheduler
from infraportal.systems.maturity import Summary
from infraportal.tasks.expiry import run_expiry_scheduler
from infraportal.tasks.notify import run_daily_scheduler
from infraportal.tasks.ticketsync import run_ticket_sync
from infraportal.ticketboard.sync import run_board_scheduler
from infraportal.vulnerabilities.sync import run_vulnerability_scheduler
from infraportal.web.lifespan import _record_maturity

from ..conftest import base_env, load_settings_api, login, make_client

LOGGER = "infraportal.test.zeitplan"
log = logging.getLogger(LOGGER)
SECRET = "passwort=streng-geheim"


class StopError(Exception):
    """Beendet die Schleife im ersetzten ``asyncio.sleep``."""


@pytest.fixture
def database(tmp_path: Path) -> Database:
    found = Database(tmp_path / "portal.sqlite3")
    found.migrate()
    return found


def drive(
    monkeypatch: pytest.MonkeyPatch, loop: Coroutine[Any, Any, None], *, sleeps: int
) -> list[float]:
    """Lässt die Schleife laufen, bis sie zum ``sleeps``-ten Mal warten will; liefert die
    Wartezeiten, die sie verlangt hat. Gewartet wird nie."""
    asked: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        asked.append(seconds)
        if len(asked) >= sleeps:
            raise StopError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(StopError):
        asyncio.run(loop)
    return asked


# --- der Baustein ----------------------------------------------------------------------------


def test_a_run_is_recorded_with_its_summary(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    where: list[str] = []

    def run() -> int:
        where.append(threading.current_thread().name)
        return 7

    asked = drive(
        monkeypatch,
        run_periodic(
            JOB_MATURITY,
            run,
            interval=3600,
            first_delay=180,
            log=log,
            database=database,
            summary=lambda found: f"{found} Server",
        ),
        sleeps=3,
    )
    assert asked == [180, 3600, 3600]
    assert len(where) == 2
    assert threading.main_thread().name not in where  # nie im Event-Loop
    last = last_runs(database)[JOB_MATURITY]
    assert (last.ok, last.summary) == (True, "7 Server")


def test_without_first_delay_the_run_starts_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[int] = []
    asked = drive(
        monkeypatch,
        run_periodic(JOB_BACKUP, lambda: runs.append(1), interval=60, log=log),
        sleeps=1,
    )
    assert (asked, runs) == ([60], [1])


def test_an_exception_is_logged_once_and_recorded_by_type_only(
    database: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    runs = 0

    def run() -> int:
        nonlocal runs
        runs += 1
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        drive(
            monkeypatch,
            run_periodic(JOB_MATURITY, run, interval=60, log=log, database=database, summary=str),
            sleeps=2,
        )
    assert runs == 2  # der Fehler hat die Schleife nicht beendet
    assert [r.levelno for r in caplog.records] == [logging.ERROR] * 2
    for record in caplog.records:  # Typ und Codestellen, nie die Meldung
        assert re.fullmatch(
            r"Zeitplan Reifegrad des Tages: Lauf fehlgeschlagen \(RuntimeError\),"
            r" jobs\.py:\d+ > test_zeitplan_baustein\.py:\d+",
            record.getMessage(),
        )
    assert all(record.exc_info is None for record in caplog.records)
    last = last_runs(database)[JOB_MATURITY]
    assert (last.ok, last.summary) == (False, "RuntimeError")
    assert SECRET not in caplog.text


def test_an_expected_exception_keeps_its_message_and_its_level(
    database: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def run() -> int:
        raise BundleError("Prometheus antwortet mit HTTP 503")

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        drive(
            monkeypatch,
            run_periodic(
                JOB_AVAILABILITY,
                run,
                interval=60,
                log=log,
                database=database,
                summary=str,
                expected=(BundleError,),
            ),
            sleeps=1,
        )
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.WARNING,
            "Zeitplan Verfügbarkeit je Tag: Lauf fehlgeschlagen"
            " (BundleError: Prometheus antwortet mit HTTP 503)",
        )
    ]
    last = last_runs(database)[JOB_AVAILABILITY]
    assert (last.ok, last.summary) == (False, "BundleError: Prometheus antwortet mit HTTP 503")


def test_without_a_database_the_loop_records_nothing(
    database: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Viele Läufe halten sich selbst fest und lesen ihre Fälligkeit aus dem Eintrag."""
    results = iter([None, RuntimeError("x")])

    def run() -> None:
        found = next(results)
        if found is not None:
            raise found

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        drive(monkeypatch, run_periodic(JOB_BACKUP, run, interval=60, log=log), sleeps=2)
    assert last_runs(database) == {}
    (line,) = [r.getMessage() for r in caplog.records]
    assert line.startswith("Zeitplan Backup: Lauf fehlgeschlagen (RuntimeError), jobs.py:")


def test_a_failing_summary_does_not_end_the_loop(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def summary(found: int) -> str:
        raise ValueError(found)

    asked = drive(
        monkeypatch,
        run_periodic(
            JOB_MATURITY, lambda: 1, interval=60, log=log, database=database, summary=summary
        ),
        sleeps=2,
    )
    assert asked == [60, 60]
    assert last_runs(database)[JOB_MATURITY].summary == "ValueError"


def test_cancelling_ends_the_loop_while_it_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[int] = []

    async def main() -> None:
        waiting = asyncio.Event()

        async def fake_sleep(seconds: float) -> None:
            waiting.set()
            await asyncio.Event().wait()  # bis zum Abbruch

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        task = asyncio.create_task(
            run_periodic(JOB_BACKUP, lambda: runs.append(1), interval=60, log=log)
        )
        await waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()

    asyncio.run(main())
    assert runs == [1]


def test_cancelling_ends_the_loop_while_a_run_is_in_its_thread(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    started = threading.Event()
    release = threading.Event()

    def run() -> int:
        started.set()
        release.wait(10)
        return 1

    async def main() -> None:
        task = asyncio.create_task(
            run_periodic(JOB_MATURITY, run, interval=60, log=log, database=database, summary=str)
        )
        await asyncio.to_thread(started.wait, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        asyncio.run(main())
    assert caplog.records == []  # ein Abbruch ist kein Fehler des Laufs


def test_log_failure_names_the_job_by_its_title(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert log_failure(log, JOB_BACKUP, OSError(SECRET)) == "OSError"
        assert log_failure(log, "unbekannt", KeyError("x")) == "KeyError"
    assert [r.getMessage() for r in caplog.records] == [
        "Zeitplan Backup: Lauf fehlgeschlagen (OSError)",
        "Zeitplan unbekannt: Lauf fehlgeschlagen (KeyError)",
    ]


def test_run_if_due_runs_only_what_is_due() -> None:
    class Sync:
        def __init__(self, due: bool) -> None:
            self._due = due
            self.runs = 0

        def due(self) -> bool:
            return self._due

        def run(self) -> None:
            self.runs += 1

    idle, busy = Sync(False), Sync(True)
    run_if_due(idle)
    run_if_due(busy)
    assert (idle.runs, busy.runs) == (0, 1)


# --- Start und Takt der umgestellten Schleifen -------------------------------------------------


class FakeService:
    """Steht für jeden Dienst, den eine Schleife aufruft; zählt die Aufrufe."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _call(self, name: str) -> None:
        self.calls.append(name)

    def due(self) -> bool:
        self._call("due")
        return True

    def lock_due(self) -> bool:
        return False

    def run(self) -> None:
        self._call("run")

    def run_once(self) -> None:
        self._call("run_once")

    def run_state_once(self) -> None:
        self._call("run_state_once")

    def run_due(self) -> None:
        self._call("run_due")

    def prune_history(self) -> None:
        self._call("prune_history")


TIMING: dict[str, tuple[Callable[[Any], Coroutine[Any, Any, None]], list[float], list[str]]] = {
    "adwatch": (run_watch_scheduler, [150, 60], ["due", "run"]),
    "automic": (run_automic_scheduler, [60, 30], ["due", "run"]),
    "licenses": (run_license_scheduler, [90, 60], ["due", "run", "prune_history"]),
    "ticketboard": (run_board_scheduler, [90, 60], ["due", "run"]),
    "vulnerabilities": (run_vulnerability_scheduler, [120, 60], ["due", "run"]),
    "certificates-monitor": (run_monitor_scheduler, [900], ["run_once"]),
    "certificates-tickets": (lambda s: run_ticket_scheduler(s, 45), [2700], ["run_once"]),
    "inventory": (run_inventory_scheduler, [900], ["run_once"]),
    "inventory-state": (run_state_scheduler, [60], ["run_state_once"]),
    "devops-reminder": (run_reminder_scheduler, [3600], ["run_due"]),
    "tasks-daily": (run_daily_scheduler, [60], ["run_due"]),
    "tasks-expiry": (run_expiry_scheduler, [150, 3600], ["run_due"]),
}


@pytest.mark.parametrize("name", sorted(TIMING))
def test_start_and_interval_of_each_loop_stay(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    scheduler, expected, calls = TIMING[name]
    service = FakeService()
    asked = drive(monkeypatch, scheduler(service), sleeps=len(expected))
    assert asked == expected
    assert service.calls == calls


@pytest.mark.parametrize(("hour", "calls"), [(2, ["run_once"]), (12, [])])
def test_the_port_check_runs_only_at_night(
    hour: int, calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(portcheck, "utc_now", lambda: datetime(2026, 1, 15, hour, tzinfo=UTC))
    assert hour in portcheck.NIGHT_HOURS or not calls
    service: Any = FakeService()
    asked = drive(monkeypatch, run_portcheck_scheduler(service, UTC), sleeps=1)
    assert asked == [900]
    assert service.calls == calls


# --- neu auf der Seite Info --------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[tuple[TestClient, Database]]:
    settings = load_settings_api(base_env(tmp_path))
    with make_client(settings) as client:
        login(client)
        yield client, Database(settings.database_path)


def info_row(client: TestClient, job: str) -> tuple[str, bool]:
    """Ergebnis der Zeile eines Laufs auf der Seite Info und ob es als Fehler hervorgehoben ist."""
    page = client.get("/info")
    assert page.status_code == 200
    row = re.search(
        rf"<td>{re.escape(JOB_TITLES[job])}</td>\s*<td>[^<]+</td>\s*<td>(.*?)</td>", page.text
    )
    assert row is not None, f"{JOB_TITLES[job]} fehlt oder ist noch nicht gelaufen"
    text = row.group(1)
    return re.sub(r"</?strong>", "", text), text.startswith("<strong>")


class FakeScanner:
    def __init__(self, ran: bool) -> None:
        self._ran = ran

    def run(self) -> bool:
        return self._ran

    def product_count(self) -> int:
        return 4


class FakeTicketSync:
    def run(self) -> list[int]:
        return [3, 9]


def test_info_lists_the_new_jobs_before_their_first_run(
    portal: tuple[TestClient, Database],
) -> None:
    client, _ = portal
    page = client.get("/info").text
    for job in (
        JOB_MATURITY,
        JOB_SOFTWARE,
        JOB_ALERT_MEMORY,
        JOB_AVAILABILITY,
        JOB_TICKET_ITEMS,
        JOB_DOCS_REVIEW,
    ):
        assert re.search(
            rf"<td>{re.escape(JOB_TITLES[job])}</td>\s*<td class=\"muted\">noch nicht gelaufen",
            page,
        )


def test_info_shows_the_maturity_run(
    portal: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = portal
    found = Summary(servers=12, rated=9, average=71, bands={}, checks=[])
    asked = drive(monkeypatch, _record_maturity(lambda: found, database), sleeps=2)
    assert asked == [180, 3600]
    assert info_row(client, JOB_MATURITY) == ("12 Server, 9 bewertet", False)


@pytest.mark.parametrize(
    ("ran", "text"),
    [(True, "4 Produkte eingelesen"), (False, "übersprungen, ein Lauf läuft schon")],
)
def test_info_shows_the_software_scan(
    ran: bool, text: str, portal: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = portal
    scanner: Any = FakeScanner(ran)
    asked = drive(monkeypatch, run_software_scheduler(scanner, 24, database), sleeps=2)
    assert asked == [60, 86400]
    assert info_row(client, JOB_SOFTWARE) == (text, False)


def test_info_shows_the_alert_memory(
    portal: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = portal
    asked = drive(
        monkeypatch, run_alert_memory(AlertMemory(database), lambda: [], database), sleeps=1
    )
    assert asked == [60]
    assert info_row(client, JOB_ALERT_MEMORY) == ("0 Alarme aktiv", False)


def test_info_shows_an_unreachable_alertmanager_quietly(
    portal: tuple[TestClient, Database],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, database = portal

    def alerts() -> list[Any]:
        raise BundleError("Alertmanager nicht erreichbar (URLError)")

    with caplog.at_level(logging.INFO, logger="infraportal.monitoring.alertmemory"):
        drive(monkeypatch, run_alert_memory(AlertMemory(database), alerts, database), sleeps=1)
    assert [r for r in caplog.records if r.name == "infraportal.monitoring.alertmemory"] == []
    assert info_row(client, JOB_ALERT_MEMORY) == (
        "BundleError: Alertmanager nicht erreichbar (URLError)",
        True,
    )


def test_info_shows_the_availability_run(
    portal: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = portal
    monkeypatch.setattr(availability, "run_due", lambda repository, query, zone: 2)
    repository = availability.AvailabilityRepository(database)
    query: Any = object()
    asked = drive(
        monkeypatch,
        availability.run_availability_scheduler(
            repository, lambda: query, ZoneInfo("Europe/Berlin"), database
        ),
        sleeps=2,
    )
    assert asked == [300, 1800]
    assert info_row(client, JOB_AVAILABILITY) == ("2 Tag(e) berechnet", False)


def test_info_shows_the_ticket_item_sync(
    portal: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = portal
    sync: Any = FakeTicketSync()
    asked = drive(monkeypatch, run_ticket_sync(sync, database), sleeps=2)
    assert asked == [300, 300]  # wie bisher: erst warten, dann abgleichen
    assert info_row(client, JOB_TICKET_ITEMS) == ("2 Aufgaben geändert", False)


def test_info_shows_the_review_run_and_its_failure_without_the_message(
    portal: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = portal
    asked = drive(monkeypatch, run_review_scheduler(lambda: 3, database), sleeps=2)
    assert asked == [120, 3600]
    assert info_row(client, JOB_DOCS_REVIEW) == ("3 Aufgaben zur Prüfung angelegt", False)

    def broken() -> int:
        raise OSError(SECRET)

    drive(monkeypatch, run_review_scheduler(broken, database), sleeps=2)
    assert info_row(client, JOB_DOCS_REVIEW) == ("OSError", True)
    assert SECRET not in client.get("/info").text

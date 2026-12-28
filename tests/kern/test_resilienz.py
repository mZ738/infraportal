"""Resilienz: Backup-Zeitplan, DNS-Pool, abgebrochene Antworten.

Kein Netz: Resolver und ``urllib`` sind ersetzt.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import logging
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from infraportal import backup as backup_module
from infraportal import dnslookup
from infraportal.automic import client as automic_client
from infraportal.backup import BackupSettings, run_backup_scheduler
from infraportal.db import Database
from infraportal.integrations.azuredevops import licensing as licenses_azdo
from infraportal.monitoring import alertmanager, availability, generate, grafana
from infraportal.monitoring.alertmanager import AlertmanagerClient, BundleError
from infraportal.notifications import delivery
from infraportal.vulnerabilities import client as vulnerabilities_client

# --- R7 --------------------------------------------------------------------------------------


def test_backup_scheduler_survives_an_unreadable_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def newest(directory: Path) -> None:
        calls.append("newest")
        if len(calls) == 1:
            raise PermissionError("Zugriff verweigert")

    def run_backup(*_args: object) -> None:
        calls.append("backup")

    monkeypatch.setattr(backup_module, "newest_backup", newest)
    monkeypatch.setattr(backup_module, "run_backup", run_backup)
    monkeypatch.setattr(backup_module, "_RETRY_SECONDS", 0.01)
    settings = BackupSettings(directory=tmp_path / "backup", keep=2, interval_hours=24)

    async def scenario() -> None:
        task = asyncio.create_task(
            run_backup_scheduler(
                Database(tmp_path / "portal.sqlite3"), tmp_path / "portal.sqlite3", settings
            )
        )
        for _ in range(200):
            await asyncio.sleep(0.01)
            if "backup" in calls or task.done():
                break
        # Bis 3.70.1 endete der Zeitplan hier still mit dem PermissionError.
        assert not task.done(), task.exception()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert calls[:3] == ["newest", "newest", "backup"]


# --- R8 --------------------------------------------------------------------------------------


def test_dns_lookups_still_work_while_several_resolvers_hang(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(dnslookup, "TIMEOUT_SECONDS", 0.1)
    release = threading.Event()

    def hanging(name: str) -> tuple[str, ...]:
        release.wait(10)
        return ()

    try:
        with caplog.at_level(logging.WARNING, logger="infraportal.dnslookup"):
            # Acht hängende Auflösungen: Bis 3.70.1 (4 Threads) war der Pool damit voll.
            for index in range(8):
                result = dnslookup.lookup(f"haengt{index}.example.test", resolver=hanging)
                assert result.reason == "Zeitüberschreitung"
            found = dnslookup.lookup("frei.example.test", resolver=lambda _: ("192.0.2.1",))
        assert found.addresses == ("192.0.2.1",)
        assert "haengt0.example.test ohne Antwort" in caplog.text
    finally:
        release.set()


# --- R10 -------------------------------------------------------------------------------------


def _incomplete(*_args: object, **_kwargs: object) -> None:
    raise http.client.IncompleteRead(b"abgebr", 100)


class _Opener:
    open = staticmethod(_incomplete)


@pytest.mark.parametrize(
    ("call", "error"),
    [
        (
            lambda: automic_client._send("GET", "https://a.example.test/", {}, None, 1, True),
            automic_client.AutomicError,
        ),
        (
            lambda: vulnerabilities_client._send("https://s.example.test/", {}, b"", 1, True),
            vulnerabilities_client.SecurityCenterError,
        ),
        (
            lambda: licenses_azdo._send("https://d.example.test/", {}, 1, None),
            licenses_azdo.AzdoLookupError,
        ),
        (
            lambda: AlertmanagerClient("http://am.example.test")._call("GET", "/api/v2/alerts"),
            BundleError,
        ),
        (
            lambda: availability.prometheus_range("http://p.example.test", None)("up", 0, 1),
            BundleError,
        ),
        # Weitere abgebrochene Antworten, bis 3.70.2 ungefangen:
        (
            lambda: delivery.post_json("http://h.example.test/hook", {"a": 1}),
            delivery.DeliveryError,
        ),
        (lambda: alertmanager.probe_results("http://p.example.test"), BundleError),
        (lambda: alertmanager.prometheus_state("http://p.example.test"), BundleError),
    ],
)
def test_a_cut_off_answer_is_reported_like_an_unreachable_server(
    monkeypatch: pytest.MonkeyPatch, call: Callable[[], object], error: type[Exception]
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", _incomplete)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: _Opener())
    # Bis 3.70.1 ging IncompleteRead (kein OSError) ungefangen bis zur Oberfläche durch.
    with pytest.raises(error, match="IncompleteRead"):
        call()


def test_a_cut_off_reload_answer_is_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: _Opener())
    assert generate.reload("http://p.example.test") == "nicht erreichbar (IncompleteRead)"


def test_a_cut_off_grafana_answer_is_a_state_not_an_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rest von R10: Zustand und Startzeit von Grafana lesen die Antwort ohne ``_api``."""
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: _Opener())
    monkeypatch.setattr(grafana, "_admin_headers", lambda *_: {})
    settings: Any = SimpleNamespace(grafana_local_url="http://g.example.test")
    assert grafana.health(settings).error == "nicht erreichbar (IncompleteRead)"
    assert grafana._started_at(settings, 1) is None

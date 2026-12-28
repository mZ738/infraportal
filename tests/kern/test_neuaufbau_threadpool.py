"""Der Neuaufbau der Anwendung hält den Event-Loop nicht an.

„Anwendungen speichern“, jede gespeicherte Einstellung und „portal.env neu einlesen“ bauen alle
Anwendungen neu (``PortalHost.reload``). Bis 3.71.0 liefen ``resolve_settings`` und
``create_app`` im Event-Loop, danach der Lifespan mit ``migrate()``: Solange stand jede andere
Anfrage. Seit dem Umbau läuft beides im Threadpool, und die bisherige Anwendung beantwortet
Anfragen, bis die neue bereit ist.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import host as host_module
from infraportal.db import Database
from infraportal.host import PortalHost

from ..conftest import base_env


def _where() -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return "thread"
    return "loop"


def _client(tmp_path: Path) -> TestClient:
    host = PortalHost(base_env(tmp_path), start_scheduler=False)
    return TestClient(host, base_url="https://portal.example.test")


def test_reload_builds_and_migrates_outside_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []
    real_resolve, real_create, real_migrate = (
        host_module.resolve_settings,
        host_module.create_app,
        Database.migrate,
    )

    def resolve(*args: object, **kwargs: object) -> object:
        seen.append(("resolve_settings", _where()))
        return real_resolve(*args, **kwargs)  # type: ignore[arg-type]

    def create(*args: object, **kwargs: object) -> object:
        seen.append(("create_app", _where()))
        return real_create(*args, **kwargs)  # type: ignore[arg-type]

    def migrate(self: Database) -> None:
        seen.append(("migrate", _where()))
        real_migrate(self)

    monkeypatch.setattr(host_module, "resolve_settings", resolve)
    monkeypatch.setattr(host_module, "create_app", create)
    monkeypatch.setattr(Database, "migrate", migrate)
    with _client(tmp_path) as client:
        host = client.app
        assert isinstance(host, PortalHost)
        seen.clear()
        client.portal.call(host.reload)  # type: ignore[union-attr]
    # ``resolve_settings`` migriert selbst schon einmal (Einstellungen liegen in der Datenbank).
    assert {name for name, _ in seen} == {"resolve_settings", "create_app", "migrate"}
    assert [name for name, where in seen if where != "thread"] == []


def test_requests_are_answered_while_the_apps_are_rebuilt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die bisherige Anwendung antwortet weiter, solange die neue entsteht."""
    release = threading.Event()
    building = threading.Event()
    built = threading.Event()
    real_create = host_module.create_app

    def slow_create(*args: object, **kwargs: object) -> object:
        building.set()
        release.wait(5)
        try:
            return real_create(*args, **kwargs)  # type: ignore[arg-type]
        finally:
            built.set()

    with _client(tmp_path) as client:
        host = client.app
        assert isinstance(host, PortalHost)
        before = host._app
        monkeypatch.setattr(host_module, "create_app", slow_create)
        portal = client.portal
        assert portal is not None
        future = portal.start_task_soon(host.reload)
        assert building.wait(5)
        answered_during_build = client.get("/login").status_code == 200 and not built.is_set()
        release.set()
        future.result(10)
        assert answered_during_build
        assert host._app is not before


def test_two_reloads_never_build_at_the_same_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die Sperre in ``reload`` hält zwei Neuaufbauten auseinander, auch im Threadpool."""
    active = 0
    most = 0
    guard = threading.Lock()
    real_create = host_module.create_app

    def counted(*args: object, **kwargs: object) -> object:
        nonlocal active, most
        with guard:
            active += 1
            most = max(most, active)
        try:
            threading.Event().wait(0.2)
            return real_create(*args, **kwargs)  # type: ignore[arg-type]
        finally:
            with guard:
                active -= 1

    with _client(tmp_path) as client:
        host = client.app
        assert isinstance(host, PortalHost)
        monkeypatch.setattr(host_module, "create_app", counted)
        portal = client.portal
        assert portal is not None
        first = portal.start_task_soon(host.reload)
        second = portal.start_task_soon(host.reload)
        first.result(20)
        second.result(20)
    assert most == 1

"""Leiste und Fehlerseiten lesen die Datenbank nicht im Event-Loop.

Im Event-Loop hält jede blockierende Zeile alle anderen Anfragen an. Bis 3.70.x baute die
Anmeldung vor jeder Anwendung die Leiste dort (Abos, Hintergründe), und die Fehlerseiten des
Portals wurden dort gerendert, auch die für „Datenbank belegt“.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from infraportal.audit import AuditLog
from infraportal.config import Settings
from infraportal.ui.kit import BUSY_MESSAGE, RETRY_AFTER_SECONDS
from infraportal.web import app as app_module

from ..conftest import login


def _where() -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return "thread"
    return "loop"


@pytest.fixture
def navs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Wo die Leiste gebaut wird: je Bau ein Eintrag „loop“ oder „thread“."""
    seen: list[str] = []
    real = app_module.PortalNav

    def nav(**fields: object) -> object:
        seen.append(_where())
        return real(**fields)  # type: ignore[arg-type]

    monkeypatch.setattr(app_module, "PortalNav", nav)
    return seen


@pytest.fixture
def error_pages(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Wo ``error.html`` gerendert wird."""
    seen: list[str] = []
    real = Jinja2Templates.TemplateResponse

    def response(self: Jinja2Templates, *args: object, **kwargs: object) -> object:
        if "error.html" in args:
            seen.append(_where())
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Jinja2Templates, "TemplateResponse", response)
    return seen


def test_application_pages_build_the_bar_in_the_threadpool(
    client: TestClient, settings: Settings, navs: list[str]
) -> None:
    login(client)
    assert settings.apps
    for app in settings.apps:
        assert client.get(app.path + "/").status_code == 200, app.id
    assert navs
    assert set(navs) == {"thread"}


def test_error_pages_render_in_the_threadpool(
    client: TestClient, settings: Settings, navs: list[str], error_pages: list[str]
) -> None:
    login(client)
    assert client.get("/gibt-es-nicht").status_code == 404
    assert client.get(settings.apps[0].path + "/gibt-es-nicht/0").status_code == 404
    assert len(error_pages) == 2
    assert set(error_pages) == {"thread"}
    assert set(navs) == {"thread"}


def test_busy_page_needs_no_database(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, navs: list[str]
) -> None:
    """Die 503-Seite baut keine Leiste: Die läse die Datenbank, die gerade belegt ist."""
    login(client)
    path = tmp_path / "sperre.sqlite3"
    holder = sqlite3.connect(path, isolation_level=None)
    other = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        holder.execute("CREATE TABLE t (x)")
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            other.execute("INSERT INTO t VALUES (1)")
    finally:
        holder.close()
        other.close()
    locked = caught.value

    def entries(*args: object, **kwargs: object) -> list[object]:
        raise locked

    monkeypatch.setattr(AuditLog, "entries", entries)
    navs.clear()
    response = client.get("/admin/audit")
    assert response.status_code == 503
    assert response.headers["retry-after"] == str(RETRY_AFTER_SECONDS)
    assert BUSY_MESSAGE in response.text
    assert navs == []

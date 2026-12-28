"""Betriebshandbuch auf der Seite Info (seit 3.58.0): Link und Datei nur, wenn es mitkam."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import __version__, build_info
from infraportal.config import load_settings

from ..conftest import base_env, login, make_client

ADDRESS = "/info/betriebshandbuch.pdf"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with make_client(load_settings(base_env(tmp_path))) as client:
        yield client


@pytest.fixture
def handbook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "betriebshandbuch.pdf"
    path.write_bytes(b"%PDF-1.7 Probe")
    monkeypatch.setattr(build_info, "HANDBOOK_FILE", path)
    return path


def test_source_checkout_has_no_link(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_info, "HANDBOOK_FILE", tmp_path / "fehlt.pdf")
    login(client)
    assert ADDRESS not in client.get("/info").text
    assert client.get(ADDRESS).status_code == 404


def test_link_and_file_when_delivered(client: TestClient, handbook: Path) -> None:
    login(client)
    page = client.get("/info").text
    assert f'<a href="{ADDRESS}">Betriebshandbuch zu {__version__} (PDF)</a>' in page
    response = client.get(ADDRESS)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline")
    assert f"Betriebshandbuch-{__version__}.pdf" in response.headers["content-disposition"]
    assert response.content == handbook.read_bytes()


def test_only_signed_in(client: TestClient, handbook: Path) -> None:
    response = client.get(ADDRESS, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")

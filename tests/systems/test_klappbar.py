"""Seit 3.2.0: Anwendungen, Dienste und Verlauf auf der Seite des Servers klappbar."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ..conftest import login
from .conftest import AUTH, REPORT, report

SRC = Path(__file__).resolve().parents[2] / "src" / "infraportal"


def _detail_url(client: TestClient) -> str:
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    login(client)
    page = client.get("/systems/").text
    return "/systems/systems/" + page.split('href="/systems/systems/')[1].split('"')[0]


def test_sections_are_collapsed_by_default(client: TestClient) -> None:
    detail = client.get(_detail_url(client)).text
    for name, title in (
        ("software", "Installierte Anwendungen"),
        ("changes", "Verlauf"),
    ):
        assert f'<details class="fold" data-fold="{name}">' in detail
        assert f"<summary><h2>{title} " in detail
    assert "/-/static/fold.js?v=" in detail
    assert detail.count('<details class="fold"') == detail.count("data-fold=")


def test_a_filter_keeps_its_section_open(client: TestClient) -> None:
    url = _detail_url(client)
    filtered = client.get(url + "?q=zzz").text
    assert '<details class="fold" data-fold="software" open>' in filtered
    assert '<details class="fold" data-fold="changes">' in filtered


def test_script_only_remembers_and_needs_no_inline_code() -> None:
    script = (SRC / "static" / "fold.js").read_text("utf-8")
    assert "sessionStorage" in script
    assert "localStorage" not in script
    assert "innerHTML" not in script

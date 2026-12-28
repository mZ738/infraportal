"""Weitere Funde der Oberflächenprüfung, behoben in 1.45.0."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import MAX_LIST_LENGTH, SettingsStore
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, csrf_from, login

OTHER = "ein-zweites-langes-passwort"
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        yield client


def test_long_list_settings_with_umlauts_are_saved(admin: TestClient, env: dict[str, str]) -> None:
    """Ein Listenfeld darf 4000 Zeichen haben; kodiert sind das weit mehr als die 4096 Bytes,
    die der Server bis 1.44 je Feld annahm (HTTP 400)."""
    # Format des Feldes: dns-domäne\Gruppe.
    entries = [f"firma.example\\Größe-Äöü-{number:04d}" for number in range(125)]
    value = "\r\n".join(entries)
    assert 3500 < len(value) <= MAX_LIST_LENGTH
    page = admin.get("/admin/settings")
    saved = admin.post(
        "/admin/settings",
        data={
            "csrf_token": csrf_from(page.text),
            "app": "sicherheit",
            "AUTH_AD_REQUIRE_GROUP": value,
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    stored = SettingsStore(Database(Path(env["DATABASE_PATH"]))).values()["AUTH_AD_REQUIRE_GROUP"]
    assert stored.split(",") == entries


def test_user_list_keeps_its_place_after_enable_and_must_change(
    admin: TestClient, env: dict[str, str]
) -> None:
    Repository(Database(Path(env["DATABASE_PATH"]))).create_user("nutzer", OTHER, ROLE_USER)
    token = csrf_from(admin.get("/admin/users").text)
    state = {"csrf_token": token, "username": "nutzer", "list_q": "nutz", "list_page": "1"}
    admin.post("/admin/users/disable", data={**state, "disabled": "1"})
    enabled = admin.post(
        "/admin/users/disable", data={**state, "disabled": "0"}, follow_redirects=False
    )
    assert enabled.status_code == 303
    assert "msg=user_enabled" in enabled.headers["location"]
    assert "q=nutz" in enabled.headers["location"]
    admin.post("/admin/users/must-change", data={**state, "required": "1"})
    cleared = admin.post(
        "/admin/users/must-change", data={**state, "required": "0"}, follow_redirects=False
    )
    assert "msg=must_change_cleared" in cleared.headers["location"]
    assert "q=nutz" in cleared.headers["location"]
    assert (
        "Die verlangte Passwortänderung ist aufgehoben."
        in admin.get(cleared.headers["location"]).text
    )


def test_server_list_filters_and_export_keep_search_and_status(
    admin: TestClient, env: dict[str, str]
) -> None:
    systems = SystemRepository(Database(Path(env["DATABASE_PATH"])))
    for name, free in (("web01.firma.example", 1), ("web02.firma.example", 60)):
        systems.store_report(
            parse_report(
                {
                    "name": name,
                    "fqdn": name,
                    "os": {"family": "windows", "name": "Windows Server 2025"},
                    "addresses": [],
                    "software": [],
                    "disks": [{"name": "C:", "size": "100", "free": str(free)}],
                }
            ),
            now=NOW,
            history_days=365,
        )
    page = admin.get("/systems/", params={"q": "web", "status": "disk_full"}).text
    assert "web01.firma.example" in page
    assert 'href="/systems/systems/2"' not in page
    # Suche und Status bleiben beim Wechsel des Filters und im Export erhalten.
    assert 'href="/systems/systems.csv?q=web&amp;status=disk_full"' in page
    assert 'href="/systems/?status=failed&amp;q=web"' in page or "status=failed" not in page
    assert '<input type="hidden" name="status" value="disk_full">' in page
    export = admin.get("/systems/systems.csv", params={"q": "web", "status": "disk_full"}).text
    assert "web01.firma.example" in export
    assert "web02.firma.example" not in export
    assert "web02.firma.example" in admin.get("/systems/systems.csv", params={"q": "web"}).text


def test_portal_and_apps_send_the_same_headers_apart_from_the_policy(admin: TestClient) -> None:
    """Bis 1.44 führten Portal und Anwendungen je eine eigene Liste der Sicherheits-Header."""
    from infraportal.config import KNOWN_APPS
    from infraportal.ui.kit import APP_CSP, COMMON_SECURITY_HEADERS, PORTAL_SESSION_CSP

    portal = admin.get("/admin/users")
    assert portal.status_code == 200
    assert portal.headers["content-security-policy"] == PORTAL_SESSION_CSP
    assert portal.headers["cache-control"] == "no-store"
    for app in KNOWN_APPS:
        page = admin.get(f"{app.path}/")
        assert page.status_code == 200, app.id
        # Nur die Dokumentation weicht ab, und nur um den Rahmen für das eigene PDF
        # (tests/docs/test_pdf_ansicht.py).
        policy = APP_CSP + "; frame-src 'self'" if app.id == "docs" else APP_CSP
        assert page.headers["content-security-policy"] == policy, app.id
        assert page.headers["cache-control"] == "no-store", app.id
        for header, value in COMMON_SECURITY_HEADERS.items():
            assert page.headers[header] == portal.headers[header] == value, (app.id, header)
        # Die Liste der statischen Pfade folgt der Liste der Anwendungen.
        versioned = admin.get(f"{app.path}/static/style.css?v=1")
        assert versioned.headers["cache-control"] == "public, max-age=31536000, immutable", app.id
        plain = admin.get(f"{app.path}/static/style.css")
        assert plain.headers["cache-control"] == "no-cache", app.id
        missing = admin.get(f"{app.path}/static/fehlt.css?v=1")
        assert missing.status_code == 404
        assert missing.headers["cache-control"] == "no-store", app.id


def test_every_table_has_a_caption() -> None:
    """Jede Tabelle trägt einen Namen, den ein Screenreader beim Betreten ansagt."""
    import re

    root = Path(__file__).resolve().parents[2] / "src" / "infraportal"
    missing = []
    tables = 0
    for template in sorted(root.rglob("templates/*.html")):
        text = template.read_text(encoding="utf-8")
        for match in re.finditer(r"<table\b[^>]*>(.*?)</table>", text, flags=re.S):
            tables += 1
            if "<caption" not in match.group(1):
                missing.append(
                    f"{template.relative_to(root)}:{text.count(chr(10), 0, match.start()) + 1}"
                )
    assert tables >= 34
    assert not missing, missing


def test_apps_share_one_base_template() -> None:
    """Die base.html einer Anwendung setzt nur Titel, Kopfzeile und Hinweis."""
    root = Path(__file__).resolve().parents[2] / "src" / "infraportal"
    for package in ("certificates", "firewall", "adperm", "systems", "software"):
        text = (root / package / "templates" / "base.html").read_text(encoding="utf-8")
        assert text.startswith('{% extends "_app_base.html" %}'), package
        assert "<html" not in text, package
        assert "<link" not in text, package

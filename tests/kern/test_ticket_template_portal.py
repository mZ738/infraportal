"""Ticket-Vorlagen im Portal (seit 1.16.0) und Übernahme der Dateien älterer Versionen."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.ticket_template import default_text
from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.runtime_settings import (
    CERT_TEMPLATE_KEY,
    FIREWALL_TEMPLATE_KEY,
    SettingsStore,
    resolve_settings,
)

from ..conftest import base_env, csrf_from, login

CUSTOM = "Titel: Eigener Titel {name}\n<p>{zweck}</p>\n"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return base_env(tmp_path)


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        yield client


def stored(env: dict[str, str]) -> dict[str, str]:
    return SettingsStore(Database(Path(env["DATABASE_PATH"]))).values()


def post(client: TestClient, app: str, template: str, action: str = "save"):
    page = client.get(f"/admin/settings?app={app}")
    return client.post(
        "/admin/settings/ticket-template",
        data={
            "csrf_token": csrf_from(page.text),
            "app": app,
            "template": template,
            "action": action,
        },
        follow_redirects=False,
    )


def test_tab_shows_editable_default(admin: TestClient) -> None:
    page = admin.get("/admin/settings?app=certmanager").text
    assert 'name="template"' in page
    assert "Es gilt die mitgelieferte Vorlage" in page
    assert "Titel: Zertifikatablauf am {ablaufdatum}: {produkte}" in page
    assert 'value="reset"' not in page


def test_save_applies_without_restart(admin: TestClient, env: dict[str, str]) -> None:
    done = post(admin, "certmanager", CUSTOM.replace("\n", "\r\n"))
    assert done.status_code == 303
    assert "msg=template_saved" in done.headers["location"]
    assert stored(env)[CERT_TEMPLATE_KEY] == CUSTOM  # Zeilenenden des Browsers vereinheitlicht
    page = admin.get("/admin/settings?app=certmanager").text
    assert "Eigene Vorlage" in page
    assert 'value="reset"' in page
    settings, problem = resolve_settings(env)
    assert problem is None
    assert settings.certificates.tickets.template_text == CUSTOM.strip()


def test_invalid_template_is_not_saved(admin: TestClient, env: dict[str, str]) -> None:
    response = post(admin, "certmanager", "Titel: {gibtsnicht}\n")
    assert response.status_code == 400
    assert "unbekannte Platzhalter: gibtsnicht" in response.text
    assert "{gibtsnicht}" in response.text  # der Entwurf bleibt im Feld
    assert CERT_TEMPLATE_KEY not in stored(env)
    assert "abgelehnt" in admin.get("/admin/audit").text


def test_reset_returns_to_default(admin: TestClient, env: dict[str, str]) -> None:
    post(admin, "certmanager", CUSTOM)
    done = post(admin, "certmanager", "", action="reset")
    assert "msg=template_reset" in done.headers["location"]
    assert CERT_TEMPLATE_KEY not in stored(env)
    assert "Ticket-Vorlage zurücksetzen" in admin.get("/admin/audit").text


def test_unchanged_default_is_not_stored(admin: TestClient, env: dict[str, str]) -> None:
    assert post(admin, "certmanager", default_text()).status_code == 303
    assert CERT_TEMPLATE_KEY not in stored(env)


def test_firewall_tab_has_its_own_template(admin: TestClient, env: dict[str, str]) -> None:
    text = "Titel: {server}\nRegel: <p>{neue_ports}</p>\n"
    assert post(admin, "firewall", text).status_code == 303
    assert stored(env)[FIREWALL_TEMPLATE_KEY] == text
    assert CERT_TEMPLATE_KEY not in stored(env)
    # Platzhalter der Zertifikate gelten bei der Firewall nicht.
    assert post(admin, "firewall", "Titel: {ablaufdatum}\n").status_code == 400


def test_portal_tab_has_no_template(admin: TestClient) -> None:
    assert 'name="template"' not in admin.get("/admin/settings").text
    assert post(admin, "", CUSTOM).status_code == 404


def test_template_needs_csrf(admin: TestClient) -> None:
    response = admin.post(
        "/admin/settings/ticket-template", data={"app": "certmanager", "template": CUSTOM}
    )
    assert response.status_code in (400, 403)


def test_environment_cannot_set_the_template(env: dict[str, str]) -> None:
    settings, _ = resolve_settings({**env, CERT_TEMPLATE_KEY: CUSTOM})
    assert settings.certificates.tickets.template_text is None


def test_invalid_stored_template_does_not_block_start(env: dict[str, str]) -> None:
    resolve_settings(env)
    SettingsStore(Database(Path(env["DATABASE_PATH"]))).replace(
        {CERT_TEMPLATE_KEY: "Titel: {kaputt}\n"}, "test"
    )
    settings, problem = resolve_settings(env)
    assert problem is not None
    assert "kaputt" in problem
    assert settings.certificates.tickets.template_text is None


# --- Übernahme der Vorlagendateien aus 1.15.0 und älter ----------------------------------------


def test_template_files_from_old_versions_are_ignored(env: dict[str, str], tmp_path: Path) -> None:
    """Bis 3.20 übernahm das Portal eine Vorlagendatei aus 1.15.0 und älter einmalig. Seit 3.21.0
    zählt die Zeile in portal.env nicht mehr: Es gilt die Vorlage im Portal, sonst die
    mitgelieferte."""
    file = tmp_path / "vorlage.txt"
    file.write_text(CUSTOM, encoding="utf-8")
    settings, problem = resolve_settings(
        {
            **env,
            "CERT_TICKETS_TEMPLATE_FILE": str(file),
            "FIREWALL_TICKETS_TEMPLATE_FILE": str(tmp_path / "fehlt.txt"),
        }
    )
    assert problem is None
    assert settings.certificates.tickets.template_text is None
    assert not {CERT_TEMPLATE_KEY, FIREWALL_TEMPLATE_KEY} & stored(env).keys()

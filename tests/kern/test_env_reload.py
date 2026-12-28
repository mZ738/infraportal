"""portal.env im laufenden Portal prüfen und neu einlesen."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.env import read_env_file
from infraportal.host import PortalHost

from ..conftest import base_env, csrf_from, login

SECRET = "geheimer-wert-der-nie-auf-der-seite-steht"


def write_env(path: Path, values: dict[str, str]) -> None:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / "portal.env"
    write_env(path, base_env(tmp_path))
    return path


def start(env_file: Path, base: dict[str, str] | None = None) -> TestClient:
    base = base or {}
    env = {**read_env_file(env_file), **base}
    host = PortalHost(env, start_scheduler=False, env_file=env_file, base_env=base)
    return TestClient(host, base_url="https://portal.example.test")


@pytest.fixture
def admin(env_file: Path) -> Iterator[TestClient]:
    with start(env_file) as client:
        login(client)
        yield client


def check(client: TestClient):
    page = client.get("/admin/settings")
    return client.post("/admin/settings/env-check", data={"csrf_token": csrf_from(page.text)})


def reload(client: TestClient, checked_page: str, fingerprint: str | None = None):
    if fingerprint is None:
        match = re.search(r'name="fingerprint" value="([0-9a-f]+)"', checked_page)
        assert match, "kein Knopf Neu einlesen"
        fingerprint = match.group(1)
    return client.post(
        "/admin/settings/env-reload",
        data={"csrf_token": csrf_from(checked_page), "fingerprint": fingerprint},
        follow_redirects=False,
    )


def append(env_file: Path, line: str) -> None:
    with env_file.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def test_check_then_reload_applies_without_restart(admin: TestClient, env_file: Path) -> None:
    append(env_file, "COOKIE_SECURE=true")
    append(env_file, f"API_TOKEN={SECRET}")
    checked = check(admin)
    assert checked.status_code == 200
    assert 'Geändert: <span class="mono">COOKIE_SECURE</span>' in checked.text
    # Seit 1.19.0 galt API_TOKEN nur im Portal, seit 4.0.0 gibt es die Einstellung nicht mehr
    # (Tokens je Client, apitokens.py): gemeldet, nicht übernommen.
    assert "Ignoriert, gilt nur im Portal" in checked.text
    assert "API_TOKEN" in checked.text
    assert SECRET not in checked.text  # nur Schlüssel, nie Werte
    host = admin.app
    assert isinstance(host, PortalHost)
    assert host.env["COOKIE_SECURE"] == "false"  # Prüfen übernimmt nichts

    done = reload(admin, checked.text)
    assert done.status_code == 303
    assert host.env["COOKIE_SECURE"] == "true"
    assert admin.get("/admin/settings").status_code == 200  # Sitzung bleibt bestehen


def test_reload_button_only_after_check(admin: TestClient) -> None:
    page = admin.get("/admin/settings").text
    assert "Konfiguration prüfen" in page
    assert 'action="/admin/settings/env-reload"' not in page


def test_unchanged_file_offers_no_reload(admin: TestClient) -> None:
    checked = check(admin)
    assert "entspricht der laufenden Konfiguration" in checked.text
    assert 'action="/admin/settings/env-reload"' not in checked.text


def test_invalid_file_is_not_applied(admin: TestClient, env_file: Path) -> None:
    append(env_file, "COOKIE_SECURE=true")
    append(env_file, "keine gültige Zeile")
    checked = check(admin)
    assert "Nicht übernommen" in checked.text
    assert "Zeile" in checked.text
    assert 'action="/admin/settings/env-reload"' not in checked.text


def test_invalid_value_is_not_applied(admin: TestClient, env_file: Path) -> None:
    append(env_file, "COOKIE_SECURE=vielleicht")
    checked = check(admin)
    assert "Nicht übernommen" in checked.text
    assert 'action="/admin/settings/env-reload"' not in checked.text


def test_file_changed_after_check_is_refused(admin: TestClient, env_file: Path) -> None:
    append(env_file, "COOKIE_SECURE=true")
    checked = check(admin)
    append(env_file, "LOG_LEVEL=DEBUG")
    refused = reload(admin, checked.text)
    assert refused.status_code == 409
    assert "seit der Prüfung geändert" in refused.text
    assert admin.app.env["COOKIE_SECURE"] == "false"


def test_startup_values_need_restart(admin: TestClient, env_file: Path) -> None:
    append(env_file, "LOG_LEVEL=DEBUG")
    checked = check(admin)
    assert "Erst nach einem Neustart" in checked.text
    assert "LOG_LEVEL" in checked.text
    assert 'action="/admin/settings/env-reload"' not in checked.text


def test_startup_values_keep_running_state(admin: TestClient, env_file: Path) -> None:
    append(env_file, "LOG_LEVEL=DEBUG")
    append(env_file, "COOKIE_SECURE=true")
    checked = check(admin)
    assert reload(admin, checked.text).status_code == 303
    host = admin.app
    assert isinstance(host, PortalHost)
    assert "LOG_LEVEL" not in host.env
    assert host.env["COOKIE_SECURE"] == "true"


def test_enabled_apps_in_the_file_is_ignored_after_import(
    admin: TestClient, env_file: Path
) -> None:
    # Seit 1.40.0 zählt die Auswahl im Portal; ENABLED_APPS in portal.env wird nur gemeldet.
    append(env_file, "ENABLED_APPS=certmanager")
    checked = check(admin)
    assert "Ignoriert, gilt nur im Portal" in checked.text
    assert "ENABLED_APPS" in checked.text
    assert admin.get("/firewall/", follow_redirects=False).status_code != 404


def test_environment_beats_file(env_file: Path) -> None:
    with start(env_file, {"ENABLED_APPS": "certmanager"}) as client:
        login(client)
        append(env_file, "ENABLED_APPS=firewall")
        checked = check(client)
        assert "entspricht der laufenden Konfiguration" in checked.text
        assert client.get("/firewall/", follow_redirects=False).status_code == 404


def test_without_env_file_there_is_nothing_to_reload(tmp_path: Path) -> None:
    host = PortalHost(base_env(tmp_path), start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        login(client)
        page = client.get("/admin/settings")
        assert "Konfiguration prüfen" not in page.text
        response = client.post(
            "/admin/settings/env-check", data={"csrf_token": csrf_from(page.text)}
        )
        assert response.status_code == 404


def test_check_needs_csrf(admin: TestClient) -> None:
    assert admin.post("/admin/settings/env-check", data={}).status_code in (400, 403)


def test_check_and_reload_are_audited(admin: TestClient, env_file: Path) -> None:
    append(env_file, "COOKIE_SECURE=true")
    append(env_file, f"API_TOKEN={SECRET}")
    reload(admin, check(admin).text)
    # Seit 2.10.0 heißt das Sitzungs-Cookie über HTTPS anders: Wer COOKIE_SECURE einschaltet,
    # meldet damit alle ab, auch sich selbst.
    assert admin.get("/admin/audit", follow_redirects=False).status_code == 303
    assert login(admin).status_code == 303
    log = admin.get("/admin/audit").text
    assert "Konfiguration prüfen" in log
    assert "Konfiguration neu einlesen" in log
    assert "COOKIE_SECURE" in log
    assert SECRET not in log


def test_installer_and_templates_name_the_current_page() -> None:
    """Seit 3.38.4: Die Knöpfe stehen seit 3.19.0 unter Verwaltung > Portal > Allgemein; der
    Hinweis am Ende von install.ps1 und die Vorlage nannten noch die alte Seite „Portal“."""
    root = Path(__file__).resolve().parents[2]
    for name in ("deploy/windows-iis/install.ps1", "deploy/windows-iis/portal.env.example"):
        text = (root / name).read_text(encoding="utf-8-sig")
        assert "Verwaltung > Portal > Konfiguration prüfen" not in text, name
        assert "Verwaltung > Portal > Allgemein, Abschnitt Konfigurationsdatei" in text, name

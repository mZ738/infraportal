"""Einstellungen im Portal und Startseite."""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.__main__ import main
from infraportal.audit import AuditLog
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.jobs import JOB_BACKUP, record_job
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import (
    DEFINITIONS,
    SettingsStore,
    normalize_value,
    resolve_settings,
)

from ..certificates.conftest import make_bundle
from ..conftest import TEST_PASSWORD, base_env, csrf_from, login, settings_page_of

OTHER_PASSWORD = "ein-zweites-langes-passwort"


def host_client(env: dict[str, str]) -> TestClient:
    return TestClient(
        PortalHost(env, start_scheduler=False), base_url="https://portal.example.test"
    )


def save(client: TestClient, **fields: str):
    """Speichert über den Reiter der Verwaltung, zu dem die Felder gehören."""
    tab = settings_page_of(*fields)
    page = client.get(f"/admin/settings?app={tab}" if tab else "/admin/settings")
    return client.post(
        "/admin/settings",
        data={"csrf_token": csrf_from(page.text), "app": tab, **fields},
        follow_redirects=False,
    )


def test_tabs_show_only_their_settings(admin: TestClient) -> None:
    portal = admin.get("/admin/settings").text
    certs = admin.get("/admin/settings?app=certmanager").text
    assert 'id="PORTAL_TITLE"' in portal
    assert 'id="CERT_TICKETS_THRESHOLD_DAYS"' not in portal
    assert 'id="CERT_TICKETS_THRESHOLD_DAYS"' in certs
    assert 'id="PORTAL_TITLE"' not in certs
    assert 'aria-label="Verwaltung"' in certs
    assert 'href="/admin/settings?app=firewall"' in certs
    assert 'href="/admin/adperm"' in certs
    assert admin.get("/admin/settings?app=adperm", follow_redirects=False).status_code == 303


def test_tab_changes_only_its_own_settings(admin: TestClient, env: dict[str, str]) -> None:
    assert save(admin, CERT_TICKETS_THRESHOLD_DAYS="44").status_code == 303
    # Ein Feld eines anderen Reiters im selben Formular wird nicht übernommen.
    page = admin.get("/admin/settings")
    response = admin.post(
        "/admin/settings",
        data={
            "csrf_token": csrf_from(page.text),
            "app": "",
            "PORTAL_TITLE": "Neu",
            "CERT_TICKETS_THRESHOLD_DAYS": "",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    stored = SettingsStore(Database(Path(env["DATABASE_PATH"]))).values()
    assert stored["CERT_TICKETS_THRESHOLD_DAYS"] == "44"
    assert stored["PORTAL_TITLE"] == "Neu"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    values = base_env(tmp_path)
    # In den übrigen Tests fest, hier soll es im Portal änderbar sein.
    del values["NOTIFY_ENABLED"]
    return values


@pytest.fixture
def admin(env: dict[str, str]) -> Iterator[TestClient]:
    with host_client(env) as client:
        login(client)
        yield client


def store(env: dict[str, str]) -> SettingsStore:
    return SettingsStore(Database(Path(env["DATABASE_PATH"])))


# --- Sofort wirksam ---


def test_saved_title_applies_immediately(admin: TestClient) -> None:
    assert save(admin, PORTAL_TITLE="Neuer Titel").status_code == 303
    assert "Neuer Titel" in admin.get("/").text
    # Die Sitzung überlebt den Austausch der Anwendung.
    assert admin.get("/admin/settings").status_code == 200


def test_saved_value_survives_restart(env: dict[str, str], admin: TestClient) -> None:
    save(admin, DISPLAY_TIMEZONE="Asia/Tokyo")
    settings, problem = resolve_settings(env)
    assert str(settings.display_timezone) == "Asia/Tokyo"
    assert problem is None


def test_ticket_project_turns_tickets_on_without_restart(tmp_path: Path) -> None:
    env = {
        **base_env(tmp_path),
        "AZDO_URL": "https://devops.example.test/Sammlung",
        "AZDO_PAT": "geheimes-pat-das-nie-erscheint",
    }
    with host_client(env) as client:
        login(client)
        assert client.get("/certmanager/tickets").status_code == 404
        save(client, CERT_TICKETS_PROJECT="PROJ A")
        assert client.get("/certmanager/tickets").status_code == 200
        page = client.get("/admin/settings")
    assert "geheimes-pat" not in page.text


def test_empty_field_returns_to_default(env: dict[str, str], admin: TestClient) -> None:
    save(admin, PORTAL_TITLE="Neuer Titel")
    save(admin, PORTAL_TITLE="")
    assert store(env).values() == {}
    assert "Infrastruktur-Portal" in admin.get("/").text


def test_unchanged_form_saves_nothing(env: dict[str, str], admin: TestClient) -> None:
    response = save(admin, PORTAL_TITLE="")
    assert response.headers["location"].endswith("settings_unchanged")
    assert store(env).values() == {}


# --- portal.env gewinnt ---


def test_env_value_is_imported_once_then_editable(env: dict[str, str]) -> None:
    """Seit 1.19.0: Ein Wert aus portal.env kommt einmal ins Portal und ist dort änderbar."""
    with host_client({**env, "PORTAL_TITLE": "Aus der Datei"}) as client:
        login(client)
        page = client.get("/admin/settings")
        assert "gesperrt" not in page.text
        assert 'value="Aus der Datei"' in page.text
        assert "PORTAL_TITLE" in page.text  # Hinweis: steht noch in portal.env
        save(client, PORTAL_TITLE="Aus dem Portal")
        assert "Aus dem Portal" in client.get("/").text


def test_env_value_after_import_is_ignored(env: dict[str, str]) -> None:
    resolve_settings(env)  # erster Start von 1.19.0: Übernahme
    settings, _ = resolve_settings({**env, "PORTAL_TITLE": "Später in die Datei"})
    assert settings.title == "Infrastruktur-Portal"


# --- Prüfung ---


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({"DISPLAY_TIMEZONE": "Mond/Krater"}, "Unbekannte Zeitzone"),
        # Seit 3.72.0 mit dem Titel des Feldes statt des Schlüssels.
        ({"SESSION_IDLE_MINUTES": "0"}, "Sitzung endet ohne Aktivität (Minuten)“ muss zwischen"),
        ({"CERT_TICKETS_THRESHOLD_DAYS": "abc"}, "CERT_TICKETS_THRESHOLD_DAYS"),
        ({"NOTIFY_THRESHOLDS_DAYS": "1,x"}, "NOTIFY_THRESHOLDS_DAYS"),
        ({"PORTAL_TITLE": "x" * 600}, "höchstens 500"),
        # Seit 3.45.0: Installationsfenster; die Meldung nennt die Zeile.
        (
            {"SOFTWARE_INSTALL_WINDOWS": "Test: jederzeit" + chr(10) + "Produktion: Mx-Fr"},
            "Zeile 2 (Produktion)",
        ),
    ],
)
def test_invalid_value_is_not_saved(
    env: dict[str, str], admin: TestClient, fields: dict[str, str], text: str
) -> None:
    response = save(admin, **fields)
    assert response.status_code == 400
    assert text in html.unescape(response.text)
    assert store(env).values() == {}
    assert admin.get("/").status_code == 200


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("SESSION_IDLE_MINUTES", "0"),
        ("PORTAL_TITLE", "x" * 600),
        ("SOFTWARE_INSTALL_WINDOWS", "Produktion Mo-Fr"),
        ("SAP_TEAM_RULES", "P* Team A"),
        ("SAP_IDOC_ERROR_STATUS", "123"),
        ("SAP_CERT_WARN_DAYS", "400"),
        ("MONITORING_PUSH_TEAM_RULES", "Backup Betrieb"),
        ("AUTOMIC_TEAM_RULES", "JOBS.* = "),
    ],
)
def test_invalid_value_is_marked_at_its_field(admin: TestClient, key: str, value: str) -> None:
    response = save(admin, **{key: value})
    assert response.status_code == 400
    assert f'<a href="#{key}">' in response.text
    assert f'id="{key}-error"' in response.text
    # Das Feld nennt auch seinen Hinweis, vor der Meldung.
    described = re.search(rf'aria-describedby="(?:{key}-help )?{key}-error"', response.text)
    assert described is not None
    assert "<title>Fehler: " in response.text


def test_invalid_stored_value_does_not_block_start(env: dict[str, str], admin: TestClient) -> None:
    store(env).replace({"DISPLAY_TIMEZONE": "Mond/Krater"}, "test")
    settings, problem = resolve_settings(env)
    assert str(settings.display_timezone) == "Europe/Berlin"
    assert "Unbekannte Zeitzone" in (problem or "")
    with host_client(env) as client:
        login(client)
        assert "gelten gerade nicht" in client.get("/admin/settings").text


def test_invalid_stored_value_keeps_the_other_stored_values(
    env: dict[str, str], admin: TestClient
) -> None:
    """Seit 3.45.0: Nur der ungültige Wert fällt weg, nicht alle gespeicherten (Code-Prüfung)."""
    store(env).replace(
        {"DISPLAY_TIMEZONE": "Mond/Krater", "PORTAL_TITLE": "Testportal", "SESSION_TTL_HOURS": "5"},
        "test",
    )
    settings, problem = resolve_settings(env)
    assert str(settings.display_timezone) == "Europe/Berlin"
    assert settings.title == "Testportal"
    assert settings.session_ttl_hours == 5
    assert "DISPLAY_TIMEZONE" in (problem or "")
    assert "PORTAL_TITLE" not in (problem or "")


def test_invalid_start_value_still_stops_start(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        resolve_settings({**env, "COOKIE_SECURE": "vielleicht"})


def test_invalid_enabled_apps_is_not_imported_and_does_not_stop_start(
    env: dict[str, str],
) -> None:
    settings, _problem = resolve_settings({**env, "ENABLED_APPS": "gibtsnicht"})
    assert "firewall" in settings.enabled_apps
    assert "certmanager" in settings.enabled_apps


def test_invalid_imported_value_does_not_block_start(env: dict[str, str]) -> None:
    _settings, problem = resolve_settings({**env, "DISPLAY_TIMEZONE": "Mond/Krater"})
    assert problem is not None
    assert "Zeitzone" in problem


def test_normalize_value_flattens_lines() -> None:
    assert normalize_value("  a\r\nb  c ") == "a b c"


def test_list_value_one_entry_per_line_stored_with_comma() -> None:
    raw = (
        "firma.example\\Gruppe A\r\n\r\n  firma.example\\Gruppe B , tochter.example\\C\n"
        "FIRMA.EXAMPLE\\gruppe a\n"
    )
    assert (
        normalize_value(raw, "list")
        == "firma.example\\Gruppe A,firma.example\\Gruppe B,tochter.example\\C"
    )
    assert normalize_value(" \n ", "list") == ""


def test_list_may_be_longer_than_a_single_value() -> None:
    groups = "\n".join(f"firma.example\\Gruppe-lesen-{n:03d}" for n in range(60))
    assert len(groups) > 500
    assert normalize_value(groups, "list").count(",") == 59
    with pytest.raises(ConfigError, match="Liste"):
        normalize_value("x" * 4001, "list")
    with pytest.raises(ConfigError):
        normalize_value("x" * 501)


def test_all_comma_lists_are_list_fields() -> None:
    lists = {d.key for d in DEFINITIONS if d.kind == "list"}
    assert lists == {
        "ADWATCH_GROUPS",
        "AUTH_AD_DOMAINS",
        "AUTH_AD_REQUIRE_GROUP",
        "CERT_TICKETS_SKIP_STATUSES",
        "NOTIFY_THRESHOLDS_DAYS",
        "NOTIFY_SKIP_STATUSES",
        "MONITOR_ALLOWED_NETWORKS",
        "MONITOR_SKIP_STATUSES",
        "DNS_SEARCH_SUFFIXES",
        "INVENTORY_ALLOWED_NETWORKS",
        "INVENTORY_FOLDERS",
        "SYSTEMS_SERVICE_EXCLUDE",
        "SYSTEMS_TASK_EXCLUDE",
        "SYSTEMS_RUNTIME_EXCLUDE",
        "TICKETBOARD_DAYS_BY_PRIORITY",
        "TICKETBOARD_EXCLUDED_STATES",
        "TICKETBOARD_EXCLUDED_TYPES",
        "TICKETBOARD_PROJECTS",
        "TASKS_TICKET_STATES",
        "TICKETS_EPICS",
        "TICKETS_HIDDEN_STATES",
        "TICKETS_PARENT_TYPES",
        "TICKETS_STORY_TASKS",
        "VULN_AUTO_PATTERNS",
        "AUTOMIC_TYPES",
        "AUTOMIC_STARTABLE",
        "AUTOMIC_TEAM_RULES",
        "LICENSES_AD_OUS",
        "LICENSES_AD_GROUPS",
        "LICENSES_AD_PATTERNS",
        "SOFTWARE_INSTALL_WINDOWS",
        "SAP_IDOC_ERROR_STATUS",
        "SAP_TEAM_RULES",
        "MONITORING_PUSH_TEAM_RULES",
    }


def test_group_list_is_saved_and_shown_one_per_line(env: dict[str, str], admin: TestClient) -> None:
    lines = "firma.example\\Gruppe-A\r\nfirma.example\\Gruppe-B\r\ntochter.example\\Gruppe-C"
    assert save(admin, AUTH_AD_REQUIRE_GROUP=lines).status_code == 303
    stored = store(env).values()["AUTH_AD_REQUIRE_GROUP"]
    assert stored == "firma.example\\Gruppe-A,firma.example\\Gruppe-B,tochter.example\\Gruppe-C"
    page = admin.get("/admin/settings?app=sicherheit").text
    assert 'class="list-field" rows="4"' in page
    assert (
        ">firma.example\\Gruppe-A\nfirma.example\\Gruppe-B\ntochter.example\\Gruppe-C</textarea>"
        in page
    )
    # Unverändert abgeschickt: nichts Neues im Speicher, kein Protokolleintrag.
    before = len(AuditLog(Database(Path(env["DATABASE_PATH"]))).entries())
    assert save(admin, AUTH_AD_REQUIRE_GROUP=lines.replace("\r\n", "\n")).status_code == 303
    assert len(AuditLog(Database(Path(env["DATABASE_PATH"]))).entries()) == before


def test_secrets_are_secret_fields_and_start_values_stay_out() -> None:
    for definition in DEFINITIONS:
        if definition.key.endswith("_PAT") or any(
            w in definition.key for w in ("TOKEN", "PASSWORD")
        ):
            assert definition.kind == "secret", definition.key
        assert definition.key not in {"DATABASE_PATH", "COOKIE_SECURE", "LOG_FILE"}


# --- Rechte und Protokoll ---


def test_only_admins_reach_settings(env: dict[str, str], admin: TestClient) -> None:
    Repository(Database(Path(env["DATABASE_PATH"]))).create_user(
        "nutzer", OTHER_PASSWORD, ROLE_USER
    )
    with TestClient(admin.app, base_url=str(admin.base_url)) as other:
        login(other, "nutzer", OTHER_PASSWORD)
        assert other.get("/admin/settings").status_code == 403
        token = csrf_from(other.get("/account").text)
        response = other.post(
            "/admin/settings", data={"csrf_token": token, "PORTAL_TITLE": "Gekapert"}
        )
        assert response.status_code == 403
    assert store(env).values() == {}


def test_settings_need_csrf(env: dict[str, str], admin: TestClient) -> None:
    assert admin.post("/admin/settings", data={"PORTAL_TITLE": "x"}).status_code == 403
    assert store(env).values() == {}


def test_changes_are_in_audit_log(env: dict[str, str], admin: TestClient) -> None:
    save(admin, CERT_TICKETS_THRESHOLD_DAYS="30")
    entry = AuditLog(Database(Path(env["DATABASE_PATH"]))).entries(actor="admin")[0]
    assert (entry.action, entry.target) == (
        "Einstellung ändern",
        "CERT_TICKETS_THRESHOLD_DAYS=30",
    )


def test_settings_page_without_host_does_not_exist(client: TestClient) -> None:
    assert client.get("/admin/settings").status_code == 404


# --- Azure DevOps prüfen ---


def azure_env(env: dict[str, str], url: str, **extra: str) -> dict[str, str]:
    return {
        **env,
        "AZDO_URL": url,
        "AZDO_PAT": "geheimes-pat-das-nie-erscheint",
        "CERT_TICKETS_PROJECT": "PROJ A",
        **extra,
    }


def run_check(client: TestClient, app: str = "anbindungen"):
    """Ohne Anwendung von der Seite „Anbindungen“ (seit 3.19.0, bis dahin „Portal“)."""
    page = client.get(f"/admin/settings?app={app}")
    assert 'action="/admin/settings/azure-check"' in page.text
    return client.post(
        "/admin/settings/azure-check", data={"csrf_token": csrf_from(page.text), "app": app}
    )


def test_azure_check_central_tests_connection_only(env: dict[str, str], devops) -> None:
    url, handler = devops
    with host_client(azure_env(env, url)) as client:
        login(client)
        response = run_check(client)
    assert "Adresse und Zugriffstoken gelten" in response.text
    path, _, _ = handler.received[0]
    assert path.startswith("/Sammlung/_apis/projects?")
    assert "%24top=1" in path


def test_azure_check_per_app_uses_its_own_project(env: dict[str, str], devops) -> None:
    """Verschiedene Projekte je Anwendung, Prüfung je Reiter."""
    url, handler = devops
    extra = {"FIREWALL_TICKETS_PROJECT": "Netz", "FIREWALL_TICKETS_PARENT_ID": "4711"}
    with host_client(azure_env(env, url, **extra)) as client:
        login(client)
        cert = run_check(client, "certmanager")
        firewall = run_check(client, "firewall")
    assert "Projekt PROJ A gefunden" in cert.text
    assert "Projekt Netz und Ticket 4711 gefunden" in firewall.text
    paths = [path for path, _, _ in handler.received]
    assert "/_apis/projects/PROJ%20A?" in paths[0]
    assert "/_apis/projects/Netz?" in paths[1]
    assert paths[2].startswith("/Sammlung/Netz/_apis/wit/workitems/4711?")


def test_azure_check_per_app_without_project(env: dict[str, str], devops) -> None:
    url, handler = devops
    with host_client(azure_env(env, url)) as client:
        login(client)
        response = run_check(client, "firewall")
    assert "noch kein Projekt eingetragen" in response.text
    assert handler.received == []


def test_azure_check_reports_error_without_token(env: dict[str, str], devops) -> None:
    url, handler = devops
    handler.status = 401
    handler.body = b'{"message": "nicht erlaubt"}'
    with host_client(azure_env(env, url)) as client:
        login(client)
        response = run_check(client, "certmanager")
    assert "HTTP 401" in response.text
    assert "geheimes-pat" not in response.text


# --- Startseite ---


def test_home_shows_only_the_apps(env: dict[str, str], admin: TestClient) -> None:
    """Startseite nur mit den Anwendungen, ohne Kennzahlen."""
    page = admin.get("/certmanager/certificates/new")
    bundle = make_bundle(serial=7, not_after=datetime.now(UTC) + timedelta(days=10))
    preview = admin.post(
        "/certmanager/certificates/preview",
        data={"csrf_token": csrf_from(page.text)},
        files={"file": ("c.pem", bundle.leaf_pem, "application/x-pem-file")},
        follow_redirects=False,
    )
    review = admin.get(preview.headers["location"])
    admin.post(
        preview.headers["location"],
        data={"csrf_token": csrf_from(review.text), "products": "Bald-weg"},
        follow_redirects=False,
    )
    record_job(
        Database(Path(env["DATABASE_PATH"])), JOB_BACKUP, ok=False, summary="fehlgeschlagen: X"
    )
    main_part = admin.get("/").text.split("<main", 1)[1]
    assert 'href="/certmanager/"' in main_part
    assert 'href="/firewall/"' in main_part
    for hidden in ("abgelaufen", "app.firma.example", " Server", "Fehlgeschlagene Läufe"):
        assert hidden not in main_part
    # Fehlgeschlagene Läufe bleiben auf der Seite Info sichtbar.
    assert "fehlgeschlagen: X" in admin.get("/info").text


def test_home_respects_enabled_apps(env: dict[str, str]) -> None:
    with host_client({**env, "ENABLED_APPS": "firewall"}) as client:
        login(client)
        home = client.get("/")
    main_part = home.text.split("<main", 1)[1]
    assert 'href="/firewall/"' in main_part
    assert 'href="/certmanager/"' not in main_part


# --- Befehle lesen dieselben Werte ---


def test_commands_use_stored_settings(
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AZDO_URL", "https://devops.example.test/Sammlung")
    monkeypatch.setenv("AZDO_PAT", "geheimes-pat-das-nie-erscheint")
    monkeypatch.delenv("CERT_TICKETS_PROJECT", raising=False)
    database = Database(Path(env["DATABASE_PATH"]))
    database.migrate()
    SettingsStore(database).replace({"CERT_TICKETS_PROJECT": "AUS DEM PORTAL"}, "test")
    assert main(["check"]) == 0
    assert "AUS DEM PORTAL" in capsys.readouterr().out
    assert TEST_PASSWORD not in repr(SettingsStore(database).values())


def test_systems_tab_holds_the_history_setting(env: dict[str, str], admin: TestClient) -> None:
    """Seit 1.31.0: Aufbewahrung des Verlaufs der Anwendung Systeme."""
    page = admin.get("/admin/settings", params={"app": "systems"}).text
    assert "Verlauf aufbewahren (Tage)" in page
    assert save(admin, SYSTEMS_HISTORY_DAYS="90").status_code == 303
    assert store(env).values()["SYSTEMS_HISTORY_DAYS"] == "90"

"""Seit 3.71.0: Löschaktionen schreiben ihren Eintrag im Änderungsprotokoll
in der Transaktion der Löschung (``ui.kit.recorded``).

Je Anwendung eine Löschung: danach steht genau ein Eintrag mit dem bisherigen Text im Protokoll,
und die zentrale Prüfung schreibt keinen zweiten der Form „POST /pfad“. Stellvertretend für
einige Anwendungen: Scheitert der Eintrag, bleibt der Datensatz erhalten.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.adcompare.targets import TargetStore
from infraportal.calendarfeed import FEED_CERTIFICATES, CalendarFeeds
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import Settings
from infraportal.db import Database, utc_now
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.monitoring.pushchecks import PushCheckRepository
from infraportal.monitoring.receivers import KIND_EMAIL, ReceiverInput
from infraportal.notifications.store import UserReceiverStore
from infraportal.repository import Repository as UserRepository
from infraportal.repository import User
from infraportal.software.repository import SoftwareRepository
from infraportal.suggestions import SuggestionStore
from infraportal.tasks.models import TaskInput
from infraportal.tasks.presets import PresetRepository, TaskPresetInput
from infraportal.tasks.repository import TaskRepository
from infraportal.web import create_app

from ..certificates.conftest import make_bundle
from ..conftest import base_env, csrf_from, load_settings_api, login
from ..firewall.conftest import valid_rule, valid_server
from ..sap.test_sap import report as sap_report
from ..systems.conftest import report as system_report

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN})


def _open(settings: Settings, *, raise_errors: bool = True) -> Iterator[tuple[TestClient, str]]:
    app = create_app(settings, start_scheduler=False)
    with TestClient(
        app, base_url="https://portal.example.test", raise_server_exceptions=raise_errors
    ) as client:
        assert login(client).status_code == 303
        yield client, csrf_from(client.get("/account").text)


@pytest.fixture
def portal(settings: Settings) -> Iterator[tuple[TestClient, str]]:
    """Das ganze Portal, als Admin angemeldet; dazu das CSRF-Token der Sitzung."""
    yield from _open(settings)


@pytest.fixture
def lenient(settings: Settings) -> Iterator[tuple[TestClient, str]]:
    """Wie ``portal``, aber ein Fehler der Route kommt als Antwort statt als Ausnahme."""
    yield from _open(settings, raise_errors=False)


def _database(settings: Settings) -> Database:
    return Database(settings.database_path)


def _admin(settings: Settings) -> User:
    user = UserRepository(_database(settings)).active_user(1)
    assert user is not None
    return user


def _entries(settings: Settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute("SELECT action, target FROM audit_log ORDER BY id").fetchall()


def _count(settings: Settings, table: str) -> int:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608


def assert_recorded_once(settings: Settings, action: str, target: str, path: str) -> None:
    """Genau ein Eintrag mit Aktion und Ziel wie bisher, und keiner „POST /pfad“."""
    entries = _entries(settings)
    assert [entry for entry in entries if entry[0] == action] == [(action, target)]
    assert [entry for entry in entries if entry[0] == f"POST {path}"] == []


def _post(client: TestClient, path: str, token: str, **fields: str):
    return client.post(path, data={"csrf_token": token, **fields}, follow_redirects=False)


@pytest.fixture
def broken_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jeder Eintrag scheitert wie bei einer belegten Datenbank."""

    def broken(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("infraportal.audit.write", broken)


# --- Anlegen über die Repositories --------------------------------------------------------


def _certificate(settings: Settings) -> tuple[int, str]:
    parsed = parse_certificate_file(make_bundle().leaf_pem).certificate
    repository = CertificateRepository(_database(settings))
    cert_id = repository.add_certificate(
        parsed,
        metadata=CertificateMetadata(team="Betrieb"),
        source_filename="app.pem",
        created_by=_admin(settings),
    )
    found = repository.get_certificate(cert_id)
    assert found is not None
    return cert_id, found.display_name


def _task(settings: Settings) -> int:
    return TaskRepository(_database(settings)).create(
        TaskInput(title="Zertifikat erneuern", team="Betrieb"), actor="admin", now=utc_now()
    )


def _license(client: TestClient, token: str) -> int:
    data = {"product": "Editor Pro", "team": "Betrieb", "kind": "subscription"}
    data |= {"purchased": "10", "used": "4"}
    answer = _post(client, "/licenses/licenses/new", token, **data)
    assert answer.status_code == 303, answer.text
    return 1


# --- Je Anwendung eine Löschung -----------------------------------------------------------


def test_zertifikat(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    cert_id, name = _certificate(settings)
    path = f"/certmanager/certificates/{cert_id}/delete"
    assert _post(client, path, token).status_code == 303
    assert _count(settings, "certificates") == 0
    assert_recorded_once(settings, "Zertifikat löschen", name, path)


def test_ueberwachungsziel_nur_wenn_es_das_ziel_gibt(
    portal: tuple[TestClient, str], settings: Settings
) -> None:
    """Fehlt das Ziel, gibt es wie bisher 404 und keinen Eintrag."""
    client, token = portal
    data = {"host": "app.firma.example", "port": "443"}
    assert _post(client, "/certmanager/monitoring/targets", token, **data).status_code == 303
    path = "/certmanager/monitoring/targets/1/delete"
    assert (
        _post(client, "/certmanager/monitoring/targets/9/delete", token, confirm="1").status_code
        == 404
    )
    assert _post(client, path, token, confirm="1").status_code == 303
    assert _count(settings, "monitor_targets") == 0
    assert_recorded_once(settings, "Überwachungsziel löschen", "Ziel 1", path)


def test_firewall_regeln_und_server(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    firewall = FirewallRepository(_database(settings))
    server_id = firewall.create_server(valid_server(), _admin(settings))
    firewall.add_rule(server_id, valid_rule(), _admin(settings))
    path = f"/firewall/servers/{server_id}/rules/delete"
    assert _post(client, path, token).status_code == 303
    assert _count(settings, "firewall_rules") == 0
    assert _count(settings, "servers") == 1
    assert_recorded_once(settings, "Firewall-Regeln löschen", "db01: alle 1 Regel(n)", path)
    firewall.add_rule(server_id, valid_rule(), _admin(settings))
    path = "/systems/systems/1/delete"
    assert _post(client, path, token).status_code == 303
    assert _count(settings, "servers") == 0
    assert_recorded_once(
        settings, "Server löschen (Inventar)", "db01 mit 1 Firewall-Regel(n)", path
    )


def test_git_repository(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    created = _post(client, "/git/new", token, team="Betrieb", name="skripte", description="")
    assert created.status_code == 303, created.text
    settings_path = "/git/r/skripte/settings"
    assert _post(client, settings_path, token, description="", archived="1").status_code == 303
    path = "/git/r/skripte/remove"
    answer = _post(client, path, token, confirm="skripte")
    assert answer.headers["location"] == "/git/?archived=1&msg=removed"
    assert _count(settings, "git_repos") == 0
    assert_recorded_once(
        settings, "Git: Repository löschen", "skripte (Betrieb), letzter Stand leer", path
    )


def test_lizenz(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    license_id = _license(client, token)
    path = f"/licenses/licenses/{license_id}/delete"
    assert _post(client, path, token).status_code == 303
    assert _count(settings, "licenses") == 0
    assert_recorded_once(settings, "Lizenz löschen", f"Editor Pro (#{license_id})", path)
    # Der Rückfallweg schrieb bisher das Ergebnis „ok“; der Eintrag in der Transaktion auch.
    with closing(sqlite3.connect(settings.database_path)) as conn:
        outcome = conn.execute(
            "SELECT outcome FROM audit_log WHERE action = 'Lizenz löschen'"
        ).fetchone()[0]
    assert outcome == "ok"


def test_gemeldete_pruefung(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    body = {"collector": "verwaltung01.firma.example"}
    body |= {"checks": [{"name": "Lauf Mandant 1", "status": "ok"}]}
    assert client.post("/api/v1/monitoring/checks", json=body, headers=AUTH).status_code == 200
    (check,) = PushCheckRepository(_database(settings)).all()
    path = f"/monitoring/push/{check.id}/delete"
    assert _post(client, path, token).status_code == 303
    assert PushCheckRepository(_database(settings)).all() == []
    assert_recorded_once(settings, "Gemeldete Prüfung löschen", "Lauf Mandant 1", path)


def test_eigenes_ziel_der_benachrichtigungen(
    portal: tuple[TestClient, str], settings: Settings
) -> None:
    """Die Hülle der Benachrichtigungen setzt „Benachrichtigung: “ vor die Aktion."""
    client, token = portal

    def no_box() -> object:
        raise AssertionError("ein Ziel per E-Mail braucht keinen Schlüssel")

    receivers = UserReceiverStore(_database(settings), no_box)  # type: ignore[arg-type]
    own = receivers.add_for(1, ReceiverInput("Postfach", KIND_EMAIL, address="a@example.test"))
    path = f"/account/notifications/receivers/{own}/delete"
    assert _post(client, path, token, confirm="1").status_code == 303
    assert receivers.for_user(1) == []
    assert_recorded_once(settings, "Benachrichtigung: Ziel löschen", "Postfach", path)


def test_sap_system(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    assert client.post("/api/v1/sap/report", json=sap_report(), headers=AUTH).status_code == 200
    path = "/sap/systems/H01/delete"
    assert _post(client, path, token).status_code == 303
    assert _post(client, path, token).status_code == 404
    assert _count(settings, "sap_systems") == 0
    assert_recorded_once(settings, "SAP-System entfernen", "H01", path)


def test_software_produkt(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    product_id = SoftwareRepository(_database(settings)).add_product(
        "Editor", "editor", now=utc_now(), team="Betrieb"
    )
    path = f"/software/products/{product_id}/delete"
    assert _post(client, path, token, confirm="1").status_code == 303
    assert _count(settings, "software_products") == 0
    assert_recorded_once(settings, "Software-Produkt löschen", "Editor (editor)", path)


def test_server_im_inventar(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    answer = client.post("/api/v1/systems/report", json=system_report(), headers=AUTH)
    assert answer.status_code == 200, answer.text
    path = "/systems/systems/1/delete"
    assert _post(client, path, token).status_code == 303
    assert _count(settings, "systems") == 0
    assert_recorded_once(settings, "Server löschen (Inventar)", "web01.firma.example", path)


def test_aufgabe(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    task_id = _task(settings)
    path = f"/tasks/{task_id}/delete"
    assert _post(client, path, token).status_code == 303
    assert _count(settings, "tasks") == 0
    assert_recorded_once(settings, "Aufgabe löschen", f"#{task_id} (Betrieb)", path)


def test_punkt_der_checkliste_nur_wenn_es_ihn_gibt(
    portal: tuple[TestClient, str], settings: Settings
) -> None:
    """Fehlt der Punkt, gibt es wie bisher 404 und keinen Eintrag."""
    client, token = portal
    task_id = _task(settings)
    TaskRepository(_database(settings)).add_item(task_id, "Antrag stellen", now=utc_now())
    (item,) = TaskRepository(_database(settings)).checklist(task_id)
    assert (
        _post(client, f"/tasks/{task_id}/checklist/{item.id + 1}/delete", token).status_code == 404
    )
    path = f"/tasks/{task_id}/checklist/{item.id}/delete"
    assert _post(client, path, token).status_code == 303
    assert TaskRepository(_database(settings)).checklist(task_id) == []
    assert_recorded_once(settings, "Aufgabe: Punkt löschen", f"#{task_id}", path)


def test_aufgabenvorlage(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    presets = PresetRepository(_database(settings))
    preset_id = presets.save_task(
        None, TaskPresetInput(team="Betrieb", name="Monatsabschluss"), actor="admin", now=utc_now()
    )
    path = f"/tasks/templates/tasks/{preset_id}/delete"
    assert _post(client, path, token).status_code == 303
    assert presets.tasks() == []
    assert_recorded_once(
        settings, "Aufgabenvorlage löschen", f"#{preset_id} Monatsabschluss (Betrieb)", path
    )


def test_ad_sollvorlage(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    store = TargetStore(_database(settings))
    target_id = store.save(None, "Benutzer", "", ["Gruppe-Lesen"], now=utc_now())
    path = f"/adcompare/vorlagen/{target_id}/delete"
    assert _post(client, path, token).status_code == 303
    assert store.get(target_id) is None
    assert_recorded_once(settings, "AD-Sollvorlage löschen", "Benutzer", path)


def test_vorschlagsliste(portal: tuple[TestClient, str], settings: Settings) -> None:
    client, token = portal
    SuggestionStore(_database(settings), settings.enabled_apps).add("tenants", ["Mandant A"])
    path = "/suggestions/tenants/delete"
    assert _post(client, path, token, value="Mandant A").status_code == 303
    assert_recorded_once(settings, "Vorschlagsliste kürzen", "Mandant: Mandant A", path)


def test_kalender_abo_nur_wenn_es_eins_gibt(
    portal: tuple[TestClient, str], settings: Settings
) -> None:
    """Ohne Abo gab es nie einen Eintrag; daran ändert sich nichts."""
    client, token = portal
    path = f"/account/kalender/{FEED_CERTIFICATES}/loeschen"
    assert _post(client, path, token).status_code == 303
    # Wie bisher: kein fachlicher Eintrag, die zentrale Prüfung hält den Aufruf fest.
    assert [e for e in _entries(settings) if path in e[0] or "Kalender" in e[0]] == [
        (f"POST {path}", "")
    ]
    CalendarFeeds(_database(settings)).create(1, FEED_CERTIFICATES, utc_now())
    assert _post(client, path, token).status_code == 303
    assert CalendarFeeds(_database(settings)).state(1, FEED_CERTIFICATES) is None
    assert [e for e in _entries(settings) if path in e[0] or "Kalender" in e[0]] == [
        (f"POST {path}", ""),
        ("Kalender-Abo: beenden", "Zertifikate: Abläufe"),
    ]


# --- Scheitert der Eintrag, bleibt der Datensatz ---------------------------------------------


def test_zertifikat_bleibt_ohne_eintrag(
    lenient: tuple[TestClient, str], settings: Settings, broken_audit: None
) -> None:
    client, token = lenient
    cert_id, _ = _certificate(settings)
    answer = _post(client, f"/certmanager/certificates/{cert_id}/delete", token)
    assert answer.status_code == 503
    assert _count(settings, "certificates") == 1
    assert [e for e in _entries(settings) if e[0] == "Zertifikat löschen"] == []


def test_lizenz_bleibt_ohne_eintrag(
    lenient: tuple[TestClient, str], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, token = lenient
    license_id = _license(client, token)

    def broken(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("infraportal.audit.write", broken)
    answer = _post(client, f"/licenses/licenses/{license_id}/delete", token)
    assert answer.status_code == 503
    assert _count(settings, "licenses") == 1


def test_aufgabe_bleibt_ohne_eintrag(
    lenient: tuple[TestClient, str], settings: Settings, broken_audit: None
) -> None:
    client, token = lenient
    task_id = _task(settings)
    answer = _post(client, f"/tasks/{task_id}/delete", token)
    assert answer.status_code == 503
    assert _count(settings, "tasks") == 1
    assert [e for e in _entries(settings) if e[0] == "Aufgabe löschen"] == []

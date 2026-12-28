"""Seit 3.41.0: Seiten der Anwendung „Lizenzen und Zugänge“ - Formulare, Server, Rechte, CSV."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.licenses.models import FoundCredential
from infraportal.licenses.repository import LicenseRepository
from infraportal.repository import ROLE_VIEWER, Repository

from ..conftest import base_env, csrf_from, login, make_client

OTHER = "Ein-anderes-Passwort-2026!"
PAGES = ("/licenses/", "/licenses/licenses", "/licenses/credentials", "/licenses/fetches")


@pytest.fixture
def app_client(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, settings


def servers(settings, *names: str) -> None:
    database = Database(settings.database_path)
    database.migrate()
    with database.transaction() as conn:
        for name in names:
            conn.execute(
                "INSERT INTO systems (name, first_report_at, last_report_at)"
                " VALUES (?, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
                (name,),
            )


def audit(settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, outcome FROM audit_log WHERE action LIKE 'Lizenz%'"
            " OR action LIKE 'Zugang%' OR action LIKE '%exportieren' ORDER BY id"
        ).fetchall()


def license_form(client: TestClient, path: str = "/licenses/licenses/new", **fields) -> dict:
    data = {
        "csrf_token": csrf_from(client.get("/account").text),
        "product": "Editor Pro",
        "vendor": "Beispiel GmbH",
        "kind": "subscription",
        "purchased": "10",
        "used": "4",
        "starts_on": "2026-01-01",
        "ends_on": "2027-01-01",
        "contract": "V-123",
        "notice": "3 Monate",
        "responsible": "Team Arbeitsplatz",
        "team": "Betrieb",
        "note": "",
        "warn_days": "",
        "critical_days": "",
        "systems": "",
    }
    data.update(fields)
    return data


def test_pages_need_a_session(client: TestClient) -> None:
    for path in PAGES:
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code in (303, 307), path


def test_pages_render_empty(app_client) -> None:
    client, _ = app_client
    assert login(client).status_code == 303
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    assert "Noch keine Lizenz" in client.get("/licenses/licenses").text
    assert "keine Auswahl" in client.get("/licenses/fetches").text


def test_license_with_servers_and_cross_link(app_client) -> None:
    client, settings = app_client
    servers(settings, "app01", "app02")
    assert login(client).status_code == 303
    answer = client.post(
        "/licenses/licenses/new",
        data=license_form(client, systems="APP01, app02"),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    item = LicenseRepository(Database(settings.database_path)).licenses()[0]
    assert [ref.name for ref in item.systems] == ["app01", "app02"]
    page = client.get(f"/licenses/licenses/{item.id}").text
    assert 'value="app01, app02"' in page
    # Querverweis auf der Seite des Servers.
    detail = client.get(f"/systems/systems/{item.systems[0].id}").text
    assert "Lizenzen und Zugänge" in detail
    assert f'href="/licenses/licenses/{item.id}"' in detail
    assert ("Lizenz anlegen", "ok") in audit(settings)


def test_validation_names_the_fields(app_client) -> None:
    client, settings = app_client
    servers(settings, "app01")
    assert login(client).status_code == 303
    answer = client.post(
        "/licenses/licenses/new",
        data=license_form(
            client,
            product="",
            purchased="zehn",
            ends_on="2025-01-01",
            systems="app01, gibtsnicht",
            warn_days="10",
            critical_days="20",
        ),
    )
    assert answer.status_code == 400
    text = answer.text
    assert "Bitte das Produkt angeben" in text
    assert "eine ganze Zahl" in text
    assert "liegt vor dem Beginn" in text
    assert "nicht im Inventar: gibtsnicht" in text
    assert "höchstens so viele Tage wie die Warnung (10)" in text
    assert LicenseRepository(Database(settings.database_path)).licenses() == []


def test_deleting_a_server_drops_the_link(app_client) -> None:
    client, settings = app_client
    servers(settings, "app01")
    assert login(client).status_code == 303
    client.post("/licenses/licenses/new", data=license_form(client, systems="app01"))
    database = Database(settings.database_path)
    with database.transaction() as conn:
        conn.execute("DELETE FROM systems WHERE name = 'app01'")
    assert LicenseRepository(database).licenses()[0].systems == ()


def test_edit_and_delete_license(app_client) -> None:
    client, settings = app_client
    assert login(client).status_code == 303
    client.post("/licenses/licenses/new", data=license_form(client))
    item = LicenseRepository(Database(settings.database_path)).licenses()[0]
    answer = client.post(
        f"/licenses/licenses/{item.id}",
        data=license_form(client, path="", used="11", warn_days="90", critical_days="30"),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    changed = LicenseRepository(Database(settings.database_path)).license(item.id)
    assert (changed.used, changed.warn_days, changed.critical_days) == (11, 90, 30)
    assert "überbucht" in client.get("/licenses/licenses").text
    confirm = client.get(f"/licenses/licenses/{item.id}/delete")
    assert "löschen?" in confirm.text
    answer = client.post(
        f"/licenses/licenses/{item.id}/delete",
        data={"csrf_token": csrf_from(confirm.text)},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert LicenseRepository(Database(settings.database_path)).licenses() == []
    assert ("Lizenz löschen", "ok") in audit(settings)


def test_automatic_credential_keeps_source_fields(app_client) -> None:
    client, settings = app_client
    servers(settings, "app01")
    repository = LicenseRepository(Database(settings.database_path))
    from infraportal.db import utc_now

    repository.apply_source(
        "ad",
        [FoundCredential("ad", "firma.example\\svc_a", "svc_a", "service", "AD", None)],
        complete=True,
        now=utc_now(),
    )
    item = repository.credentials()[0]
    assert login(client).status_code == 303
    page = client.get(f"/licenses/credentials/{item.id}").text
    assert "Kommt aus der Quelle „AD“" in page
    answer = client.post(
        f"/licenses/credentials/{item.id}",
        data={
            "csrf_token": csrf_from(page),
            "name": "umbenannt",
            "kind": "token",
            "service": "anders",
            "expires_on": "2030-01-01",
            "owner": "Team Betrieb",
            "team": "Betrieb",
            "note": "Bemerkung",
            "warn_days": "",
            "critical_days": "",
            "systems": "app01",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    after = repository.credential(item.id)
    assert (after.name, after.kind, after.service, after.expires_on) == (
        "svc_a",
        "service",
        "AD",
        None,
    )
    assert after.owner == "Team Betrieb"
    assert [ref.name for ref in after.systems] == ["app01"]


def test_manual_credential_and_csv(app_client) -> None:
    client, settings = app_client
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    answer = client.post(
        "/licenses/credentials/new",
        data={
            "csrf_token": token,
            "name": "=Token Backup",
            "kind": "apikey",
            "service": "Backup",
            "expires_on": "2026-12-10",
            "owner": "Ops",
            "team": "Betrieb",
            "note": "",
            "warn_days": "",
            "critical_days": "",
            "systems": "",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    csv = client.get("/licenses/credentials.csv")
    assert csv.status_code == 200
    assert csv.headers["content-type"].startswith("text/csv")
    body = csv.content.decode("utf-8-sig")
    assert body.splitlines()[0].startswith("Name;Art;")
    # Formel-Schutz aus csvexport.
    assert "'=Token Backup;API-Schlüssel;Backup;Ops;10.12.2026" in body
    licenses_csv = client.get("/licenses/licenses.csv")
    assert licenses_csv.status_code == 200
    assert ("Zugänge exportieren", "ok") in audit(settings)


def test_viewer_sees_but_cannot_change(app_client) -> None:
    client, settings = app_client
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user("leser", OTHER, ROLE_VIEWER, apps=["licenses"])
    assert login(client, "leser", OTHER).status_code == 303
    for path in PAGES:
        assert client.get(path).status_code == 200, path
    assert "Lizenz anlegen" not in client.get("/licenses/licenses").text
    assert client.get("/licenses/licenses/new").status_code == 403
    token = csrf_from(client.get("/account").text)
    answer = client.post("/licenses/licenses/new", data=license_form(client))
    assert answer.status_code == 403
    assert client.post("/licenses/fetches/start", data={"csrf_token": token}).status_code == 403
    assert client.get("/licenses/licenses.csv").status_code == 200


def test_hide_disabled_filter_and_systems_label(app_client) -> None:
    client, settings = app_client
    repository = LicenseRepository(Database(settings.database_path))
    from infraportal.db import utc_now

    repository.apply_source(
        "ad",
        [
            FoundCredential("ad", r"firma.example\svc_an", "svc_an", "service", "AD", None),
            FoundCredential(
                "ad", r"firma.example\svc_aus", "svc_aus", "service", "AD", None, disabled=True
            ),
        ],
        complete=True,
        now=utc_now(),
    )
    assert login(client).status_code == 303
    everything = client.get("/licenses/credentials").text
    assert "svc_aus" in everything
    assert "Deaktivierte ausblenden" in everything
    # Deaktivierte melden nichts: Stufe „ohne Alarm“ statt „in Ordnung“.
    row = everything[everything.index("svc_aus") :]
    row = row[: row.index("</tr>")]
    assert '<span class="pill">ohne Alarm</span>' in row
    assert "in Ordnung" not in row
    hidden = client.get("/licenses/credentials?hide=1").text
    assert "svc_aus" not in hidden
    assert "svc_an" in hidden
    assert 'name="hide" value="1" checked' in hidden
    # „(optional)“ steht hinter der Überschrift, wie bei den übrigen Feldern.
    form = client.get("/licenses/licenses/new").text
    assert 'Server/Systeme <span class="optional">(optional)</span>' in form
    assert "data-multi" in form

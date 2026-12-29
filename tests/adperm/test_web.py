"""AD-Berechtigungen im Portal: Konfiguration, Auftrag mit CSV, Rechte."""

from __future__ import annotations

import csv
import logging
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from infraportal.adperm.repository import AdRepository
from infraportal.adperm.web.common import AD_UNAVAILABLE
from infraportal.audit import AuditLog
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.integrations.ldap.directory import AdGroup, AdUser, DirectoryError, Resolution
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.runtime_settings import SettingsStore, ignored_env_keys, resolve_settings
from infraportal.web import create_app

from ..conftest import TEST_PASSWORD, base_env, csrf_from, load_settings_api

OTHER = "ein-zweites-langes-passwort"


class FakeDirectory:
    users: ClassVar[dict[str, AdUser]] = {
        "mmuster": AdUser("mmuster", "Muster, Max"),
        "ebeispiel": AdUser("ebeispiel", "Beispiel, Erika"),
        "mxmuster": AdUser("mxmuster", "Muster, Maxi"),
    }

    def __init__(self) -> None:
        self.members_of: dict[str, list[AdUser]] = {"Gruppe-SAP-Lesen": [self.users["mmuster"]]}
        self.fail = False

    def check(self, domain: str) -> None:
        if self.fail:
            raise DirectoryError("AD nicht erreichbar.")

    def resolve(self, term: str, domain: str) -> Resolution:
        if self.fail:
            raise DirectoryError("AD nicht erreichbar.")
        key = term.strip().lower()
        if key in self.users:
            return Resolution(term, "found", self.users[key])
        if key == "muster":
            return Resolution(
                term, "ambiguous", candidates=(self.users["mmuster"], self.users["mxmuster"])
            )
        return Resolution(term, "not_found")

    def find_group(self, name: str, domain: str) -> AdGroup | None:
        if self.fail:
            raise DirectoryError("AD nicht erreichbar.")
        return AdGroup(name, domain) if name in self.members_of else None

    def members(self, group: str, domain: str) -> list[AdUser]:
        if self.fail:
            raise DirectoryError("AD nicht erreichbar.")
        return list(self.members_of.get(group, []))


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "auftraege").mkdir()
    return {
        **base_env(tmp_path),
        "AD_BIND_USER": "svc@firma.example",
        "AD_BIND_PASSWORD": "nur-im-test",
        "AD_CSV_PATH_ADD": str(tmp_path / "auftraege" / "ADD.csv"),
        "AD_CSV_PATH_REMOVE": str(tmp_path / "auftraege" / "REMOVE.csv"),
        "API_READ_TOKEN": "r" * 40,
    }


@pytest.fixture
def fake() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
def admin(env: dict[str, str], fake: FakeDirectory) -> Iterator[TestClient]:
    app = create_app(load_settings_api(env), start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as client:
        page = client.get("/login")
        assert (
            client.post(
                "/login",
                data={
                    "csrf_token": csrf_from(page.text),
                    "username": "admin",
                    "password": TEST_PASSWORD,
                },
                follow_redirects=False,
            ).status_code
            == 303
        )
        yield client


@pytest.fixture
def repository(env: dict[str, str]) -> Repository:
    return Repository(Database(load_settings_api(env).database_path))


def token(client: TestClient, path: str = "/admin/adperm") -> str:
    return csrf_from(client.get(path).text)


def add_config(client: TestClient) -> None:
    """Zwei Mandanten mit Applikationen und AD-Gruppen."""
    repository = client.app.state.adperm.state.repository
    for tenant, domain, number, app, groups in (
        ("Mandant A", "a.example", "11", "SAP", ("Gruppe-SAP-Lesen", "Gruppe-SAP-Schreiben")),
        ("Mandant B", "b.example", "12", "Archiv", ("Gruppe-Archiv",)),
    ):
        app_id = repository.add_application(repository.add_tenant(tenant, domain, number), app)
        for group in groups:
            repository.add_group(app_id, group)


def ids(client: TestClient) -> tuple[int, int, int]:
    tenants = client.app.state.adperm.state.repository.tenants()
    tenant = next(t for t in tenants if t.name == "Mandant A")
    app = tenant.applications[0]
    group = next(g for g in app.groups if g.name == "Gruppe-SAP-Lesen")
    return tenant.id, app.id, group.id


def send(client: TestClient, action: str, users: str):
    tenant, app, group = ids(client)
    page = client.get(f"/adperm/?tenant={tenant}&application={app}&group={group}")
    return client.post(
        "/adperm/send",
        data={
            "csrf_token": csrf_from(page.text),
            "tenant": str(tenant),
            "application": str(app),
            "group": str(group),
            "action": action,
            "users": users,
        },
    )


# --- Einstellungen ---


def test_settings_require_both_credentials(tmp_path: Path) -> None:
    base = base_env(tmp_path)
    with pytest.raises(ConfigError, match="gemeinsam"):
        load_settings_api({**base, "AD_BIND_USER": "svc"})
    with pytest.raises(ConfigError, match=r"\.csv"):
        load_settings_api({**base, "AD_CSV_PATH_ADD": str(tmp_path / "ordner")})
    settings = load_settings_api({**base, "AD_BIND_USER": "svc", "AD_BIND_PASSWORD": "x"})
    assert settings.ad.configured
    assert "x" not in repr(settings.ad)


# --- Konfiguration ---


def test_former_import_is_gone(env: dict[str, str]) -> None:
    """Den Import einer Datei gab es bis 4.14.x. Die Einstellung dazu kann noch in portal.env
    und in der Datenbank stehen: Sie zählt nicht, und das Portal startet ohne Meldung."""
    env["AD_IMPORT_ENABLED"] = "vielleicht"  # auch ein ungültiger Wert stört nicht
    database = Database(load_settings_api(env).database_path)
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at, updated_by)"
            " VALUES ('AD_IMPORT_ENABLED', 'true', '2026-01-01T00:00:00Z', 'admin')"
        )
    store = SettingsStore(database)
    assert "AD_IMPORT_ENABLED" not in store.values()
    settings, problem = resolve_settings(env)
    assert problem is None
    assert settings.database_path == database.path
    assert ignored_env_keys(env).count("AD_IMPORT_ENABLED") == 1
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        page = client.get("/login")
        client.post(
            "/login",
            data={
                "csrf_token": csrf_from(page.text),
                "username": "admin",
                "password": TEST_PASSWORD,
            },
        )
        listing = client.get("/admin/adperm")
        assert listing.status_code == 200
        assert 'action="/admin/adperm/import"' not in listing.text
        assert 'type="file"' not in listing.text
        assert "AD_IMPORT_ENABLED" not in listing.text
        response = client.post(
            "/admin/adperm/import",
            data={"csrf_token": csrf_from(listing.text)},
            files={"file": ("x.xml", b"<a/>", "text/xml")},
        )
        assert response.status_code == 404
        # Speichern der übrigen Einstellungen geht mit der alten Zeile in der Datenbank.
        store.replace({"AD_CSV_PATH_ADD": "C:/Auftraege/ADD.csv"}, "admin")
        assert resolve_settings(env)[1] is None


def test_config_by_hand_and_check(admin: TestClient, fake: FakeDirectory) -> None:
    t = token(admin)
    assert (
        admin.post(
            "/admin/adperm/tenant",
            data={"csrf_token": t, "name": "Neu", "domain": "neu.example", "number": "13"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    bad = admin.post(
        "/admin/adperm/tenant",
        data={"csrf_token": t, "name": "X", "domain": "keine domäne", "number": "14"},
    )
    assert bad.status_code == 400
    # Fehler am Feld Domäne, Eingaben bleiben stehen (seit 1.24.0).
    assert '<a href="#tenant-domain">' in bad.text
    assert 'id="tenant-domain" name="domain" value="keine domäne"' in bad.text
    assert 'aria-describedby="tenant-domain-error"' in bad.text
    assert 'id="tenant-name" name="name" value="X"' in bad.text
    assert 'id="tenant-number" name="number" value="14"' in bad.text
    tenant = admin.app.state.adperm.state.repository.tenants()[0]
    ok = admin.post("/admin/adperm/check", data={"csrf_token": t, "tenant": str(tenant.id)})
    assert "AD-Prüfung Neu: erfolgreich" in ok.text
    fake.fail = True
    failed = admin.post("/admin/adperm/check", data={"csrf_token": t, "tenant": str(tenant.id)})
    assert "AD nicht erreichbar" in failed.text


def test_tenant_needs_a_number(admin: TestClient) -> None:
    """Die Mandant-Nr ist Pflicht; aus der Domäne leitet das Portal keine ab."""
    page = admin.get("/admin/adperm").text
    field = page.split('id="tenant-number"')[1].split(">")[0]
    assert " required" in field
    repository = admin.app.state.adperm.state.repository
    base = {"csrf_token": csrf_from(page), "name": "Mandant N", "domain": "domain42.example"}
    for number in ({}, {"number": ""}, {"number": "  "}):
        bad = admin.post("/admin/adperm/tenant", data={**base, **number})
        assert bad.status_code == 400
        assert '<a href="#tenant-number">Mandant-Nr darf nicht leer sein.</a>' in bad.text
        assert 'aria-describedby="tenant-number-error"' in bad.text
        assert 'id="tenant-name" name="name" value="Mandant N"' in bad.text
        assert 'id="tenant-domain" name="domain" value="domain42.example"' in bad.text
        assert repository.tenants() == []
    long = admin.post("/admin/adperm/tenant", data={**base, "number": "1" * 201})
    assert long.status_code == 400
    assert "Mandant-Nr: höchstens 200 Zeichen." in long.text
    done = admin.post(
        "/admin/adperm/tenant", data={**base, "number": " 7 "}, follow_redirects=False
    )
    assert done.status_code == 303
    assert [(t.domain, t.number) for t in repository.tenants()] == [("domain42.example", "7")]


def test_tenant_number_can_be_corrected(admin: TestClient) -> None:
    """Ein Tippfehler lässt sich berichtigen; vorhandene Aufträge behalten ihre Nummer."""
    repository = admin.app.state.adperm.state.repository
    first = repository.add_tenant("Mandant A", "a.example", "12")
    second = repository.add_tenant("Mandant B", "b.example", "30")
    order = {
        "actor": "admin",
        "start_user": "amuster",
        "tenant": "Mandant A",
        "tenant_number": "12",
        "ad_group": "Gruppe",
        "action": "ADD",
        "username": "kmuster",
        "display_name": "Muster, Kim",
        "csv_file": "ADD.csv",
    }
    repository.record_orders([order])
    page = admin.get("/admin/adperm").text
    assert f'id="number-t{first}" name="number" value="12"' in page
    assert "Dieselbe Nummer hat auch" not in page
    base = {"csrf_token": csrf_from(page), "tenant": str(first), "open": f"t{first}"}

    def post(**values: str):  # type: ignore[no-untyped-def]
        return admin.post(
            "/admin/adperm/tenant-number", data={**base, **values}, follow_redirects=False
        )

    for number, reason in (
        ({}, "Mandant-Nr darf nicht leer sein."),
        ({"number": "  "}, "Mandant-Nr darf nicht leer sein."),
        ({"number": "1" * 201}, "Mandant-Nr: höchstens 200 Zeichen."),
    ):
        bad = post(**number)
        assert bad.status_code == 400
        assert f'<a href="#number-t{first}">{reason}</a>' in bad.text
        assert f'<details id="adperm-t{first}" open>' in bad.text
    assert post(number="13", tenant="99999").status_code == 400
    assert post(number="13", csrf_token="falsch").status_code == 403
    assert [t.number for t in repository.tenants()] == ["12", "30"]

    done = post(number=" 13 ")
    assert done.status_code == 303
    assert done.headers["location"] == f"/admin/adperm?msg=saved&open=t{first}#adperm-t{first}"
    assert [t.number for t in repository.tenants()] == ["13", "30"]
    with repository._db.read_snapshot() as conn:
        assert [row[0] for row in conn.execute("SELECT tenant_number FROM ad_orders")] == ["12"]
    assert "Mandant Mandant A: Mandant-Nr 12 → 13" in admin.get("/admin/audit").text
    # Doppelte Nummern bleiben erlaubt wie beim Anlegen, die Seite nennt sie.
    assert post(number="30").status_code == 303
    page = admin.get(f"/admin/adperm?open=t{second}").text
    assert "Dieselbe Nummer hat auch: Mandant A." in page


def test_delete_needs_confirmation(admin: TestClient) -> None:
    add_config(admin)
    repository = admin.app.state.adperm.state.repository
    tenant = next(t for t in repository.tenants() if t.name == "Mandant A")
    app = tenant.applications[0]
    group = app.groups[0]
    t = token(admin)
    listing = admin.get("/admin/adperm").text
    assert f'href="/admin/adperm/delete?what=tenant&amp;id={tenant.id}"' in listing
    assert '<details class="confirm-delete">' in listing
    # Bestätigungsseite nennt, was mitgelöscht wird.
    page = admin.get(f"/admin/adperm/delete?what=tenant&id={tenant.id}")
    assert page.status_code == 200
    assert "<h2>Mandant löschen?</h2>" in page.text
    groups = sum(len(a.groups) for a in tenant.applications)
    assert f"{len(tenant.applications)} Applikation" in page.text
    assert f"{groups} AD-Gruppe" in page.text
    assert admin.get("/admin/adperm/delete?what=tenant&id=99999").status_code == 404
    assert admin.get("/admin/adperm/delete?what=user&id=1").status_code == 404
    # Ohne Bestätigung bleibt alles stehen.
    for what, item in (("tenant", tenant.id), ("application", app.id), ("group", group.id)):
        refused = admin.post(
            "/admin/adperm/delete", data={"csrf_token": t, "what": what, "id": str(item)}
        )
        assert refused.status_code == 400
        assert "Bitte das Löschen bestätigen." in refused.text
    assert repository.impact("group", group.id) is not None
    done = admin.post(
        "/admin/adperm/delete",
        data={"csrf_token": t, "what": "group", "id": str(group.id), "confirm": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert repository.impact("group", group.id) is None
    gone = admin.post(
        "/admin/adperm/delete",
        data={"csrf_token": t, "what": "tenant", "id": str(tenant.id), "confirm": "1"},
        follow_redirects=False,
    )
    assert gone.status_code == 303
    assert repository.impact("tenant", tenant.id) is None
    assert repository.impact("application", app.id) is None
    audit = admin.get("/admin/audit").text
    assert "Mandant Mandant A" in audit


# --- Auftrag ---


def test_order_needs_ad_account(admin: TestClient) -> None:
    add_config(admin)
    response = send(admin, "ADD", "ebeispiel")
    assert response.status_code == 400
    assert "kein AD-Kontoname eingetragen" in response.text


def test_selection_focus_and_button_labels(admin: TestClient) -> None:
    add_config(admin)
    tenant, app, group = ids(admin)
    first = admin.get("/adperm/").text
    assert "autofocus" not in first
    assert ">Applikationen anzeigen</button>" in first
    after_tenant = admin.get(f"/adperm/?tenant={tenant}").text
    assert 'id="field-application" name="application" data-autosubmit autofocus' in after_tenant
    assert ">AD-Gruppen anzeigen</button>" in after_tenant
    after_app = admin.get(f"/adperm/?tenant={tenant}&application={app}").text
    assert 'id="field-group" name="group" data-autosubmit autofocus' in after_app
    assert ">Mitglieder anzeigen</button>" in after_app
    full = admin.get(f"/adperm/?tenant={tenant}&application={app}&group={group}").text
    assert 'id="field-users" name="users" autofocus' in full


def test_empty_order_marks_the_users_field(admin: TestClient, repository: Repository) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    response = send(admin, "ADD", "  ")
    assert response.status_code == 400
    assert '<a href="#field-users">Keine Benutzer eingegeben.</a>' in response.text
    assert 'aria-describedby="field-users-error"' in response.text
    assert "<title>Fehler: Auftrag" in response.text


def test_order_writes_csv_in_the_agreed_format(
    admin: TestClient, repository: Repository, env: dict[str, str]
) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    page = send(admin, "ADD", "ebeispiel\nmmuster\nMuster\nniemand\n EBEISPIEL ")
    assert page.status_code == 200
    assert "1 Auftrag/Aufträge abgelegt" in page.text
    assert "mehrdeutig" in page.text
    assert "nicht gefunden" in page.text
    assert "Schon Mitglied" in page.text  # mmuster ist bereits in der Gruppe
    files = list(Path(env["AD_CSV_PATH_ADD"]).parent.glob("ADD_*.csv"))
    assert len(files) == 1
    raw = files[0].read_bytes()
    # Byte für Byte: Das abnehmende Skript liest genau dieses Format.
    assert re.fullmatch(r"ADD_\d{8}_\d{6}\.csv", files[0].name)
    assert raw == (
        b"\xef\xbb\xbf"
        b'"UserName","Mandant","Mandant-Nr","ADGroup","Action","StartUser"\r\n'
        b'"ebeispiel","Mandant A","11","Gruppe-SAP-Lesen","ADD","amuster"\r\n'
    )
    rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
    assert rows == [
        {
            "UserName": "ebeispiel",
            "Mandant": "Mandant A",
            "Mandant-Nr": "11",
            "ADGroup": "Gruppe-SAP-Lesen",
            "Action": "ADD",
            "StartUser": "amuster",
        }
    ]
    orders = admin.get("/adperm/orders").text
    assert "ebeispiel" in orders
    assert "amuster" in orders
    audit = AuditLog(Database(load_settings_api(env).database_path)).entries(actor="admin")
    # Seit 1.41.0 ein fachlicher Eintrag statt Methode und Pfad.
    assert any(e.action == "AD-Auftrag senden" for e in audit)
    assert not any(e.action == "POST /adperm/send" for e in audit)


def test_remove_only_members(
    admin: TestClient, repository: Repository, env: dict[str, str]
) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    nothing = send(admin, "REMOVE", "ebeispiel")
    assert "Keine Änderungen notwendig" in nothing.text
    done = send(admin, "REMOVE", "mmuster")
    assert "1 Auftrag/Aufträge abgelegt" in done.text
    assert list(Path(env["AD_CSV_PATH_REMOVE"]).parent.glob("REMOVE_*.csv"))


def test_nested_members_are_marked_and_not_removed(
    admin: TestClient, repository: Repository, fake: FakeDirectory, env: dict[str, str]
) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    nested = replace(fake.users["ebeispiel"], via="Gruppe-Unter (firma.example)")
    fake.members_of["Gruppe-SAP-Lesen"].append(nested)
    tenant, app, group = ids(admin)
    page = admin.get(f"/adperm/?tenant={tenant}&application={app}&group={group}").text
    assert (
        '<li class="nested" title="Über verschachtelte Gruppe: Gruppe-Unter (firma.example)">'
        in page
    )
    assert "Orange: Mitglied über eine verschachtelte Gruppe" in page
    result = send(admin, "REMOVE", "ebeispiel")
    assert "Nicht entfernbar" in result.text
    assert "über Gruppe-Unter (firma.example)" in result.text
    assert "Nichts abgelegt" in result.text
    assert not list(Path(env["AD_CSV_PATH_REMOVE"]).parent.glob("REMOVE_*.csv"))
    check = admin.post(
        "/adperm/resolve",
        data={
            "csrf_token": csrf_from(page),
            "tenant": str(tenant),
            "application": str(app),
            "group": str(group),
            "users": "ebeispiel" + chr(10) + "mmuster",
        },
    ).json()["results"]
    assert [r["nested"] for r in check] == ["Gruppe-Unter (firma.example)", None]


def test_ad_failure_is_reported(
    admin: TestClient, repository: Repository, fake: FakeDirectory
) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    fake.fail = True
    response = send(admin, "ADD", "ebeispiel")
    assert response.status_code == 400
    assert "AD nicht erreichbar" in response.text


def test_resolve_endpoint_is_not_audited(admin: TestClient, env: dict[str, str]) -> None:
    add_config(admin)
    tenant, app, group = ids(admin)
    page = admin.get(f"/adperm/?tenant={tenant}&application={app}&group={group}")
    response = admin.post(
        "/adperm/resolve",
        data={
            "csrf_token": csrf_from(page.text),
            "tenant": str(tenant),
            "application": str(app),
            "group": str(group),
            "users": "mmuster\nMuster\nab\nebeispiel",
        },
    )
    results = response.json()["results"]
    assert results[0]["user"] == "mmuster - Muster, Max"
    assert results[0]["member"] is True  # schon in Gruppe-SAP-Lesen
    assert results[1]["status"] == "ambiguous"
    assert results[1]["member"] is None
    assert results[2]["member"] is False  # ebeispiel; "ab" ist zu kurz und fehlt
    assert len(results) == 3
    audit = AuditLog(Database(load_settings_api(env).database_path)).entries()
    assert not any("/adperm/resolve" in e.action for e in audit)


def test_member_cache_is_short_lived(
    admin: TestClient, fake: FakeDirectory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infraportal.adperm import orders

    service = admin.app.state.adperm.state.service
    assert set(service.member_names("Gruppe-SAP-Lesen", "a.example")) == {"mmuster"}
    fake.members_of["Gruppe-SAP-Lesen"].append(fake.users["ebeispiel"])
    assert set(service.member_names("Gruppe-SAP-Lesen", "a.example")) == {
        "mmuster"
    }  # zwischengespeichert
    clock = orders.time.monotonic() + orders.MEMBER_CACHE_SECONDS + 1
    monkeypatch.setattr(orders.time, "monotonic", lambda: clock)
    assert set(service.member_names("Gruppe-SAP-Lesen", "a.example")) == {"mmuster", "ebeispiel"}


def test_members_are_shown(admin: TestClient) -> None:
    add_config(admin)
    tenant, app, group = ids(admin)
    page = admin.get(f"/adperm/?tenant={tenant}&application={app}&group={group}")
    assert "Mitglieder (1)" in page.text
    assert "mmuster - Muster, Max" in page.text


# --- Rechte ---


def _second(admin: TestClient, username: str) -> TestClient:
    client = TestClient(admin.app, base_url=str(admin.base_url))
    client.__enter__()
    page = client.get("/login")
    client.post(
        "/login",
        data={"csrf_token": csrf_from(page.text), "username": username, "password": OTHER},
    )
    return client


def test_rights(admin: TestClient, repository: Repository) -> None:
    add_config(admin)
    repository.create_user("leser", OTHER, ROLE_VIEWER, apps=["adperm"])
    repository.create_user("ohne", OTHER, ROLE_USER, apps=["firewall"])
    repository.create_user("nutzer", OTHER, ROLE_USER, apps=["adperm"])
    viewer = _second(admin, "leser")
    try:
        assert viewer.get("/adperm/").status_code == 200
        assert viewer.get("/admin/adperm").status_code == 403
        tenant, app, group = ids(admin)
        page = viewer.get(f"/adperm/?tenant={tenant}&application={app}&group={group}")
        assert 'class="read-only"' in page.text
        denied = viewer.post(
            "/adperm/send", data={"csrf_token": csrf_from(page.text), "users": "x"}
        )
        assert denied.status_code == 403
    finally:
        viewer.__exit__(None, None, None)
    nobody = _second(admin, "ohne")
    try:
        assert nobody.get("/adperm/").status_code == 403
    finally:
        nobody.__exit__(None, None, None)
    user = _second(admin, "nutzer")
    try:
        assert user.get("/admin/adperm").status_code == 403
        assert "Konfiguration" not in user.get("/adperm/").text.split("<main")[0]
    finally:
        user.__exit__(None, None, None)


def test_admin_sets_ad_account(admin: TestClient, repository: Repository) -> None:
    repository.create_user("nutzer", OTHER, ROLE_USER)
    page = admin.get("/admin/users")
    response = admin.post(
        "/admin/users/ad-account",
        data={"csrf_token": csrf_from(page.text), "username": "nutzer", "ad_account": "amuster"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert row.ad_account == "amuster"
    bad = admin.post(
        "/admin/users/ad-account",
        data={"csrf_token": csrf_from(page.text), "username": "nutzer", "ad_account": "a,b"},
    )
    assert bad.status_code == 400


def test_api_lists_orders(admin: TestClient, repository: Repository) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    send(admin, "ADD", "ebeispiel")
    response = admin.get("/api/v1/adperm/orders", headers={"Authorization": "Bearer " + "r" * 40})
    assert response.status_code == 200
    item = response.json()[0]
    assert (item["username"], item["action"], item["start_user"]) == ("ebeispiel", "ADD", "amuster")


# --- Vorschlagsliste Mandant ---


def _tenant_list(client: TestClient) -> list[str]:
    store = client.app.state.adperm.state  # nur, um sicherzugehen, dass die App läuft
    assert store is not None
    page = client.get("/suggestions")
    assert page.status_code == 200
    return page.text


def test_config_offers_tenant_suggestions(admin: TestClient) -> None:
    page = admin.get("/admin/adperm")
    assert 'list="tenant-suggestions"' in page.text
    assert '<option value="Mandant A-01">' in page.text  # aus der vorbelegten gemeinsamen Liste


def test_new_tenant_extends_the_list(admin: TestClient) -> None:
    admin.post(
        "/admin/adperm/tenant",
        data={
            "csrf_token": token(admin),
            "name": "Mandant A-01",
            "domain": "mandant-a.example",
            "number": "1",
        },
    )
    admin.post(
        "/admin/adperm/tenant",
        data={
            "csrf_token": token(admin),
            "name": "Ganz Neu",
            "domain": "neu.example",
            "number": "2",
        },
    )
    assert "Ganz Neu" in _tenant_list(admin)
    page = admin.get("/admin/adperm")
    assert page.text.count('<option value="Mandant A-01">') == 1  # kein Duplikat in der Liste


def test_tenant_name_without_comma(admin: TestClient) -> None:
    bad = admin.post(
        "/admin/adperm/tenant",
        data={"csrf_token": token(admin), "name": "A, B", "domain": "a.example", "number": "1"},
    )
    assert bad.status_code == 400
    assert "kein Komma" in bad.text


def test_rename_in_list_renames_ad_tenant(admin: TestClient) -> None:
    add_config(admin)
    page = admin.get("/suggestions")
    response = admin.post(
        "/suggestions/tenants/rename",
        data={
            "csrf_token": csrf_from(page.text),
            "old": "Mandant A",
            "new": "Mandant Alpha",
            "apply": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code in {200, 303}
    names = [t.name for t in admin.app.state.adperm.state.repository.tenants()]
    assert "Mandant Alpha" in names
    assert "Mandant A" not in names


def test_admin_tab_replaces_app_config(admin: TestClient, env: dict[str, str]) -> None:
    assert admin.get("/adperm/config").status_code == 404
    page = admin.get("/admin/adperm")
    assert page.status_code == 200
    assert 'aria-label="Verwaltung"' in page.text
    assert 'href="/admin/adperm" aria-current="page"' in page.text
    assert 'href="/admin/adperm"' in admin.get("/adperm/").text  # Knopf "Verwaltung" für Admins
    admin.post(
        "/admin/adperm/tenant",
        data={
            "csrf_token": csrf_from(page.text),
            "name": "Protokolliert",
            "domain": "p.example",
            "number": "1",
        },
    )
    entries = AuditLog(Database(load_settings_api(env).database_path)).entries(actor="admin")
    assert any(
        e.action == "AD-Berechtigungen: tenant" and e.target == "Mandant Protokolliert"
        for e in entries
    )


# --- Liste ausklappbar (1.25.0) ------------------------------------------------------------


def _tree(page: str) -> str:
    return page.split('<ul class="tree adperm-tree">', 1)[1].split("</section>")[0]


def _ids(client: TestClient) -> tuple[int, int, int]:
    repository = client.app.state.adperm.state.repository
    tenant = next(t for t in repository.tenants() if t.name == "Mandant A")
    app = tenant.applications[0]
    return tenant.id, app.id, app.groups[0].id


def test_list_is_collapsed_with_counts(admin: TestClient) -> None:
    add_config(admin)
    tenant, app, _ = _ids(admin)
    page = admin.get("/admin/adperm").text
    assert f'<details id="adperm-t{tenant}">' in page
    assert f'<details id="adperm-a{app}">' in page
    assert " open>" not in _tree(page)
    assert "AD-Gruppe" in page
    assert 'href="/admin/adperm?open=all">Alle aufklappen</a>' in page


def test_open_parameter(admin: TestClient) -> None:
    add_config(admin)
    tenant, app, _ = _ids(admin)
    everything = admin.get("/admin/adperm?open=all").text
    assert f'<details id="adperm-t{tenant}" open>' in everything
    assert f'<details id="adperm-a{app}" open>' in everything
    # Eine Applikation offen heißt: ihr Mandant auch.
    one = admin.get(f"/admin/adperm?open=a{app}").text
    assert f'<details id="adperm-t{tenant}" open>' in one
    assert f'<details id="adperm-a{app}" open>' in one
    # Unbekannte Werte werden ignoriert.
    bad = admin.get('/admin/adperm?open="><b>x').text
    assert " open>" not in _tree(bad)
    assert '"><b>x' not in bad


def test_actions_keep_entry_open(admin: TestClient) -> None:
    add_config(admin)
    tenant, app, group = _ids(admin)
    t = token(admin)
    added = admin.post(
        "/admin/adperm/group",
        data={"csrf_token": t, "application": str(app), "name": "Gruppe-Neu", "open": f"a{app}"},
        follow_redirects=False,
    )
    assert added.status_code == 303
    assert added.headers["location"].endswith(f"&open=a{app}#adperm-a{app}")
    deleted = admin.post(
        "/admin/adperm/delete",
        data={
            "csrf_token": t,
            "what": "group",
            "id": str(group),
            "confirm": "1",
            "open": f"a{app}",
        },
        follow_redirects=False,
    )
    assert deleted.headers["location"].endswith(f"#adperm-a{app}")
    new_app = admin.post(
        "/admin/adperm/application",
        data={"csrf_token": t, "tenant": str(tenant), "name": "App Neu", "team": "Betrieb"},
        follow_redirects=False,
    )
    assert "&open=a" in new_app.headers["location"]
    # Fehler (leerer Name): Seite direkt, Eintrag bleibt offen.
    error = admin.post(
        "/admin/adperm/group",
        data={"csrf_token": t, "application": str(app), "name": " ", "open": f"a{app}"},
    )
    assert error.status_code == 400
    assert f'<details id="adperm-a{app}" open>' in error.text
    # Eingeschleuste Werte landen nicht in der Weiterleitung.
    sneaky = admin.post(
        "/admin/adperm/delete",
        data={
            "csrf_token": t,
            "what": "application",
            "id": str(app),
            "confirm": "1",
            "open": "x#evil",
        },
        follow_redirects=False,
    )
    assert sneaky.headers["location"] == "/admin/adperm?msg=deleted"


def test_application_team_is_required_and_can_be_changed(
    admin: TestClient, env: dict[str, str]
) -> None:
    """Seit 3.45.0: Sachgebiet der Applikation (Sachgebiet-Einschränkung)."""
    t = csrf_from(admin.get("/admin/adperm").text)
    admin.post(
        "/admin/adperm/tenant",
        data={"csrf_token": t, "name": "Mandant S", "domain": "s.example", "number": "19"},
    )
    repository = AdRepository(Database(load_settings_api(env).database_path))
    tenant = next(item.id for item in repository.tenants() if item.name == "Mandant S")
    refused = admin.post(
        "/admin/adperm/application",
        data={"csrf_token": t, "tenant": str(tenant), "name": "Ohne", "team": " "},
    )
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert f'id="team-t{tenant}"' in refused.text
    done = admin.post(
        "/admin/adperm/application",
        data={"csrf_token": t, "tenant": str(tenant), "name": "Mit", "team": "Betrieb"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    app = next(a for item in repository.tenants() for a in item.applications if a.name == "Mit")
    assert app.team == "Betrieb"
    changed = admin.post(
        "/admin/adperm/application-team",
        data={"csrf_token": t, "application": str(app.id), "team": "Plattform"},
        follow_redirects=False,
    )
    assert changed.headers["location"].endswith(f"#adperm-a{app.id}")
    page = admin.get("/admin/adperm?open=all").text
    assert "AD-Gruppen · Plattform</span>" in page
    assert f'id="team-a{app.id}" name="team" value="Plattform"' in page
    empty = admin.post(
        "/admin/adperm/application-team",
        data={"csrf_token": t, "application": str(app.id), "team": ""},
    )
    assert empty.status_code == 400
    assert "AD-Berechtigungen: application-team" in admin.get("/admin/audit").text


def test_admin_sees_and_clears_the_azdo_name_but_does_not_set_it(
    admin: TestClient, repository: Repository
) -> None:
    """Das Konto in Azure DevOps liest das Portal mit dem Zugriffstoken der Person; die
    Verwaltung zeigt es an und kann es nur leeren."""
    repository.create_user("nutzer", OTHER, ROLE_USER)
    repository.set_azdo_name("nutzer", "nutzer@example.test")
    listed = admin.get("/admin/users", params={"q": "example.test"}).text
    assert "nutzer@example.test" in listed
    assert 'name="azdo_name"' not in listed
    assert ">Konto leeren</button>" in listed

    def post(**data: str):
        return admin.post(
            "/admin/users/azdo-name",
            data={"csrf_token": csrf_from(listed), "username": "nutzer", **data},
            follow_redirects=False,
        )

    def stored() -> str:
        return next(r for r in repository.user_rows() if r.username == "nutzer").azdo_name

    # Ein Wert wird abgelehnt, auch ein gültiger.
    refused = post(azdo_name="anders@example.test")
    assert refused.status_code == 400
    assert "nicht von Hand eingetragen" in refused.text
    assert stored() == "nutzer@example.test"

    cleared = post()
    assert cleared.status_code == 303
    assert "msg=azdo_name_cleared" in cleared.headers["location"]
    assert stored() == ""
    assert ">Konto leeren</button>" not in admin.get("/admin/users", params={"q": "nutzer"}).text
    with repository._db.connect() as conn:
        log = [
            tuple(row)
            for row in conn.execute(
                "SELECT action, target, outcome FROM audit_log WHERE action LIKE 'Azure-DevOps-%'"
            )
        ]
    assert log == [
        ("Azure-DevOps-Konto leeren", "nutzer", "Fehler"),
        ("Azure-DevOps-Konto leeren", "nutzer", "ok"),
    ]
    # Auch bei AD-Benutzern steht die Zeile; ihr Konto kommt nicht aus der Anmeldung.
    repository.create_user("ad.nutzer", OTHER, ROLE_USER)
    with repository._db.transaction() as conn:
        conn.execute(
            "UPDATE users SET ad_sid = 'S-1-5-21-1-2-3-1001', ad_domain = 'FIRMA',"
            " ad_account = 'ad.nutzer'"
            " WHERE username = 'ad.nutzer'"
        )
    page = admin.get("/admin/users", params={"q": "ad.nutzer"}).text
    assert 'id="ad-account-ad.nutzer"' not in page
    assert 'id="azdo-name-ad.nutzer"' in page


def test_resolve_shows_its_own_message_when_the_ad_fails(
    admin: TestClient, fake: FakeDirectory, caplog: pytest.LogCaptureFixture
) -> None:
    """Kein Ausnahmetext an den Browser, Typ und Text stehen im Log."""
    add_config(admin)
    tenant, app, group = ids(admin)
    page = admin.get(f"/adperm/?tenant={tenant}&application={app}&group={group}")
    fake.fail = True
    with caplog.at_level(logging.WARNING, logger="infraportal"):
        response = admin.post(
            "/adperm/resolve",
            data={
                "csrf_token": csrf_from(page.text),
                "tenant": str(tenant),
                "application": str(app),
                "group": str(group),
                "users": "mmuster",
            },
        )
    assert response.status_code == 502
    assert response.json() == {"error": AD_UNAVAILABLE}
    assert "AD nicht erreichbar." not in response.text
    assert "DirectoryError" in caplog.text
    assert "AD nicht erreichbar." not in caplog.text  # nur der Typ


def test_page_has_two_tabs_and_creating_folds_open(admin: TestClient) -> None:
    """Mandanten vorn, Anlegen als Knopf über der Liste."""
    page = admin.get("/admin/adperm").text
    assert page.index('<a id="tab-mandanten"') < page.index('<a id="tab-einstellungen"')
    assert 'href="#mandanten" data-tab-selected>Mandanten <span class="tab-count">0</span>' in page
    for key in ("mandanten", "einstellungen"):
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    # Ohne Mandanten ist das Formular offen; mit Mandanten ist es zu und steht über der Liste.
    assert '<details class="create-fold" id="mandant-neu" open>' in page
    add_config(admin)
    filled = admin.get("/admin/adperm").text
    assert '<details class="create-fold" id="mandant-neu">' in filled
    assert filled.index('id="mandant-neu"') < filled.index('<ul class="tree adperm-tree">')
    bad = admin.post(
        "/admin/adperm/tenant",
        data={"csrf_token": token(admin), "name": "X", "domain": "keine domäne", "number": "1"},
    )
    assert '<details class="create-fold" id="mandant-neu" open>' in bad.text
    assert 'href="#mandanten" data-tab-selected' in bad.text
    # Vom Speichern der Einstellungen kommt die Seite auf deren Reiter zurück.
    saved = admin.get("/admin/adperm?msg=settings_saved").text
    assert 'href="#einstellungen" data-tab-selected' in saved
    assert saved.index('id="einstellungen"') < saved.index("<dt>AD-Zugang</dt>")

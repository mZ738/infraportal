"""Vorschlagslisten: Speicher, Pflegeseite, Umbenennen über beide Anwendungen."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import CERTIFICATES_APP, FIREWALL_APP, Settings
from infraportal.db import Database
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import RuleInput, ServerInput
from infraportal.repository import Repository
from infraportal.suggestions import SuggestionStore, UnknownFieldError

from ..certificates.conftest import make_bundle
from ..conftest import csrf_from, login, make_client


@pytest.fixture
def database(settings: Settings) -> Database:
    db = Database(settings.database_path)
    db.migrate()
    return db


@pytest.fixture
def store(database: Database, settings: Settings) -> SuggestionStore:
    return SuggestionStore(database, settings.enabled_apps)


@pytest.fixture
def user(database: Database):
    return Repository(database).create_user("ops", "ein-langes-passwort")


def add_certificate(database: Database, user, serial: int = 1, **metadata: str) -> int:
    from infraportal.certificates.certparse import parse_certificate_file

    return CertificateRepository(database).add_certificate(
        parse_certificate_file(make_bundle(serial=serial).leaf_pem).certificate,
        metadata=CertificateMetadata(**metadata),
        source_filename=None,
        created_by=user,
    )


def add_rule(database: Database, user, tenants: str, *, team: str = "") -> int:
    repository = FirewallRepository(database)
    server_id = repository.create_server(
        ServerInput(
            name="web01", ip_address="10.0.10.5", network="10.0.10.0/24", team=team
        ).validated(),
        user,
    )
    repository.add_rule(
        server_id,
        RuleInput(
            server_role="destination", peer="10.0.20.0/24", ports="443", tenants=tenants
        ).validated("10.0.10.5"),
        user,
    )
    return server_id


def post(client: TestClient, path: str, **data: str):
    token = csrf_from(client.get("/suggestions").text)
    return client.post(path, data={"csrf_token": token, **data}, follow_redirects=False)


# --- Speicher -------------------------------------------------------------------------------


def test_defaults_for_kind_and_status(store: SuggestionStore) -> None:
    lists = store.for_forms()
    assert lists["kind"] == ["Intern", "Extern", "Sonstige"]
    assert lists["status"][0] == "Angelegt"
    assert "Ersetzt" in lists["status"]
    assert lists["tenants"][0] == "Mandant A-01"
    assert len(lists["tenants"]) == 2
    assert store.first("status") == "Angelegt"


def test_add_ignores_duplicates_and_blank_lines(store: SuggestionStore) -> None:
    assert store.add("tenants", ["Mandant A", "", "  Mandant   B ", "mandant a"]) == 2
    assert store.for_forms()["tenants"][-2:] == ["Mandant A", "Mandant B"]


def test_add_is_all_or_nothing(store: SuggestionStore) -> None:
    with pytest.raises(ValueError, match="kein Komma"):
        store.add("tenants", ["Gut", "A, B"])
    assert "Gut" not in store.for_forms()["tenants"]


def test_comma_allowed_only_in_single_value_fields(store: SuggestionStore) -> None:
    store.add("team", ["Netz, Server"])
    assert store.for_forms()["team"] == ["Netz, Server"]


def test_length_limits(store: SuggestionStore) -> None:
    with pytest.raises(ValueError, match="höchstens 100"):
        store.add("tenants", ["x" * 101])
    with pytest.raises(ValueError, match="höchstens 200"):
        store.add("team", ["x" * 201])


def test_unknown_field(store: SuggestionStore) -> None:
    with pytest.raises(UnknownFieldError):
        store.add("notes", ["x"])


def test_used_values_of_both_apps_are_suggested(
    database: Database, store: SuggestionStore, user
) -> None:
    store.add("tenants", ["Gepflegt"])
    add_certificate(database, user, tenants="Aus Zertifikat, gepflegt")
    add_rule(database, user, "Aus Regel")
    assert store.for_forms()["tenants"][-3:] == ["Gepflegt", "Aus Regel", "Aus Zertifikat"]
    overview = next(i for i in store.overview() if i.field.name == "tenants")
    managed = overview.managed[-1]
    assert managed.usage == ((CERTIFICATES_APP, 1),)
    assert [e.value for e in overview.unmanaged] == ["Aus Regel", "Aus Zertifikat"]
    assert overview.unmanaged[0].usage == ((FIREWALL_APP, 1),)


def test_rename_changes_both_apps_in_one_step(
    database: Database, store: SuggestionStore, user
) -> None:
    store.add("tenants", ["Alt"])
    cert_id = add_certificate(database, user, tenants="alt, Andere")
    server_id = add_rule(database, user, "Alt")
    assert store.rename("tenants", "Alt", "Neu", apply_to_records=True) == 2
    cert = CertificateRepository(database).get_certificate(cert_id)
    assert cert is not None
    assert cert.metadata.tenants == "Neu, Andere"
    rule = FirewallRepository(database).list_rules(server_id)[0]
    assert rule.tenants == "Neu"
    tenants = store.for_forms()["tenants"]
    assert "Neu" in tenants
    assert "Alt" not in tenants


def test_rename_merges_duplicates_within_a_record(
    database: Database, store: SuggestionStore, user
) -> None:
    cert_id = add_certificate(database, user, tenants="Alt, Neu")
    assert store.rename("tenants", "Alt", "Neu", apply_to_records=True) == 1
    cert = CertificateRepository(database).get_certificate(cert_id)
    assert cert is not None
    assert cert.metadata.tenants == "Neu"


def test_rename_without_apply_keeps_records(
    database: Database, store: SuggestionStore, user
) -> None:
    store.add("tenants", ["Alt"])
    cert_id = add_certificate(database, user, tenants="Alt")
    assert store.rename("tenants", "Alt", "Neu", apply_to_records=False) == 0
    cert = CertificateRepository(database).get_certificate(cert_id)
    assert cert is not None
    assert cert.metadata.tenants == "Alt"


def test_rename_failure_changes_nothing(database: Database, store: SuggestionStore, user) -> None:
    store.add("tenants", ["Alt"])
    with pytest.raises(ValueError, match="kein Komma"):
        store.rename("tenants", "Alt", "A, B", apply_to_records=True)
    assert store.for_forms()["tenants"][-1] == "Alt"


def test_delete_keeps_used_value(database: Database, store: SuggestionStore, user) -> None:
    store.add("tenants", ["Alt"])
    cert_id = add_certificate(database, user, tenants="Alt")
    assert store.delete("tenants", "ALT")
    overview = next(i for i in store.overview() if i.field.name == "tenants")
    assert [e.value for e in overview.unmanaged] == ["Alt"]
    cert = CertificateRepository(database).get_certificate(cert_id)
    assert cert is not None
    assert cert.metadata.tenants == "Alt"


def test_fields_follow_enabled_apps(database: Database) -> None:
    firewall_only = SuggestionStore(database, [FIREWALL_APP])
    assert list(firewall_only.fields) == [
        "tenants",
        "team",
        "environment",
        "products",
        "applications",
        "system",
        # Seit 3.37.0 für Client-Netze: Verantwortlich und Art des Netzes.
        "owner",
        "net_type",
    ]
    certificates_only = SuggestionStore(database, [CERTIFICATES_APP])
    assert "kind" in certificates_only.fields
    assert "system" in certificates_only.fields
    assert "environment" not in certificates_only.fields  # nur am Server (seit 2.6.0)


def test_usage_only_from_enabled_apps(database: Database, settings: Settings, user) -> None:
    add_rule(database, user, "Nur Firewall")
    assert (
        "Nur Firewall" not in SuggestionStore(database, [CERTIFICATES_APP]).for_forms()["tenants"]
    )


# --- Pflegeseite ----------------------------------------------------------------------------


def test_page_requires_login(client: TestClient) -> None:
    response = client.get("/suggestions", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fsuggestions"


def test_post_requires_login_and_csrf(logged_in: TestClient) -> None:
    denied = logged_in.post("/suggestions/tenants/add", data={"csrf_token": "x", "values": "A"})
    assert denied.status_code == 403
    logged_in.cookies.clear()
    anonymous = logged_in.post(
        "/suggestions/tenants/add", data={"values": "A"}, follow_redirects=False
    )
    assert anonymous.status_code == 303
    assert anonymous.headers["location"] == "/login?next=%2Fsuggestions"


def test_page_lists_entries_and_tabs(logged_in: TestClient) -> None:
    response = post(logged_in, "/suggestions/tenants/add", values="Mandant A\nMandant B")
    assert response.headers["location"] == "/suggestions?field=tenants&msg=suggestion_added"
    page = logged_in.get("/suggestions").text
    # Seit 3.18.0 mit Symbol vor dem Namen.
    assert re.search(
        r'<a href="/suggestions" aria-current="page"><svg .*?</svg>Vorschlagslisten</a>', page
    )
    assert 'href="/suggestions?field=tenants" aria-current="page">Mandant' in page
    assert 'aria-current="page">Mandant <span class="tab-count">4</span>' in page
    assert 'value="Mandant A"' in page
    for field in ("team", "products", "system", "kind", "status", "owner", "purpose"):
        assert f'href="/suggestions?field={field}"' in page
    assert "Die Liste wurde ergänzt." in logged_in.get(response.headers["location"]).text


def test_unknown_field_is_404(logged_in: TestClient) -> None:
    assert logged_in.get("/suggestions?field=notes").status_code == 404
    token = csrf_from(logged_in.get("/suggestions").text)
    response = logged_in.post("/suggestions/notes/add", data={"csrf_token": token, "values": "x"})
    assert response.status_code == 404


def test_add_error_keeps_input(logged_in: TestClient) -> None:
    response = post(logged_in, "/suggestions/tenants/add", values="Gut\nA, B")
    assert response.status_code == 400
    assert "Mandant: ein Eintrag darf kein Komma oder Semikolon enthalten" in response.text
    assert "Gut\nA, B</textarea>" in response.text


def test_rename_and_delete_through_page(logged_in: TestClient) -> None:
    post(logged_in, "/suggestions/tenants/add", values="Alt")
    renamed = post(logged_in, "/suggestions/tenants/rename", old="Alt", new="Neu", apply="1")
    assert renamed.status_code == 303
    assert "renamed=0" in renamed.headers["location"]
    assert 'value="Neu"' in logged_in.get(renamed.headers["location"]).text
    bad = post(logged_in, "/suggestions/tenants/rename", old="Neu", new="A, B")
    assert bad.status_code == 400
    deleted = post(logged_in, "/suggestions/tenants/delete", value="Neu")
    assert deleted.headers["location"] == "/suggestions?field=tenants&msg=suggestion_deleted"
    assert 'value="Neu"' not in logged_in.get("/suggestions?field=tenants").text


def test_forms_offer_portal_lists_in_both_apps(logged_in: TestClient) -> None:
    post(logged_in, "/suggestions/tenants/add", values="Mandant A")
    firewall = logged_in.get("/systems/servers/new?back=firewall").text
    assert re.search(r'<a href="/suggestions"><svg .*?</svg>Vorschlagslisten</a>', firewall)
    certificate = logged_in.get("/certmanager/certificates/new").text
    assert re.search(r'<a href="/suggestions"><svg .*?</svg>Vorschlagslisten</a>', certificate)


def test_page_shows_only_fields_of_enabled_apps(settings: Settings) -> None:
    only_firewall = replace(settings, enabled_apps=(FIREWALL_APP,))
    with make_client(only_firewall) as client:
        assert login(client).status_code == 303
        page = client.get("/suggestions").text
        assert 'href="/suggestions?field=tenants"' in page
        assert 'href="/suggestions?field=kind"' not in page
        assert client.get("/suggestions?field=kind").status_code == 404


def test_the_system_field_needs_its_application_to_write(store: SuggestionStore) -> None:
    """Ohne ``system_field`` bleibt die Liste lesbar; Schreiben scheitert laut statt still."""
    assert "system" in store.for_forms()
    for change in (
        lambda: store.add("system", ["web01.firma.example"]),
        lambda: store.import_lines("system", "web01.firma.example\n"),
        lambda: store.rename("system", "a.firma.example", "b.firma.example", apply_to_records=True),
        lambda: store.rename(
            "system", "a.firma.example", "b.firma.example", apply_to_records=False
        ),
    ):
        with pytest.raises(RuntimeError, match="ohne system_field"):
            change()
    with pytest.raises(ValueError, match="kein vollständiger Name"):
        store.add("system", ["web01"])
    assert store.for_forms()["system"] == []

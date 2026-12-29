"""Seit 1.34.0: Zertifikate verweisen auf ihre Systeme, die Vorschlagsliste ist die Systemliste."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import hostnames
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.dnslookup import Lookup
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import ServerInput
from infraportal.repository import User
from infraportal.systems.models import (
    ORIGIN_CERTIFICATE,
    ORIGIN_SUGGESTION,
    SystemConflictError,
    SystemInUseError,
)
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..certificates.conftest import make_bundle
from ..conftest import csrf_from, login, register_servers, system_suggestion_store
from .conftest import report

FQDN = "web01.firma.example"


def actor(settings: Settings) -> User:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        row = conn.execute("SELECT id, username FROM users ORDER BY id LIMIT 1").fetchone()
    return User(id=row[0], username=row[1], role="admin")


def add_certificate(settings: Settings, system: str, serial: int = 0x0A1B2C) -> int:
    pem = make_bundle(serial=serial).leaf_pem
    parsed = parse_certificate_file(pem).certificate
    return CertificateRepository(Database(settings.database_path)).add_certificate(
        parsed,
        metadata=CertificateMetadata.validated({"system": system}),
        source_filename="cert.pem",
        created_by=actor(settings),
    )


def certificate_system(settings: Settings, certificate_id: int) -> str:
    record = CertificateRepository(Database(settings.database_path)).get_certificate(certificate_id)
    assert record is not None
    return record.metadata.system


def links(settings: Settings) -> list[tuple[int, str, int]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT l.certificate_id, y.name, l.position FROM certificate_systems l"
            " JOIN systems y ON y.id = l.system_id ORDER BY l.certificate_id, l.position"
        ).fetchall()


# --- Liste von Namen ---------------------------------------------------------------------


def no_dns(name: str, suffixes: tuple[str, ...]) -> Lookup:
    return Lookup("", reason="nicht auflösbar")


def test_list_of_names_keeps_stored_short_names_and_collects_every_problem() -> None:
    names = ("Web01.Firma.Example", "alt01", "web01.firma.example", "neu01", "192.0.2.1")
    with pytest.raises(hostnames.HostnameError) as caught:
        hostnames.complete_list(names, stored=("ALT01",), finder=no_dns)
    message = str(caught.value)
    assert message.startswith("Server / System: „neu01“ ist kein vollständiger Name")
    assert "ein Name ist verlangt, keine IP-Adresse" in message
    assert message.count("Server / System:") == 1
    kept = hostnames.complete_list(names[:3], stored=("ALT01",), finder=no_dns)
    assert kept == (FQDN, "ALT01")


# --- Migration ---------------------------------------------------------------------------


def test_migration_from_schema_19_links_certificates_and_turns_suggestions_into_systems(
    tmp_path: Path,
) -> None:
    # Eigene Datei: Die Einstellungen der Systeme legen seit 4.0.0 schon die Datenbank an (Tokens).
    path = tmp_path / "schema19" / "portal.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:19]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 19")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at)"
            " VALUES (1, 'admin', 'x', 'admin', ?)",
            (stamp,),
        )
        columns = (
            "fingerprint_sha256, subject, issuer, serial_number, not_before, not_after,"
            " subject_alt_names_json, key_description, signature_algorithm, key_usage_json,"
            " extended_key_usage_json, is_ca, is_self_signed, pem, created_at, updated_at, system"
        )
        for number, system in (
            (1, "web01.firma.example, NAS, Web01.Firma.Example"),
            (2, ""),
            (3, "nas"),
        ):
            conn.execute(
                f"INSERT INTO certificates (id, {columns}) VALUES"  # noqa: S608
                " (?, ?, 'CN=x', 'CN=y', ?, ?, ?, '[]', 'EC', 'sha256', '[]', '[]', 0, 0, 'pem',"
                " ?, ?, ?)",
                (number, f"fp{number}", f"s{number}", stamp, stamp, stamp, stamp, system),
            )
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count,"
            " inventory, origin) VALUES (5, 'nas', ?, ?, 0, 'auto', 'firewall')",
            (stamp, stamp),
        )
        conn.executemany(
            "INSERT INTO suggestions (field, value) VALUES (?, ?)",
            [("system", "db01.firma.example"), ("system", "NAS"), ("team", "Betrieb")],
        )
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 20
    with closing(sqlite3.connect(path)) as conn:
        systems = conn.execute("SELECT name, origin FROM systems ORDER BY id").fetchall()
        linked = conn.execute(
            "SELECT certificate_id, system_id, position FROM certificate_systems"
            " ORDER BY certificate_id, position"
        ).fetchall()
        suggestions = conn.execute("SELECT field, value FROM suggestions ORDER BY id").fetchall()
        texts = conn.execute("SELECT id, system FROM certificates ORDER BY id").fetchall()
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    # „nas“ gab es schon; „Web01.Firma.Example“ ist derselbe Name wie der erste Eintrag.
    assert systems == [
        ("nas", "firewall"),
        ("web01.firma.example", "certificate"),
        ("db01.firma.example", "suggestion"),
    ]
    assert linked == [(1, 6, 0), (1, 5, 1), (3, 5, 0)]
    assert ("system", "NAS") not in suggestions
    assert ("system", "db01.firma.example") not in suggestions
    assert ("team", "Betrieb") in suggestions
    # Der Text bleibt, wie er war: Die Migration schreibt ihn nicht um.
    assert texts[0] == (1, "web01.firma.example, NAS, Web01.Firma.Example")
    assert problems == []


# --- Datenschicht ------------------------------------------------------------------------


def test_certificate_links_follow_the_field_and_create_missing_systems(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    systems = SystemRepository(database)
    certificate_id = add_certificate(settings, f"{FQDN}, dateiserver.firma.example")
    assert links(settings) == [
        (certificate_id, FQDN, 0),
        (certificate_id, "dateiserver.firma.example", 1),
    ]
    created = systems.find_by_name("dateiserver.firma.example")
    assert created is not None
    assert (created.origin, created.report_count) == (ORIGIN_CERTIFICATE, 0)
    assert systems.certificate_ids(created.id) == [certificate_id]

    CertificateRepository(database).update_metadata(
        certificate_id, CertificateMetadata.validated({"system": "dateiserver.firma.example"})
    )
    assert links(settings) == [(certificate_id, "dateiserver.firma.example", 0)]
    # Das System bleibt, auch wenn kein Zertifikat es mehr nennt.
    assert systems.find_by_name(FQDN) is not None
    assert CertificateRepository(database).delete_certificate(certificate_id)
    assert links(settings) == []
    assert systems.count_systems() == 2


def test_renaming_a_system_rewrites_the_certificate_field(
    client: TestClient, settings: Settings
) -> None:
    systems = SystemRepository(Database(settings.database_path))
    certificate_id = add_certificate(settings, f"a.firma.example, {FQDN}")
    system = systems.find_by_name(FQDN)
    systems.rename_system(system.id, "web02.firma.example")
    assert certificate_system(settings, certificate_id) == "a.firma.example, web02.firma.example"


def test_two_systems_with_data_become_one_and_keep_the_newer_report(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    systems = SystemRepository(database)
    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    older = systems.store_report(
        parse_report(report(name=FQDN, os={"family": "windows", "name": "Alt"})),
        now=now - timedelta(days=2),
    ).system_id
    systems.store_report(
        parse_report(report(name=FQDN, os={"family": "windows", "name": "Alt", "version": "2"})),
        now=now - timedelta(days=1),
    )
    newer = systems.store_report(
        parse_report(
            report(name="web01-neu.firma.example", os={"family": "windows", "name": "Neu"})
        ),
        now=now,
    ).system_id
    certificate_id = add_certificate(settings, "web01-neu.firma.example")
    server_id = FirewallRepository(database).create_server(
        ServerInput(name=FQDN, ip_address="192.0.2.10").validated(), actor(settings)
    )

    kept = systems.rename_system(older, "web01-neu.firma.example")
    assert kept == newer
    assert systems.count_systems() == 1
    merged = systems.get_system(kept)
    assert merged.os_name == "Neu"
    assert merged.name == "web01-neu.firma.example"
    # Der Verlauf des anderen Systems wandert mit, Server und Zertifikat hängen am Ergebnis.
    assert [change.new_version for change in systems.changes(kept)] == ["Alt 2"]
    assert systems.server_ids() == {kept: server_id}
    assert FirewallRepository(database).get_server(server_id).name == "web01-neu.firma.example"
    assert systems.certificate_ids(kept) == [certificate_id]


def test_a_system_in_use_by_a_certificate_is_not_deleted(
    client: TestClient, settings: Settings
) -> None:
    systems = SystemRepository(Database(settings.database_path))
    add_certificate(settings, FQDN)
    add_certificate(settings, FQDN, serial=0x0A1B2D)
    system = systems.find_by_name(FQDN)
    with pytest.raises(SystemInUseError, match="in 2 Zertifikaten"):
        systems.delete_system(system.id)
    assert systems.get_system(system.id) is not None


# --- Vorschlagsliste ---------------------------------------------------------------------


def test_the_system_list_is_the_list_of_systems(client: TestClient, settings: Settings) -> None:
    database = Database(settings.database_path)
    store = system_suggestion_store(database, settings.enabled_apps)
    systems = SystemRepository(database)
    with pytest.raises(ValueError, match="kein vollständiger Name"):
        store.add("system", ["web01"])
    assert store.add("system", [" Web01.Firma.Example ", FQDN, "db01.firma.example"]) == 2
    assert store.add("system", [FQDN]) == 0
    created = systems.find_by_name(FQDN)
    assert created.origin == ORIGIN_SUGGESTION
    assert systems.count_systems() == 2
    with closing(sqlite3.connect(settings.database_path)) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM suggestions WHERE field = 'system'").fetchone()[0]
            == 0
        )
    assert {FQDN, "db01.firma.example"} <= set(store.for_forms()["system"])

    certificate_id = add_certificate(settings, FQDN)
    changed = store.rename("system", FQDN, "db01.firma.example", apply_to_records=True)
    assert changed == 1
    # Umbenennen auf einen vorhandenen Namen führt beide Systeme zusammen.
    assert systems.count_systems() == 1
    assert certificate_system(settings, certificate_id) == "db01.firma.example"
    with pytest.raises(ValueError, match="gibt es nicht"):
        store.rename("system", "fehlt.firma.example", "x.firma.example", apply_to_records=True)


def test_renaming_two_servers_into_one_is_refused_in_the_list(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    firewall = FirewallRepository(database)
    for name, ip in (("a.firma.example", "192.0.2.10"), ("b.firma.example", "192.0.2.11")):
        firewall.create_server(ServerInput(name=name, ip_address=ip).validated(), actor(settings))
    store = system_suggestion_store(database, settings.enabled_apps)
    with pytest.raises(ValueError, match="beide Server haben Stammdaten"):
        store.rename("system", "a.firma.example", "b.firma.example", apply_to_records=True)
    assert isinstance(SystemConflictError("x"), ValueError)
    assert SystemRepository(database).count_systems() == 2


def test_renaming_in_the_list_counts_and_moves_server_and_certificates(
    client: TestClient, settings: Settings
) -> None:
    """Die Zahl nennt Server und Zertifikate des Systems; ihre Namen ziehen mit."""
    database = Database(settings.database_path)
    firewall = FirewallRepository(database)
    server_id = firewall.create_server(
        ServerInput(name=FQDN, ip_address="192.0.2.10").validated(), actor(settings)
    )
    first = add_certificate(settings, FQDN)
    second = add_certificate(settings, FQDN, serial=0x0A1B2D)
    store = system_suggestion_store(database, settings.enabled_apps)
    # Ohne „auch in den Einträgen“ entsteht nur das neue System; nichts wird umbenannt.
    assert store.rename("system", FQDN, "neu.firma.example", apply_to_records=False) == 0
    assert firewall.get_server(server_id).name == FQDN
    assert SystemRepository(database).count_systems() == 2

    changed = store.rename("system", FQDN, "Web02.Firma.Example", apply_to_records=True)
    assert changed == 3
    assert firewall.get_server(server_id).name == "web02.firma.example"
    assert certificate_system(settings, first) == "web02.firma.example"
    assert certificate_system(settings, second) == "web02.firma.example"
    assert [name for _id, name, _position in links(settings)] == ["web02.firma.example"] * 2
    assert SystemRepository(database).find_by_name(FQDN) is None


# --- Oberfläche --------------------------------------------------------------------------


def upload_with_system(client: TestClient, system: str):
    page = client.get("/certmanager/certificates/new")
    preview = client.post(
        "/certmanager/certificates/preview",
        data={"csrf_token": csrf_from(page.text)},
        files={"file": ("cert.pem", make_bundle().leaf_pem, "application/octet-stream")},
        follow_redirects=False,
    )
    review = preview.headers["location"]
    form = client.get(review)
    return review, client.post(
        review,
        data={"csrf_token": csrf_from(form.text), "system": system, "team": "Betrieb"},
        follow_redirects=False,
    )


def test_certificate_form_wants_full_names_and_links_the_systems(
    client: TestClient, settings: Settings
) -> None:
    login(client)
    review, refused = upload_with_system(client, "web01, dateiserver.firma.example")
    assert refused.status_code == 400
    assert "„web01“ ist kein vollständiger Name (FQDN)" in refused.text
    # Seit 2.5.0 nur vorhandene Server; angelegt wird in Server / Systeme.
    form = client.get(review)
    unknown = client.post(
        review,
        data={"csrf_token": csrf_from(form.text), "system": "web01.firma.example"},
        follow_redirects=False,
    )
    assert unknown.status_code == 400
    assert "„web01.firma.example“ gibt es noch nicht" in unknown.text
    assert 'href="/systems/servers/new?back=certificates" target="_blank"' in unknown.text
    register_servers(client, "web01.firma.example, dateiserver.firma.example")
    form = client.get(review)
    saved = client.post(
        review,
        data={
            "csrf_token": csrf_from(form.text),
            "system": "WEB01.firma.example, dateiserver.firma.example",
            "team": "Betrieb",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    certificate_id = int(saved.headers["location"].split("/certificates/")[1].split("?")[0])
    assert certificate_system(settings, certificate_id) == f"{FQDN}, dateiserver.firma.example"
    listed = client.get("/systems/").text
    assert "dateiserver.firma.example" in listed
    detail = client.get(
        f"/systems/systems/{SystemRepository(Database(settings.database_path)).find_by_name(FQDN).id}"
    ).text
    assert "Im Zertifikatsinventar anzeigen (1)" in detail


def test_an_older_short_name_on_a_certificate_can_stay_when_editing(
    client: TestClient, settings: Settings
) -> None:
    pem = make_bundle().leaf_pem
    certificate_id = CertificateRepository(Database(settings.database_path)).add_certificate(
        parse_certificate_file(pem).certificate,
        metadata=CertificateMetadata(system="NAS"),
        source_filename=None,
        created_by=actor(settings),
    )
    login(client)
    path = f"/certmanager/certificates/{certificate_id}/edit"
    register_servers(client, "web01.firma.example")
    form = client.get(path)
    kept = client.post(
        path,
        data={
            "csrf_token": csrf_from(form.text),
            "system": "nas, web01.firma.example",
            "team": "Betrieb",
        },
        follow_redirects=False,
    )
    assert kept.status_code == 303
    assert certificate_system(settings, certificate_id) == f"NAS, {FQDN}"
    form = client.get(path)
    refused = client.post(path, data={"csrf_token": csrf_from(form.text), "system": "nas, db01"})
    assert refused.status_code == 400
    assert "„db01“ ist kein vollständiger Name (FQDN)" in refused.text
    assert 'href="#field-system"' in refused.text


def test_delete_page_names_the_certificates(client: TestClient, settings: Settings) -> None:
    add_certificate(settings, FQDN)
    login(client)
    confirm = client.get("/systems/systems/1/delete").text
    refused = client.post("/systems/systems/1/delete", data={"csrf_token": csrf_from(confirm)})
    assert refused.status_code == 400
    assert "in 1 Zertifikat" in refused.text

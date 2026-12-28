"""Seit 1.38.0: Zertifikate auf dem Server mit Abgleich, Dienste ohne Windows-Dienste."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.repository import User
from infraportal.systems.models import is_windows_path
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository

from ..certificates.conftest import make_bundle
from ..conftest import login
from .conftest import AUTH, REPORT, report

FQDN = "web01.firma.example"


def der_sha256(bundle) -> str:
    der = bundle.leaf_cert.public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(der).hexdigest().upper()


def colon(hex_upper: str) -> str:
    return ":".join(hex_upper[i : i + 2] for i in range(0, 64, 2))


def cert_entry(sha: str, **changes: object) -> dict:
    entry = {
        "store": "My",
        "sha256": sha,
        "subject": "CN=web01.firma.example",
        "issuer": "CN=Beispiel-CA",
        "not_before": "2026-01-01T00:00:00Z",
        "not_after": "2027-01-01T00:00:00Z",
        "serial": "0A1B2C",
        "friendly_name": "",
        "private_key": True,
        "dns": ["web01.firma.example", "web01"],
    }
    entry.update(changes)
    return entry


@pytest.mark.parametrize(
    ("path", "windows"),
    [
        ("%SystemRoot%\\System32\\svchost.exe -k netsvcs -p", True),
        ("C:\\Windows\\system32\\lsass.exe", True),
        ('"C:\\Windows\\Microsoft.NET\\Framework64\\v4.0.30319\\SMSvcHost.exe"', True),
        ("system32\\DRIVERS\\x.sys", True),
        ('"C:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\4.18\\MsMpEng.exe"', True),
        ('"C:\\Program Files\\Windows Defender Advanced Threat Protection\\MsSense.exe"', True),
        ('"C:\\Program Files (x86)\\Microsoft\\EdgeUpdate\\MicrosoftEdgeUpdate.exe" /svc', True),
        ('"C:\\Program Files\\Qemu-ga\\qemu-ga.exe" -d --retry-path', False),
        ('"D:\\Apps\\Dienst\\dienst.exe"', False),
        ("", False),
    ],
)
def test_windows_services_are_recognised_by_their_path(path: str, windows: bool) -> None:
    assert is_windows_path(path) is windows


def test_certificates_are_parsed_and_the_fingerprint_is_normalised() -> None:
    sha = "ab" * 32
    parsed = parse_report(report(certificates=[cert_entry(sha), cert_entry(sha.upper())]))
    assert len(parsed.certificates) == 1
    certificate = parsed.certificates[0]
    assert certificate.fingerprint_sha256 == colon("AB" * 32)
    assert certificate.label == "web01.firma.example"
    assert certificate.private_key is True
    assert parse_report(report()).certificates == ()


@pytest.mark.parametrize(
    ("entry", "field"),
    [
        ({"sha256": "zu-kurz"}, r"certificates\[0\].sha256"),
        ({"not_after": "morgen"}, r"certificates\[0\].not_after"),
        ({"dns": "web01"}, r"certificates\[0\].dns"),
        ({"private_key": "vielleicht"}, r"certificates\[0\].private_key"),
    ],
)
def test_invalid_certificate_entries_name_the_field(entry: dict, field: str) -> None:
    with pytest.raises(ReportError, match=field):
        parse_report(report(certificates=[cert_entry("AB" * 32, **entry)]))


def add_to_inventory(settings: Settings, bundle) -> int:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        row = conn.execute("SELECT id, username FROM users ORDER BY id LIMIT 1").fetchone()
    return CertificateRepository(Database(settings.database_path)).add_certificate(
        parse_certificate_file(bundle.leaf_pem).certificate,
        metadata=CertificateMetadata(),
        source_filename=None,
        created_by=User(id=row[0], username=row[1], role="admin"),
    )


def test_server_certificates_are_matched_with_the_inventory(
    client: TestClient, settings: Settings
) -> None:
    known = make_bundle(serial=0x1001)
    inventory_id = add_to_inventory(settings, known)
    unknown = "CD" * 32
    data = report(
        name=FQDN,
        certificates=[
            cert_entry(der_sha256(known)),
            cert_entry(unknown, not_after="2026-11-20T00:00:00Z"),
            cert_entry("EF" * 32, private_key=False, store="WebHosting"),
        ],
    )
    assert client.post(REPORT, headers=AUTH, json=data).status_code == 200
    systems = SystemRepository(Database(settings.database_path))
    found = {c.fingerprint_sha256: c for c in systems.certificates(1)}
    assert found[colon(der_sha256(known))].inventory_id == inventory_id
    assert found[colon(unknown)].inventory_id is None
    # Nur Zertifikate mit privatem Schlüssel zählen als „nicht im Inventar“.
    assert systems.uninventoried_counts() == {1: 1}
    assert CertificateRepository(Database(settings.database_path)).found_on(
        colon(der_sha256(known))
    ) == [(1, FQDN, "My")]

    login(client)
    detail = client.get("/systems/systems/1").text
    assert 'Zertifikate auf dem Server <span class="muted">(3)' in detail
    assert f'href="/certmanager/certificates/{inventory_id}">im Inventar</a>' in detail
    assert "nicht im Inventar" in detail
    listed = client.get("/systems/").text
    assert "Zertifikat nicht im Inventar (1)" in listed
    assert FQDN in client.get("/systems/", params={"status": "unknown_cert"}).text

    page = client.get(f"/certmanager/certificates/{inventory_id}").text
    assert "<dt>Gefunden auf</dt>" in page
    assert 'href="/systems/systems/1#certificates">web01.firma.example</a>' in page

    # Eine neue Meldung ohne das Zertifikat entfernt den Fund.
    client.post(REPORT, headers=AUTH, json=report(name=FQDN, certificates=[]))
    assert (
        "Auf keinem inventarisierten System gefunden"
        in client.get(f"/certmanager/certificates/{inventory_id}").text
    )


def test_services_hide_windows_services_unless_asked(client: TestClient) -> None:
    services = [
        {
            "name": "Dhcp",
            "display_name": "DHCP-Client",
            "status": "Running",
            "start_type": "Automatic",
            "account": "NT Authority\\LocalService",
            "path": "%SystemRoot%\\system32\\svchost.exe -k LocalServiceNetworkRestricted -p",
        },
        {
            "name": "QEMU-GA",
            "display_name": "QEMU Guest Agent",
            "status": "Running",
            "start_type": "Automatic",
            "account": "LocalSystem",
            "path": '"C:\\Program Files\\Qemu-ga\\qemu-ga.exe" -d',
        },
    ]
    client.post(REPORT, headers=AUTH, json=report(name=FQDN, services=services))
    login(client)
    default = client.get("/systems/systems/1").text
    assert "QEMU Guest Agent" in default
    assert "DHCP-Client" not in default
    assert 'Dienste <span class="muted">(1 von 2)' in default
    assert "Alle zeigen (auch 1 Windows-Dienste)" in default
    every = client.get("/systems/systems/1", params={"dienste": "alle"}).text
    assert "DHCP-Client" in every
    assert "Ohne Windows-Dienste" in every


def test_migration_from_schema_22_adds_the_tables(tmp_path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        for script in _MIGRATIONS[:22]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 22")
        conn.execute(
            "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count)"
            " VALUES (4, 'web01.firma.example', ?, ?, 2)",
            (stamp, stamp),
        )
        conn.execute("INSERT INTO system_services (system_id, name) VALUES (4, 'Alt')")
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 23
    systems = SystemRepository(Database(path))
    assert systems.certificates(4) == []
    service = systems.services(4)[0]
    assert (service.name, service.image_path, service.is_windows) == ("Alt", "", False)

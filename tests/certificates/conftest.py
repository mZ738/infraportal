from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi.testclient import TestClient

from infraportal import security
from infraportal.certificates.repository import METADATA_COLUMNS, Repository
from infraportal.config import Settings, load_settings
from infraportal.db import Database
from infraportal.repository import Repository as UserRepository
from infraportal.web import create_app

from ..conftest import register_servers

TEST_PASSWORD = "korrekt-pferd-batterie"


@pytest.fixture(autouse=True)
def fast_scrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "_SCRYPT_N", 2**10)
    monkeypatch.setattr(security, "_DUMMY_HASH", None)


@dataclass
class CertBundle:
    ca_cert: x509.Certificate
    leaf_cert: x509.Certificate
    leaf_key: ec.EllipticCurvePrivateKey

    @property
    def leaf_pem(self) -> bytes:
        return self.leaf_cert.public_bytes(serialization.Encoding.PEM)

    @property
    def leaf_der(self) -> bytes:
        return self.leaf_cert.public_bytes(serialization.Encoding.DER)

    @property
    def chain_pem(self) -> bytes:
        return self.leaf_pem + self.ca_cert.public_bytes(serialization.Encoding.PEM)

    @property
    def key_pem(self) -> bytes:
        return self.leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )


def make_bundle(
    common_name: str = "app.firma.example",
    not_after: datetime | None = None,
    serial: int = 0x0A1B2C,
) -> CertBundle:
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Testlabor"),
                    x509.NameAttribute(NameOID.COMMON_NAME, common_name),
                ]
            )
        )
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(not_after or now + timedelta(days=90))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName(common_name),
                    x509.DNSName("alt.firma.example"),
                    x509.IPAddress(ipaddress.ip_address("192.0.2.10")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=True,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return CertBundle(ca_cert=ca_cert, leaf_cert=leaf_cert, leaf_key=leaf_key)


@pytest.fixture
def bundle() -> CertBundle:
    return make_bundle()


@pytest.fixture
def core_settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            "DATABASE_PATH": str(tmp_path / "test.sqlite3"),
            "COOKIE_SECURE": "false",
            "DISPLAY_TIMEZONE": "Europe/Berlin",
            "NOTIFY_ENABLED": "false",
            "BASE_URL": "https://certs.example.test",
            "BOOTSTRAP_ADMIN_USERNAME": "admin",
            "BOOTSTRAP_ADMIN_PASSWORD": TEST_PASSWORD,
        }
    )


@pytest.fixture
def settings(core_settings: Settings) -> Settings:
    return core_settings


class _Repository(Repository):
    """Für die Tests zusätzlich mit der Benutzerverwaltung des Portals."""

    def create_user(self, username: str, password: str):
        return UserRepository(self._db).create_user(username, password)


@pytest.fixture
def repository(core_settings: Settings) -> Repository:
    database = Database(core_settings.database_path)
    database.migrate()
    return _Repository(database)


class PrefixedClient(TestClient):
    """Testclient für das ganze Portal: Relative Pfade laufen unter dem Pfad des Moduls.

    Jede Antwort wird geprüft: Weiterleitungen und Links im HTML müssen den Pfad enthalten,
    außer sie führen zum Portal selbst. Location-Header kommen ohne Pfad zurück.
    """

    def __init__(self, app, prefix: str) -> None:
        super().__init__(app, base_url=f"http://testserver{prefix}")
        self.url_prefix = prefix

    def request(self, method, url, **kwargs):
        response = super().request(method, url, **kwargs)
        location = response.headers.get("location")
        if location is not None and location.startswith(self.url_prefix + "/"):
            response.headers["location"] = location[len(self.url_prefix) :]
        on_module = response.url.path.startswith(self.url_prefix + "/")
        if on_module and "text/html" in response.headers.get("content-type", ""):
            apps = r"certmanager/|firewall/|adperm/|systems/|software/|monitoring/|"
            apps += r"vulnerabilities/|sap/|tickets/|adcompare/|ticketboard/|adwatch/|reports/|"
            apps += r"automic/|licenses/|tasks/|docs/|git/|sappackages/|"
            allowed = (
                apps
                + r'logout"|suggestions|api"|info"|info/licenses"|account"|account/notifications'
                + r'|account/kalender|account#devops"'
            )
            allowed += r'|admin/|search"|news"|calendar"|"|-/'
            pattern = rf'(?:href|action|src)="/(?!{allowed})[^"]*"'
            unprefixed = re.findall(pattern, response.text)
            assert not unprefixed, f"Links ohne Pfad in {response.url}: {unprefixed}"
        return response


@pytest.fixture
def client(settings: Settings) -> Iterator[PrefixedClient]:
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/certmanager") as test_client:
        yield test_client


def csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]


def login(client: TestClient, username: str = "admin", password: str = TEST_PASSWORD):
    """Anmeldung im Portal; absolute Adressen, weil der Client unter dem Modulpfad läuft."""
    page = client.get("http://testserver/login")
    return client.post(
        "http://testserver/login",
        data={"username": username, "password": password, "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )


@pytest.fixture
def logged_in(client: TestClient) -> TestClient:
    response = login(client)
    assert response.status_code == 303
    return client


def preview(client: TestClient, content: bytes, filename: str = "cert.pem", replaces=None):
    """Schritt 1: Datei hochladen; bei Erfolg Weiterleitung auf den Prüfdialog."""
    page = client.get(f"/certificates/{replaces}/replace" if replaces else "/certificates/new")
    data = {"csrf_token": csrf_from(page.text)}
    if replaces:
        data["replaces_id"] = str(replaces)
    return client.post(
        "/certificates/preview",
        data=data,
        files={"file": (filename, content, "application/octet-stream")},
        follow_redirects=False,
    )


def confirm(client: TestClient, review_url: str, **fields: str):
    """Schritt 2: Felder im Prüfdialog ausfüllen und speichern."""
    page = client.get(review_url)
    # Wie ein Browser: alle Felder des Formulars werden mitgesendet, auch leere.
    data = dict.fromkeys(METADATA_COLUMNS, "")
    data["csrf_token"] = csrf_from(page.text)
    data["team"] = "Betrieb"  # Pflicht seit 3.45.0
    data.update(fields)
    if fields.get("system"):
        register_servers(client, fields["system"])
    return client.post(review_url, data=data, follow_redirects=False)


def upload(client: TestClient, content: bytes, filename: str = "cert.pem", **fields: str):
    """Kompletter Ablauf; liefert die Antwort des letzten durchlaufenen Schritts."""
    response = preview(client, content, filename)
    location = response.headers.get("location", "")
    if response.status_code != 303 or not location.startswith("/uploads/"):
        return response
    return confirm(client, location, **fields)

"""Seit 3.68.0: CSR auf dem Windows-Server erzeugen und das Zertifikat dort annehmen (WinRM)."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from infraportal.certificates.server_csr import (
    CHAIN_HINT,
    ServerCsr,
    accept_script,
    create_script,
    read_csr,
)
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.systems.config import InventorySettings
from infraportal.systems.control import ControlError

from .conftest import PrefixedClient, csrf_from

SECRET = "geheimes-Server-Passwort-123"


def _csr(name: str = "app.firma.example", key=None):
    key = key or ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = csr.public_bytes(serialization.Encoding.PEM).decode("ascii")
    # certreq schreibt „NEW CERTIFICATE REQUEST“ und CRLF.
    windows = pem.replace("CERTIFICATE REQUEST", "NEW CERTIFICATE REQUEST").replace("\n", "\r\n")
    return key, windows.encode("ascii")


def _issue(public_key, name: str = "app.firma.example") -> bytes:
    ca_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")]))
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


class FakeServer:
    def __init__(self) -> None:
        self.key, self.request = _csr()
        self.calls: list[tuple[str, str, str]] = []
        self.answer: str | None = None

    def __call__(self, host, username, password, script, settings, wait) -> str:
        assert password == SECRET
        self.calls.append((host, username, script))
        if self.answer is not None:
            return self.answer
        if "certreq.exe -q -new" in script:
            return "CSR " + base64.b64encode(self.request).decode("ascii")
        return "OK 0123456789ABCDEF0123456789ABCDEF01234567"


def _server(fake: FakeServer) -> ServerCsr:
    return ServerCsr(InventorySettings(), runner=fake, resolve=lambda host, port: ["10.0.0.5"])


def test_scripts_carry_data_only_as_base64() -> None:
    inf = "Subject = \"CN=x'; Remove-Item C:\\ -Recurse; '\"\r\n"
    script = create_script(inf)
    assert "Remove-Item C:" not in script.replace("Remove-Item -LiteralPath $dir", "")
    assert base64.b64encode(inf.encode("utf-16")).decode("ascii") in script
    assert "certreq.exe -q -new $inf $req" in script
    assert "finally { Remove-Item -LiteralPath $dir" in script
    accept = accept_script(b"\x30\x82")
    assert "certreq.exe -q -accept -machine $cer" in accept
    assert "Cert:\\LocalMachine\\My\\" in accept


def test_read_csr_accepts_certreq_output() -> None:
    _, data = _csr()
    created = read_csr(data)
    assert created.csr_pem.startswith("-----BEGIN CERTIFICATE REQUEST-----")
    assert created.subject == "CN=app.firma.example"
    assert len(created.public_key_sha256) == 64


def test_create_and_accept_results() -> None:
    fake = FakeServer()
    server = _server(fake)
    created = server.create("web01.firma.example", "INF", "admin", SECRET)
    assert created.subject == "CN=app.firma.example"
    assert server.accept("web01.firma.example", b"der", "admin", SECRET).startswith("0123")
    fake.answer = "ERROR 5 Zugriff verweigert"
    with pytest.raises(ControlError, match="certreq meldet: 5 Zugriff verweigert"):
        server.create("web01.firma.example", "INF", "admin", SECRET)
    fake.answer = "NOKEY ABC"
    with pytest.raises(ControlError, match="ohne privaten Schlüssel"):
        server.accept("web01.firma.example", b"der", "admin", SECRET)
    fake.answer = "ERROR -2146762486 Kette 0x800b010a (CERT_E_CHAINING)"
    with pytest.raises(ControlError) as caught:
        server.accept("web01.firma.example", b"der", "admin", SECRET)
    assert CHAIN_HINT.strip() in str(caught.value)
    fake.answer = ""
    with pytest.raises(ControlError, match="keine Anforderung"):
        server.create("web01.firma.example", "INF", "admin", SECRET)
    public = ServerCsr(InventorySettings(), runner=fake, resolve=lambda host, port: ["8.8.8.8"])
    with pytest.raises(ControlError, match="nicht erlaubt"):
        public.create("web01.firma.example", "INF", "admin", SECRET)


FORM = {
    "cn": "app.firma.example",
    "key": "p256",
    "usage": "server",
    "system": "web01.firma.example",
    "team": "Betrieb",
    "account": "FIRMA\\admin",
    "password": SECRET,
}


@pytest.fixture
def fake(logged_in: PrefixedClient) -> FakeServer:
    fake = FakeServer()
    server = logged_in.app.state.certificates.state.server_csr  # type: ignore[attr-defined]
    server.runner = fake
    server.resolve = lambda host, port: ["10.0.0.5"]
    return fake


def _create(client: PrefixedClient, **changes: str):
    page = client.get("/csr", params={"cn": "app.firma.example", "key": "p256"})
    assert "Direkt auf dem Server erzeugen" in page.text
    return client.post(
        "/csr/server",
        data={**FORM, **changes, "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )


def test_create_accept_and_import(
    logged_in: PrefixedClient, fake: FakeServer, settings: Settings
) -> None:
    created = _create(logged_in)
    assert created.status_code == 303
    location = created.headers["location"]
    assert re.fullmatch(r"/anforderungen/\d+\?msg=csr_created", location)
    host, account, script = fake.calls[-1]
    assert (host, account) == ("web01.firma.example", "FIRMA\\admin")
    assert "certreq.exe -q -new" in script
    page = logged_in.get(location)
    assert "-----BEGIN CERTIFICATE REQUEST-----" in page.text
    assert "Auf Server annehmen" in page.text
    assert "app.firma.example" in logged_in.get("/csr").text  # offene Anforderungen
    number = location.split("/")[2].split("?")[0]
    req = logged_in.get(f"/anforderungen/{number}/csr.req")
    assert req.headers["content-disposition"] == 'attachment; filename="app.firma.example.req"'

    # Ein Zertifikat mit anderem Schlüssel passt nicht.
    other = _issue(ec.generate_private_key(ec.SECP256R1()).public_key())
    page = logged_in.get(f"/anforderungen/{number}")
    wrong = logged_in.post(
        f"/anforderungen/{number}/annehmen",
        data={"account": "FIRMA\\admin", "password": SECRET, "csrf_token": csrf_from(page.text)},
        files={"file": ("issued.cer", other, "application/x-x509-ca-cert")},
        follow_redirects=False,
    )
    assert wrong.status_code == 400
    assert "gehört nicht zu dieser Anforderung" in wrong.text
    assert len(fake.calls) == 1

    issued = _issue(fake.key.public_key())
    accepted = logged_in.post(
        f"/anforderungen/{number}/annehmen",
        data={"account": "FIRMA\\admin", "password": SECRET, "csrf_token": csrf_from(page.text)},
        files={"file": ("issued.cer", issued, "application/x-x509-ca-cert")},
        follow_redirects=False,
    )
    assert accepted.status_code == 303
    assert accepted.headers["location"].startswith("/uploads/")
    assert "certreq.exe -q -accept -machine" in fake.calls[-1][2]
    review = logged_in.get(accepted.headers["location"])
    assert "app.firma.example" in review.text
    done = logged_in.get(f"/anforderungen/{number}").text
    assert "angenommen" in done
    assert "Auf Server annehmen" not in done
    with Database(settings.database_path).connect() as conn:
        rows = conn.execute("SELECT action, target FROM audit_log").fetchall()
    actions = [row[0] for row in rows]
    assert "CSR auf Server erzeugen" in actions
    assert "Zertifikat auf Server annehmen" in actions
    assert not any(SECRET in (row[1] or "") for row in rows)


def test_create_errors_keep_values(logged_in: PrefixedClient, fake: FakeServer) -> None:
    bad = _create(logged_in, system="web01", team="")
    assert bad.status_code == 400
    assert "Server: bitte den vollständigen DNS-Namen angeben." in bad.text
    assert "Sachgebiet: bitte angeben." in bad.text
    assert 'value="web01"' in bad.text
    assert SECRET not in bad.text
    assert fake.calls == []
    fake.answer = "ERROR 5 Zugriff verweigert"
    denied = _create(logged_in)
    assert denied.status_code == 400
    assert "certreq meldet: 5 Zugriff verweigert" in denied.text


def test_discard(logged_in: PrefixedClient, fake: FakeServer) -> None:
    location = _create(logged_in).headers["location"]
    number = location.split("/")[2].split("?")[0]
    page = logged_in.get(f"/anforderungen/{number}")
    gone = logged_in.post(
        f"/anforderungen/{number}/verwerfen",
        data={"csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert gone.headers["location"] == "/csr?msg=request_discarded"
    assert "verworfen" in logged_in.get(f"/anforderungen/{number}").text
    assert "Offene Anforderungen" not in logged_in.get("/csr").text
    assert logged_in.get("/anforderungen/999999").status_code == 404

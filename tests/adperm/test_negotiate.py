"""Anmeldung per Negotiate mit Channel Binding: Ablauf gegen Attrappen von ldap3 und pyspnego."""

from __future__ import annotations

import datetime
import importlib
from types import SimpleNamespace
from typing import Any

import pytest
import spnego
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from infraportal.adperm.config import load_ad_settings
from infraportal.env import ConfigError
from infraportal.integrations.ldap import directory as directory_module
from infraportal.integrations.ldap.directory import DirectoryError, LdapDirectory
from infraportal.integrations.ldap.negotiate import (
    NegotiateError,
    negotiate_bind,
    tls_channel_bindings,
)
from infraportal.integrations.ldap.settings import AdSettings

PASSWORD = "geheim-nicht-ausgeben"


def _certificate(algorithm: hashes.HashAlgorithm) -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dc1.firma.example")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, algorithm)
    )
    return cert.public_bytes(serialization.Encoding.DER)


class FakeConnection:
    def __init__(self, certificate: bytes, host_name: str | None = "dc1.firma.example") -> None:
        self.opened = False
        self.bound = False
        self.sasl_mechanism: str | None = None
        self.server = SimpleNamespace(host="firma.example")
        self.socket = SimpleNamespace(getpeercert=lambda binary_form=False: certificate)
        attributes = {"dnsHostName": host_name} if host_name else {}
        self.response = [{"attributes": attributes}]

    def open(self) -> None:
        self.opened = True

    def search(self, *_args: Any, **_kwargs: Any) -> bool:
        return True


class FakeContext:
    def __init__(self, rounds: int) -> None:
        self.rounds = rounds
        self.received: list[bytes | None] = []
        self.complete = False
        self.negotiated_protocol = "kerberos"

    def step(self, token: bytes | None = None) -> bytes:
        self.received.append(token)
        if len(self.received) >= self.rounds:
            self.complete = True
        return f"client-{len(self.received)}".encode()


@pytest.fixture
def fake_client() -> tuple[list[dict[str, Any]], FakeContext]:
    return [], FakeContext(rounds=2)


def _answers(monkeypatch: pytest.MonkeyPatch, answers: list[dict[str, Any]]) -> list[Any]:
    sent: list[Any] = []

    def send(connection: Any, _controls: Any, payload: Any) -> dict[str, Any]:
        sent.append((connection.sasl_mechanism, payload))
        return answers.pop(0)

    # Erst hier importieren: directory.py fängt die Import-Warnungen von ldap3 ab.
    sasl = importlib.import_module("ldap3.protocol.sasl.sasl")
    monkeypatch.setattr(sasl, "send_sasl_negotiation", send)
    return sent


def test_bind_runs_until_success(monkeypatch: pytest.MonkeyPatch, fake_client) -> None:
    calls, context = fake_client
    sent = _answers(
        monkeypatch,
        [
            {"result": 14, "saslCreds": b"server-1"},
            {"result": 0, "saslCreds": None},
        ],
    )
    conn = FakeConnection(_certificate(hashes.SHA256()))
    client = lambda user, password, **kw: calls.append({"user": user, **kw}) or context  # noqa: E731
    assert negotiate_bind(conn, "FIRMA\\svc", PASSWORD, client=client) == "kerberos"
    assert conn.opened
    assert conn.bound
    assert sent == [("GSS-SPNEGO", b"client-1"), ("GSS-SPNEGO", b"client-2")]
    assert context.received == [None, b"server-1"]
    call = calls[0]
    assert call["hostname"] == "dc1.firma.example"
    assert call["service"] == "ldap"
    # Über TLS weder Signieren noch Verschlüsseln anfordern, AD lehnt das über LDAPS ab.
    assert not call["context_req"] & spnego.ContextReq.integrity
    assert not call["context_req"] & spnego.ContextReq.confidentiality
    assert call["context_req"] & spnego.ContextReq.no_integrity
    data = call["channel_bindings"].application_data
    assert data.startswith(b"tls-server-end-point:")
    assert len(data) == 21 + 32


def test_bind_uses_server_host_without_dns_host_name(
    monkeypatch: pytest.MonkeyPatch, fake_client
) -> None:
    calls, context = fake_client
    _answers(monkeypatch, [{"result": 0, "saslCreds": None}])
    conn = FakeConnection(_certificate(hashes.SHA256()), host_name=None)
    context.rounds = 1
    client = lambda user, password, **kw: calls.append(kw) or context  # noqa: E731
    negotiate_bind(conn, "svc@firma.example", PASSWORD, client=client)
    assert calls[0]["hostname"] == "firma.example"


def test_rejection_names_code_but_never_the_password(
    monkeypatch: pytest.MonkeyPatch, fake_client
) -> None:
    _calls, context = fake_client
    _answers(
        monkeypatch,
        [
            {
                "result": 49,
                "description": "invalidCredentials",
                "message": (
                    "80090308: LdapErr: DSID-0C09, comment: AcceptSecurityContext error, "
                    "data 52e, v4f7c"
                ),
            }
        ],
    )
    conn = FakeConnection(_certificate(hashes.SHA256()))
    with pytest.raises(NegotiateError) as raised:
        negotiate_bind(conn, "FIRMA\\svc", PASSWORD, client=lambda *a, **k: context)
    assert str(raised.value) == "invalidCredentials, data 52e"
    assert PASSWORD not in str(raised.value)
    assert not conn.bound


def test_rejection_raised_by_ldap3_is_a_rejection(
    monkeypatch: pytest.MonkeyPatch, fake_client
) -> None:
    """Mit raise_exceptions=True wirft ldap3 LDAPInvalidCredentialsResult; das
    galt bis 1.27.0 als „AD nicht erreichbar“ statt als falsches Passwort."""
    from ldap3.core.exceptions import LDAPInvalidCredentialsResult

    _calls, context = fake_client
    sasl = importlib.import_module("ldap3.protocol.sasl.sasl")

    def send(_connection: Any, _controls: Any, _payload: Any) -> dict[str, Any]:
        raise LDAPInvalidCredentialsResult(
            result=49,
            description="invalidCredentials",
            message="80090308: LdapErr: DSID-0C09, comment: AcceptSecurityContext error, "
            "data 52e, v4f7c",
        )

    monkeypatch.setattr(sasl, "send_sasl_negotiation", send)
    conn = FakeConnection(_certificate(hashes.SHA256()))
    with pytest.raises(NegotiateError) as raised:
        negotiate_bind(conn, r"FIRMA\svc", PASSWORD, client=lambda *a, **k: context)
    assert str(raised.value) == "invalidCredentials, data 52e"
    assert not conn.bound


def test_channel_binding_follows_certificate_hash() -> None:
    data = tls_channel_bindings(_certificate(hashes.SHA384())).application_data
    assert len(data) == len(b"tls-server-end-point:") + 48


def test_bind_method_setting() -> None:
    base = {"AD_BIND_USER": "FIRMA\\svc", "AD_BIND_PASSWORD": "x"}
    assert load_ad_settings(base).bind_method == "negotiate"
    assert load_ad_settings({**base, "AD_BIND_METHOD": "Simple"}).bind_method == "simple"
    with pytest.raises(ConfigError, match="AD_BIND_METHOD"):
        load_ad_settings({**base, "AD_BIND_METHOD": "kerberos"})
    with pytest.raises(ConfigError, match="CN="):
        load_ad_settings({**base, "AD_BIND_USER": "CN=svc,DC=firma,DC=example"})
    simple_dn = {**base, "AD_BIND_USER": "CN=svc,DC=firma,DC=example", "AD_BIND_METHOD": "simple"}
    assert load_ad_settings(simple_dn).bind_method == "simple"


def test_directory_reports_rejection_with_code(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*_args: Any, **_kwargs: Any) -> str:
        raise NegotiateError("invalidCredentials, data 52e")

    monkeypatch.setattr(directory_module, "negotiate_bind", reject)
    directory = LdapDirectory(AdSettings(bind_user="FIRMA\\svc", bind_password=PASSWORD))
    with pytest.raises(DirectoryError) as raised:
        directory.check("firma.example")
    message = str(raised.value)
    assert "firma.example:636" in message
    assert "data 52e" in message
    assert PASSWORD not in message

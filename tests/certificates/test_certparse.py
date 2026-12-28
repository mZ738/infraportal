from __future__ import annotations

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from cryptography.x509.oid import NameOID

from infraportal.certificates.certparse import (
    CertificateParseError,
    PasswordRequiredError,
    parse_certificate_file,
)

from .conftest import CertBundle


def test_parses_pem_leaf_with_all_fields(bundle: CertBundle) -> None:
    result = parse_certificate_file(bundle.leaf_pem)
    cert = result.certificate

    assert result.total_in_file == 1
    assert cert.common_name == "app.firma.example"
    assert cert.subject == "CN=app.firma.example,O=Testlabor"
    assert cert.issuer_common_name == "Test CA"
    assert cert.subject_alt_names == (
        "DNS:app.firma.example",
        "DNS:alt.firma.example",
        "IP:192.0.2.10",
    )
    assert cert.serial_number == "0A:1B:2C"
    assert cert.key_description == "ECDSA secp256r1"
    assert cert.signature_algorithm == "ecdsa-with-SHA256"
    assert cert.key_usage == ("Digitale Signatur", "Schlüsselvereinbarung")
    assert cert.extended_key_usage == ("TLS-Server",)
    assert cert.is_ca is False
    assert cert.is_self_signed is False
    assert cert.not_after == bundle.leaf_cert.not_valid_after_utc
    expected_fp = bundle.leaf_cert.fingerprint(hashes.SHA256()).hex(":").upper()
    assert cert.fingerprint_sha256 == expected_fp
    assert cert.pem.startswith("-----BEGIN CERTIFICATE-----")


def test_parses_der(bundle: CertBundle) -> None:
    result = parse_certificate_file(bundle.leaf_der)
    assert result.certificate.common_name == "app.firma.example"


def test_chain_takes_first_and_reports_count(bundle: CertBundle) -> None:
    result = parse_certificate_file(bundle.chain_pem)
    assert result.total_in_file == 2
    assert result.certificate.common_name == "app.firma.example"


def test_ca_is_detected_as_ca_and_self_signed(bundle: CertBundle) -> None:
    cert = parse_certificate_file(bundle.ca_cert.public_bytes(serialization.Encoding.PEM))
    assert cert.certificate.is_ca is True
    assert cert.certificate.is_self_signed is True


@pytest.mark.parametrize("encoding", [serialization.Encoding.PEM, serialization.Encoding.DER])
def test_parses_pkcs7(bundle: CertBundle, encoding: serialization.Encoding) -> None:
    data = pkcs7.serialize_certificates([bundle.leaf_cert, bundle.ca_cert], encoding)
    result = parse_certificate_file(data)
    assert result.total_in_file == 2


def test_rejects_file_with_private_key(bundle: CertBundle) -> None:
    with pytest.raises(CertificateParseError, match="privaten Schlüssel"):
        parse_certificate_file(bundle.leaf_pem + bundle.key_pem)


def test_rejects_private_key_alone(bundle: CertBundle) -> None:
    with pytest.raises(CertificateParseError, match="privaten Schlüssel"):
        parse_certificate_file(bundle.key_pem)


def test_rejects_csr(bundle: CertBundle) -> None:
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .sign(ec.generate_private_key(ec.SECP256R1()), hashes.SHA256())
    )
    with pytest.raises(CertificateParseError, match="Nicht unterstützter PEM-Typ"):
        parse_certificate_file(csr.public_bytes(serialization.Encoding.PEM))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello world",
        b"\x00\x01\x02" * 50,
        b"-----BEGIN CERTIFICATE-----\nnot base64!!\n-----END CERTIFICATE-----\n",
    ],
)
def test_rejects_garbage(data: bytes) -> None:
    with pytest.raises(CertificateParseError):
        parse_certificate_file(data)


def _pfx(bundle: CertBundle, encryption: serialization.KeySerializationEncryption) -> bytes:
    return pkcs12.serialize_key_and_certificates(
        b"app", bundle.leaf_key, bundle.leaf_cert, [bundle.ca_cert], encryption
    )


def test_pkcs12_with_password_extracts_leaf_and_discards_key(bundle: CertBundle) -> None:
    data = _pfx(bundle, serialization.BestAvailableEncryption(b"Geheim-123"))
    result = parse_certificate_file(data, "Geheim-123")
    assert result.certificate.common_name == "app.firma.example"
    assert result.total_in_file == 2
    assert result.private_key_discarded is True
    assert "PRIVATE KEY" not in result.certificate.pem


def test_pkcs12_legacy_3des(bundle: CertBundle) -> None:
    encryption = (
        serialization.PrivateFormat.PKCS12.encryption_builder()
        .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
        .build(b"alt")
    )
    assert parse_certificate_file(_pfx(bundle, encryption), "alt").certificate.serial_number


def test_pkcs12_without_password_needs_none(bundle: CertBundle) -> None:
    result = parse_certificate_file(_pfx(bundle, serialization.NoEncryption()))
    assert result.certificate.common_name == "app.firma.example"


def test_pkcs12_certificate_only(bundle: CertBundle) -> None:
    data = pkcs12.serialize_key_and_certificates(
        b"x", None, None, [bundle.leaf_cert], serialization.NoEncryption()
    )
    result = parse_certificate_file(data)
    assert result.private_key_discarded is False
    assert result.certificate.common_name == "app.firma.example"


def test_pkcs12_missing_and_wrong_password(bundle: CertBundle) -> None:
    data = _pfx(bundle, serialization.BestAvailableEncryption(b"richtig"))
    with pytest.raises(PasswordRequiredError):
        parse_certificate_file(data)
    with pytest.raises(CertificateParseError, match="Passwort ist falsch"):
        parse_certificate_file(data, "falsch")
    with pytest.raises(CertificateParseError, match="zu lang"):
        parse_certificate_file(data, "x" * 1025)

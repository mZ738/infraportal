"""Schwache und selbstsignierte Zertifikate: Kennzeichen, Filter, Export, API, Prüfdialog."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from infraportal.certificates.api import CertificateReader
from infraportal.certificates.certparse import ParsedCertificate, parse_certificate_file
from infraportal.certificates.weakness import find_weaknesses, matches_filter
from infraportal.config import Settings

from .conftest import PrefixedClient, Repository, make_bundle, preview, upload
from .test_sammelbearbeitung import confirm as bulk_confirm

# DER der OIDs sha256WithRSAEncryption, sha1WithRSAEncryption und md5WithRSAEncryption.
RSA_SHA256 = bytes.fromhex("2a864886f70d01010b")
RSA_SHA1 = bytes.fromhex("2a864886f70d010105")
RSA_MD5 = bytes.fromhex("2a864886f70d010104")


def make_pem(
    name: str,
    key: rsa.RSAPrivateKey | rsa.RSAPublicKey,
    *,
    issuer: str = "Beispiel-CA",
    ca: bool = False,
    signature: bytes = RSA_SHA256,
) -> bytes:
    """Zertifikat; ``signature`` tauscht nur die Kennung, cryptography signiert nicht mit SHA-1."""
    now = datetime.now(UTC)
    public = key if isinstance(key, rsa.RSAPublicKey) else key.public_key()
    own = issuer == name and isinstance(key, rsa.RSAPrivateKey)
    signer = key if own else rsa.generate_private_key(65537, 2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
        .public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=200))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .sign(signer, hashes.SHA256())
    )
    der = cert.public_bytes(serialization.Encoding.DER).replace(RSA_SHA256, signature)
    return x509.load_der_x509_certificate(der).public_bytes(serialization.Encoding.PEM)


def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(65537, 2048)


def short_key() -> rsa.RSAPublicKey:
    """Öffentlicher Schlüssel mit 1024 Bit aus festen Zahlen; einen privaten gibt es dazu nicht."""
    return rsa.RSAPublicNumbers(65537, 2**1023 + 1155).public_key()


def parsed(**changes: object) -> ParsedCertificate:
    values: dict[str, object] = {
        **vars(parse_certificate_file(make_bundle().leaf_pem).certificate),
        **changes,
    }
    return ParsedCertificate(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("description", "weak"),
    [
        ("RSA 1024 Bit", True),
        ("RSA 2047 Bit", True),
        ("RSA 2048 Bit", False),
        ("DSA 1024 Bit", True),
        ("DSA 3072 Bit", False),
        ("ECDSA secp192r1", True),
        ("ECDSA brainpoolP224r1", True),
        ("ECDSA secp256r1", False),
        ("ECDSA secp521r1", False),
        ("Ed25519", False),
        ("1.2.3.4", False),
        ("", False),
    ],
)
def test_short_keys(description: str, weak: bool) -> None:
    labels = find_weaknesses(parsed(key_description=description)).labels
    assert labels == ((description,) if weak else ())


@pytest.mark.parametrize(
    ("algorithm", "label"),
    [
        ("sha1WithRSAEncryption", "SHA-1-Signatur"),
        ("ecdsa-with-SHA1", "SHA-1-Signatur"),
        ("dsa-with-sha1", "SHA-1-Signatur"),
        ("1.3.14.3.2.29", "SHA-1-Signatur"),
        ("md5WithRSAEncryption", "MD5-Signatur"),
        ("1.2.840.113549.1.1.4", "MD5-Signatur"),
        ("1.2.840.113549.1.1.3", "MD4-Signatur"),
        ("1.2.840.113549.1.1.2", "MD2-Signatur"),
        ("sha256WithRSAEncryption", ""),
        ("ecdsa-with-SHA512", ""),
        ("rsassaPss", ""),
        ("ed25519", ""),
        ("1.2.840.113549.1.1.14", ""),
        ("", ""),
    ],
)
def test_old_signatures(algorithm: str, label: str) -> None:
    assert find_weaknesses(parsed(signature_algorithm=algorithm)).labels == (
        (label,) if label else ()
    )


@pytest.mark.parametrize("signature", [RSA_SHA256, RSA_SHA1, RSA_MD5])
def test_root_ca_and_self_signed_have_no_signature_finding(signature: bytes) -> None:
    name = "srv-app-01.example.org"
    root = parse_certificate_file(
        make_pem(name, rsa_key(), issuer=name, ca=True, signature=signature)
    ).certificate
    assert find_weaknesses(root).labels == ()
    own = parse_certificate_file(
        make_pem(name, rsa_key(), issuer=name, signature=signature)
    ).certificate
    assert find_weaknesses(own).labels == ("selbstsigniert",)


def test_root_ca_with_short_key_is_weak_and_intermediate_counts_signature() -> None:
    root = parsed(key_description="RSA 1024 Bit", is_ca=True, is_self_signed=True)
    assert find_weaknesses(root).labels == ("RSA 1024 Bit",)
    between = parse_certificate_file(
        make_pem("Zwischen-CA", rsa_key(), ca=True, signature=RSA_SHA1)
    ).certificate
    assert find_weaknesses(between).labels == ("SHA-1-Signatur",)


def test_unknown_filter_value_matches_nothing() -> None:
    assert not matches_filter(parsed(key_description="RSA 1024 Bit", is_self_signed=True), "x")


def seed(client: PrefixedClient) -> None:
    weak = make_pem("schwach.example.org", short_key(), signature=RSA_SHA1)
    own = make_pem("selbst.example.org", rsa_key(), issuer="selbst.example.org")
    for pem in (weak, own, make_bundle("gut.example.org", serial=77).leaf_pem):
        assert upload(client, pem).status_code == 303


def names(html: str) -> set[str]:
    return {n for n in ("schwach", "selbst", "gut") if f">{n}.example.org</a>" in html}


def test_marks_and_filter_in_list(logged_in: PrefixedClient) -> None:
    seed(logged_in)
    page = logged_in.get("/").text
    assert names(page) == {"schwach", "selbst", "gut"}
    assert page.count("schwach: RSA 1024 Bit, SHA-1-Signatur") == 1
    assert page.count('<span class="tag">selbstsigniert</span>') == 1
    weak = logged_in.get("/?security=weak").text
    assert names(weak) == {"schwach"}
    assert ">1 Zertifikat(e) ·" in weak
    assert '<option value="weak" selected>' in weak
    assert "certificates.csv?security=weak" in weak
    assert names(logged_in.get("/?security=self-signed").text) == {"selbst"}
    assert names(logged_in.get("/?security=self-signed&q=schwach").text) == set()
    assert "Keine Treffer" in logged_in.get("/?security=quatsch").text


def test_csv_has_column_and_filter(logged_in: PrefixedClient) -> None:
    seed(logged_in)
    lines = logged_in.get("/certificates.csv").text.splitlines()
    assert lines[0].endswith("SHA-256;Sicherheit")
    ends = {line.split(";", 1)[0]: line.rsplit(";", 1)[1] for line in lines[1:]}
    assert ends == {
        "schwach.example.org": "RSA 1024 Bit, SHA-1-Signatur",
        "selbst.example.org": "selbstsigniert",
        "gut.example.org": "",
    }
    filtered = logged_in.get("/certificates.csv?security=weak").text.splitlines()
    assert [line.split(";", 1)[0] for line in filtered[1:]] == ["schwach.example.org"]


def test_bulk_edit_of_all_hits_respects_filter(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    seed(logged_in)
    form = {"all": "1", "f_security": "weak", "field": "status", "value": "Tauschen"}
    done = bulk_confirm(logged_in, [], **form)
    assert done.headers["location"] == "/?security=weak&msg=bulk_saved"
    status = {c.display_name: c.metadata.status for c in repository.list_certificates()}
    assert status == {
        "schwach.example.org": "Tauschen",
        "selbst.example.org": "",
        "gut.example.org": "",
    }


def test_review_warns_but_saves_and_detail_names_reason(logged_in: PrefixedClient) -> None:
    pem = make_pem("schwach.example.org", short_key())
    review = logged_in.get(preview(logged_in, pem).headers["location"]).text
    assert "Schwaches Zertifikat:" in review
    assert "Speichern ist trotzdem möglich." in review
    saved = upload(logged_in, pem)
    detail = logged_in.get(saved.headers["location"]).text
    assert "schwach: RSA 1024 Bit" in detail
    assert "Der Schlüssel (RSA 1024 Bit) ist kürzer als 2048 Bit." in detail
    own = make_pem("selbst.example.org", rsa_key(), issuer="selbst.example.org")
    review = logged_in.get(preview(logged_in, own).headers["location"]).text
    assert "Das Zertifikat ist selbstsigniert" in review
    assert "Schwaches Zertifikat" not in review
    good = make_bundle("gut.example.org", serial=78).leaf_pem
    review = logged_in.get(preview(logged_in, good).headers["location"]).text
    assert "selbstsigniert" not in review
    assert "Sicherheit</dt>" not in review


def test_api_fields(logged_in: PrefixedClient, repository: Repository, settings: Settings) -> None:
    seed(logged_in)
    items = CertificateReader(repository, settings.certificates, None).list(None, False)
    assert {i.name: (i.weaknesses, i.self_signed) for i in items} == {
        "schwach.example.org": ("RSA 1024 Bit, SHA-1-Signatur", False),
        "selbst.example.org": ("", True),
        "gut.example.org": ("", False),
    }

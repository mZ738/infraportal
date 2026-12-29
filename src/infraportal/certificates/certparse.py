"""Einlesen und Auswerten von X.509-Zertifikaten.

Unterstützt PEM, DER, PKCS#7 (.p7b) und PKCS#12 (.pfx/.p12, auch passwortgeschützt).
PEM-Dateien mit privatem Schlüssel werden abgelehnt. Aus PKCS#12 wird nur das Zertifikat
übernommen; privater Schlüssel und Passwort werden verworfen und nirgends gespeichert.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_PRIVATE_KEY_MARKER = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_CERT_MARKER = b"-----BEGIN CERTIFICATE-----"
_PEM_PKCS7_MARKERS = (b"-----BEGIN PKCS7-----", b"-----BEGIN CERTIFICATE CHAIN-----")
# PKCS#12 (RFC 7292): SEQUENCE { version INTEGER 3, authSafe ContentInfo (OID pkcs7-data) … }
_PKCS12_VERSION = b"\x02\x01\x03"
_PKCS7_DATA_OID = b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x07\x01"
MAX_PASSWORD_LENGTH = 1024

_EKU_NAMES: dict[x509.ObjectIdentifier, str] = {
    ExtendedKeyUsageOID.SERVER_AUTH: "TLS-Server",
    ExtendedKeyUsageOID.CLIENT_AUTH: "TLS-Client",
    ExtendedKeyUsageOID.CODE_SIGNING: "Code-Signatur",
    ExtendedKeyUsageOID.EMAIL_PROTECTION: "E-Mail-Schutz",
    ExtendedKeyUsageOID.TIME_STAMPING: "Zeitstempel",
    ExtendedKeyUsageOID.OCSP_SIGNING: "OCSP-Signatur",
    ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE: "Beliebig",
    ExtendedKeyUsageOID.SMARTCARD_LOGON: "Smartcard-Anmeldung",
    ExtendedKeyUsageOID.KERBEROS_PKINIT_KDC: "Kerberos-KDC",
    ExtendedKeyUsageOID.IPSEC_IKE: "IPsec-IKE",
}

_KEY_USAGE_FIELDS: tuple[tuple[str, str], ...] = (
    ("digital_signature", "Digitale Signatur"),
    ("content_commitment", "Nichtabstreitbarkeit"),
    ("key_encipherment", "Schlüsselverschlüsselung"),
    ("data_encipherment", "Datenverschlüsselung"),
    ("key_agreement", "Schlüsselvereinbarung"),
    ("key_cert_sign", "Zertifikatssignatur"),
    ("crl_sign", "CRL-Signatur"),
)


class CertificateParseError(ValueError):
    """Die Datei enthält kein verwertbares Zertifikat."""


class PasswordRequiredError(CertificateParseError):
    """Die Datei ist passwortgeschützt und es wurde kein Passwort angegeben."""


@dataclass(frozen=True)
class ParsedCertificate:
    fingerprint_sha256: str
    subject: str
    common_name: str | None
    issuer: str
    issuer_common_name: str | None
    serial_number: str
    not_before: datetime
    not_after: datetime
    subject_alt_names: tuple[str, ...]
    key_description: str
    signature_algorithm: str
    key_usage: tuple[str, ...]
    extended_key_usage: tuple[str, ...]
    is_ca: bool
    is_self_signed: bool
    pem: str


@dataclass(frozen=True)
class ParseResult:
    certificate: ParsedCertificate
    total_in_file: int
    private_key_discarded: bool = False


def parse_certificate_file(data: bytes, password: str | None = None) -> ParseResult:
    """Liest das erste Zertifikat (Leaf) einer Datei und meldet die Gesamtzahl.

    password wird nur für PKCS#12 verwendet und nach dem Einlesen nicht weitergegeben.
    """
    if not data:
        raise CertificateParseError("Die Datei ist leer")
    if _PRIVATE_KEY_MARKER.search(data):
        raise CertificateParseError(
            "Die Datei enthält einen privaten Schlüssel. Bitte nur das Zertifikat hochladen."
        )
    key_discarded = False
    if _looks_like_pkcs12(data):
        certificates, key_discarded = _load_pkcs12(data, password)
    else:
        certificates = _load_certificates(data)
    if not certificates:
        raise CertificateParseError("In der Datei wurde kein Zertifikat gefunden")
    return ParseResult(
        certificate=_describe(certificates[0]),
        total_in_file=len(certificates),
        private_key_discarded=key_discarded,
    )


def sha1_thumbprint(pem: str) -> str:
    """SHA-1 in Großbuchstaben ohne Trenner: So bindet IIS ein Zertifikat (seit 3.62.0).

    Kein Sicherheitsmerkmal, nur der Name, unter dem Windows das Zertifikat führt.
    """
    cert = x509.load_pem_x509_certificate(pem.encode("ascii"))
    return cert.fingerprint(hashes.SHA1()).hex().upper()  # noqa: S303


def has_embedded_scts(pem: str) -> bool:
    """Trägt das Zertifikat SCTs (Certificate Transparency)? Das tun nur öffentliche CAs.

    Ist die Erweiterung oder eine andere im Zertifikat nicht lesbar, gilt es als nicht erkannt.
    """
    cert = x509.load_pem_x509_certificate(pem.encode("ascii"))
    try:
        return _extension(cert, x509.PrecertificateSignedCertificateTimestamps) is not None
    except ValueError:
        return False


def _looks_like_pkcs12(data: bytes) -> bool:
    head = data[:40]
    return head[:1] == b"\x30" and _PKCS12_VERSION in head[:8] and _PKCS7_DATA_OID in head


def _load_pkcs12(data: bytes, password: str | None) -> tuple[list[x509.Certificate], bool]:
    """Liefert Leaf (mit Schlüssel verknüpftes Zertifikat) zuerst, danach die Kette."""
    if password is not None and len(password) > MAX_PASSWORD_LENGTH:
        raise CertificateParseError("Das Passwort ist zu lang")
    if password:
        candidates: tuple[bytes | None, ...] = (password.encode("utf-8"),)
    else:
        # Ungeschützte Dateien verwenden je nach Erzeuger kein oder ein leeres Passwort.
        candidates = (None, b"")
    bundle = None
    for candidate in candidates:
        try:
            bundle = pkcs12.load_pkcs12(data, candidate)
            break
        except ValueError:
            continue
        except UnsupportedAlgorithm as exc:
            raise CertificateParseError(
                "Die PKCS#12-Datei verwendet ein nicht unterstütztes Verschlüsselungsverfahren"
            ) from exc
    if bundle is None:
        if not password:
            raise PasswordRequiredError(
                "Die Datei ist passwortgeschützt. Bitte Datei erneut auswählen und das Passwort "
                "eingeben."
            )
        raise CertificateParseError("Das Passwort ist falsch oder die Datei ist beschädigt.")
    certificates = [bundle.cert.certificate] if bundle.cert is not None else []
    certificates.extend(item.certificate for item in bundle.additional_certs)
    return certificates, bundle.key is not None


def _load_certificates(data: bytes) -> list[x509.Certificate]:
    stripped = data.lstrip()
    try:
        if _PEM_CERT_MARKER in data:
            return x509.load_pem_x509_certificates(data)
        if any(marker in data for marker in _PEM_PKCS7_MARKERS):
            return pkcs7.load_pem_pkcs7_certificates(data)
        if stripped.startswith(b"-----BEGIN"):
            raise CertificateParseError("Nicht unterstützter PEM-Typ")
    except CertificateParseError:
        raise
    except ValueError as exc:
        raise CertificateParseError("Die PEM-Datei ist beschädigt oder ungültig") from exc

    try:
        return [x509.load_der_x509_certificate(data)]
    except ValueError:
        pass
    try:
        return pkcs7.load_der_pkcs7_certificates(data)
    except ValueError as exc:
        raise CertificateParseError(
            "Unbekanntes Format. Unterstützt werden PEM, DER, PKCS#7 (.p7b) "
            "und PKCS#12 (.pfx/.p12)."
        ) from exc


def _first_attribute(name: x509.Name, oid: x509.ObjectIdentifier) -> str | None:
    attributes = name.get_attributes_for_oid(oid)
    if not attributes:
        return None
    value = attributes[0].value
    return value if isinstance(value, str) else value.decode("utf-8", "replace")


def _extension[T: x509.ExtensionType](cert: x509.Certificate, ext_type: type[T]) -> T | None:
    try:
        return cert.extensions.get_extension_for_class(ext_type).value
    except x509.ExtensionNotFound:
        return None


def _subject_alt_names(cert: x509.Certificate) -> tuple[str, ...]:
    san = _extension(cert, x509.SubjectAlternativeName)
    if san is None:
        return ()
    entries: list[str] = []
    entries.extend(f"DNS:{name}" for name in san.get_values_for_type(x509.DNSName))
    entries.extend(f"IP:{ip}" for ip in san.get_values_for_type(x509.IPAddress))
    entries.extend(f"E-Mail:{mail}" for mail in san.get_values_for_type(x509.RFC822Name))
    entries.extend(f"URI:{uri}" for uri in san.get_values_for_type(x509.UniformResourceIdentifier))
    return tuple(entries)


def _key_description(cert: x509.Certificate) -> str:
    key = cert.public_key()
    if isinstance(key, rsa.RSAPublicKey):
        return f"RSA {key.key_size} Bit"
    if isinstance(key, ec.EllipticCurvePublicKey):
        return f"ECDSA {key.curve.name}"
    if isinstance(key, ed25519.Ed25519PublicKey):
        return "Ed25519"
    if isinstance(key, ed448.Ed448PublicKey):
        return "Ed448"
    if isinstance(key, dsa.DSAPublicKey):
        return f"DSA {key.key_size} Bit"
    return _oid_name(cert.public_key_algorithm_oid)


def _oid_name(oid: x509.ObjectIdentifier) -> str:
    # cryptography stellt Klartextnamen nur über das (nicht garantierte) Attribut _name bereit.
    name = getattr(oid, "_name", None)
    if isinstance(name, str) and name and name != "Unknown OID":
        return name
    return oid.dotted_string


def _signature_algorithm(cert: x509.Certificate) -> str:
    return _oid_name(cert.signature_algorithm_oid)


def _key_usage(cert: x509.Certificate) -> tuple[str, ...]:
    usage = _extension(cert, x509.KeyUsage)
    if usage is None:
        return ()
    names = [label for attr, label in _KEY_USAGE_FIELDS if getattr(usage, attr)]
    if usage.key_agreement:
        if usage.encipher_only:
            names.append("Nur Verschlüsselung")
        if usage.decipher_only:
            names.append("Nur Entschlüsselung")
    return tuple(names)


def _extended_key_usage(cert: x509.Certificate) -> tuple[str, ...]:
    eku = _extension(cert, x509.ExtendedKeyUsage)
    if eku is None:
        return ()
    # cryptography typisiert die Iteration über ExtendedKeyUsage nicht; Werte sind immer str.
    return tuple(str(_EKU_NAMES.get(oid, oid.dotted_string)) for oid in eku)


def _is_ca(cert: x509.Certificate) -> bool:
    constraints = _extension(cert, x509.BasicConstraints)
    return bool(constraints and constraints.ca)


def _is_self_signed(cert: x509.Certificate) -> bool:
    if cert.issuer != cert.subject:
        return False
    try:
        cert.verify_directly_issued_by(cert)
    except (ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm):
        return False
    return True


def _describe(cert: x509.Certificate) -> ParsedCertificate:
    fingerprint = cert.fingerprint(hashes.SHA256()).hex(":").upper()
    serial_hex = format(cert.serial_number, "X")
    if len(serial_hex) % 2:
        serial_hex = "0" + serial_hex
    serial = ":".join(serial_hex[i : i + 2] for i in range(0, len(serial_hex), 2))
    return ParsedCertificate(
        fingerprint_sha256=fingerprint,
        subject=cert.subject.rfc4514_string(),
        common_name=_first_attribute(cert.subject, NameOID.COMMON_NAME),
        issuer=cert.issuer.rfc4514_string(),
        issuer_common_name=_first_attribute(cert.issuer, NameOID.COMMON_NAME),
        serial_number=serial,
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        subject_alt_names=_subject_alt_names(cert),
        key_description=_key_description(cert),
        signature_algorithm=_signature_algorithm(cert),
        key_usage=_key_usage(cert),
        extended_key_usage=_extended_key_usage(cert),
        is_ca=_is_ca(cert),
        is_self_signed=_is_self_signed(cert),
        pem=cert.public_bytes(serialization.Encoding.PEM).decode("ascii"),
    )

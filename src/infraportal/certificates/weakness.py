"""Schwache Zertifikate: kurzer Schlüssel, alte Signatur, selbstsigniert.

Berechnet aus den gespeicherten Angaben (:mod:`.certparse`), nur für Anzeige, Filter, Export und
API; es entsteht kein Alarm. Was sich aus den Angaben nicht ablesen lässt, ergibt keinen Befund,
z. B. der Hash einer RSASSA-PSS-Signatur.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

MIN_RSA_DSA_BITS = 2048
MIN_EC_BITS = 256

FILTER_WEAK = "weak"
FILTER_SELF_SIGNED = "self-signed"
SECURITY_FILTERS: tuple[tuple[str, str], ...] = (
    (FILTER_WEAK, "schwach"),
    (FILTER_SELF_SIGNED, "selbstsigniert"),
)
"""Werte des Filters „Sicherheit“ der Übersicht mit ihrer Beschriftung."""

_RSA_DSA = re.compile(r"(?:RSA|DSA) (\d+) Bit")
_EC = re.compile(r"ECDSA ([A-Za-z]+(\d+)\w*)")
"""Der Name der Kurve nennt ihre Länge: secp192r1, brainpoolP224r1."""

_WEAK_HASH = re.compile(r"(?<![a-z])(sha1|md[245])(?!\d)", re.IGNORECASE)
_HASH_TITLES = {"sha1": "SHA-1", "md5": "MD5", "md4": "MD4", "md2": "MD2"}
_WEAK_OIDS = {
    # Ohne Klartextnamen in cryptography, deshalb als OID gespeichert.
    "1.2.840.113549.1.1.2": "MD2",
    "1.2.840.113549.1.1.3": "MD4",
    "1.2.840.113549.1.1.4": "MD5",
    "1.3.14.3.2.29": "SHA-1",
}


class CertificateFacts(Protocol):
    """Was ein ausgelesenes und ein gespeichertes Zertifikat gemeinsam haben."""

    @property
    def subject(self) -> str: ...
    @property
    def issuer(self) -> str: ...
    @property
    def key_description(self) -> str: ...
    @property
    def signature_algorithm(self) -> str: ...
    @property
    def is_ca(self) -> bool: ...
    @property
    def is_self_signed(self) -> bool: ...


@dataclass(frozen=True)
class Weakness:
    label: str
    """Kurz, für Kennzeichen, Export und API."""
    reason: str
    """Ein Satz für Prüfdialog und Detailseite."""


@dataclass(frozen=True)
class Findings:
    weaknesses: tuple[Weakness, ...] = ()
    self_signed: bool = False
    """Selbstsigniert und keine Root-CA; milder, weil intern oft gewollt."""

    @property
    def labels(self) -> tuple[str, ...]:
        """Alle Befunde als kurzer Text, schwache zuerst."""
        weak = tuple(weakness.label for weakness in self.weaknesses)
        return (*weak, "selbstsigniert") if self.self_signed else weak


def signed_by_itself(cert: CertificateFacts) -> bool:
    """Selbstsigniert, auch wenn die Prüfung der Signatur nicht möglich war.

    cryptography prüft Signaturen mit SHA-1 und MD5 nicht mehr; ``is_self_signed`` ist dann falsch,
    obwohl Aussteller und Inhaber gleich sind. Ohne diese Ausnahme gälte jede alte Root-CA als
    schwach signiert.
    """
    if cert.is_self_signed:
        return True
    same_name = bool(cert.subject) and cert.subject == cert.issuer
    return same_name and _weak_hash(cert.signature_algorithm) is not None


def find_weaknesses(cert: CertificateFacts) -> Findings:
    own_signature = signed_by_itself(cert)
    found = [_short_key(cert.key_description)]
    # Die eigene Signatur prüft niemand: Vertraut wird dem Zertifikat selbst.
    if not own_signature:
        found.append(_old_signature(cert.signature_algorithm))
    return Findings(
        weaknesses=tuple(weakness for weakness in found if weakness is not None),
        self_signed=own_signature and not cert.is_ca,
    )


def matches_filter(cert: CertificateFacts, value: str) -> bool:
    """Trifft der Filter „Sicherheit“ zu? Ein unbekannter Wert trifft nichts."""
    findings = find_weaknesses(cert)
    if value == FILTER_WEAK:
        return bool(findings.weaknesses)
    return value == FILTER_SELF_SIGNED and findings.self_signed


def _short_key(description: str) -> Weakness | None:
    if match := _RSA_DSA.fullmatch(description):
        bits, minimum = int(match[1]), MIN_RSA_DSA_BITS
    elif match := _EC.fullmatch(description):
        bits, minimum = int(match[2]), MIN_EC_BITS
    else:
        return None
    if bits >= minimum:
        return None
    return Weakness(description, f"Der Schlüssel ({description}) ist kürzer als {minimum} Bit.")


def _weak_hash(algorithm: str) -> str | None:
    if algorithm in _WEAK_OIDS:
        return _WEAK_OIDS[algorithm]
    match = _WEAK_HASH.search(algorithm)
    return _HASH_TITLES[match[1].lower()] if match else None


def _old_signature(algorithm: str) -> Weakness | None:
    name = _weak_hash(algorithm)
    if name is None:
        return None
    return Weakness(f"{name}-Signatur", f"Die Signatur nutzt {name}; das gilt als unsicher.")

"""Verbindet den Reifegrad der Server mit Dokumentation und Zertifikatsinventar.

Server / Systeme darf beide nicht importieren (``pyproject.toml``, Vertrag „anwendungen“); dieses
Modul der Oberfläche gibt der Bewertung, was sie braucht: welche Systeme ein Dokument haben und
welche Zertifikate schwach sind. Gelesen wird ohne die Einschränkung auf Teams, damit ein Server
für alle denselben Reifegrad hat; heraus kommen deshalb nur Nummern und Mängel, keine Namen.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache, partial
from types import SimpleNamespace
from typing import cast

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm

from .. import teamscope
from ..certificates.certparse import CertificateParseError, parse_certificate_file
from ..certificates.weakness import CertificateFacts, find_weaknesses
from ..config import DOCS_APP, Settings
from ..db import Database
from ..docs.gaps import REF_KINDS, documented_systems
from ..docs.repository import DocRepository
from ..docs.web.products import FOLDER
from ..systems.models import ServerCertificate
from ..systems.web.context import MaturitySources
from .doc_inventory import doc_inventory


def maturity_sources(settings: Settings, database: Database) -> MaturitySources:
    return MaturitySources(
        documented=_documented(database) if settings.is_enabled(DOCS_APP) else None,
        weaknesses=partial(certificate_weaknesses, database),
    )


def _documented(database: Database) -> Callable[[], frozenset[int]]:
    docs = DocRepository(database)
    inventory = doc_inventory(database)

    def read() -> frozenset[int]:
        with teamscope.unrestricted():
            return documented_systems(
                inventory(), docs.referenced(REF_KINDS), docs.pages_in(FOLDER)
            )

    return read


@lru_cache(maxsize=4096)
def _weak_labels(der: str) -> tuple[str, ...]:
    """Mängel eines gemeldeten Zertifikats (Base64, DER). Ein Zertifikat ändert sich nie; gemerkt
    kostet die Bewertung aller Server das Einlesen nur einmal."""
    try:
        parsed = parse_certificate_file(base64.b64decode(der)).certificate
    except (CertificateParseError, ValueError, UnsupportedAlgorithm, x509.DuplicateExtension):
        return ()
    return tuple(weakness.label for weakness in find_weaknesses(parsed).weaknesses)


def certificate_weaknesses(
    database: Database, certificates: Sequence[ServerCertificate]
) -> Mapping[str, tuple[str, ...]]:
    """Mängel nach Fingerabdruck, nur für schwache Zertifikate. Meldet der Server das Zertifikat
    selbst nicht mit, entscheiden die Angaben im Zertifikatsinventar, wenn es dort steht."""
    found = {c.fingerprint_sha256: _weak_labels(c.der) for c in certificates if c.der}
    unread = {c.fingerprint_sha256 for c in certificates if not c.der} - found.keys()
    if unread:
        with teamscope.unrestricted(), database.connect() as conn:
            rows = conn.execute(
                "SELECT fingerprint_sha256, subject, issuer, key_description, signature_algorithm,"
                " is_ca, is_self_signed FROM certificates"
            ).fetchall()
        for row in rows:
            if row["fingerprint_sha256"] in unread:
                facts = cast(CertificateFacts, SimpleNamespace(**dict(row)))
                found[row["fingerprint_sha256"]] = tuple(
                    weakness.label for weakness in find_weaknesses(facts).weaknesses
                )
    return {fingerprint: labels for fingerprint, labels in found.items() if labels}

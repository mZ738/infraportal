"""Seite „Laufzeiten“: Was kürzere Höchstlaufzeiten öffentlicher Zertifikate an Arbeit bringen.

Das CA/Browser Forum senkt die Höchstlaufzeit öffentlicher TLS-Zertifikate in Stufen (Ballot
SC-081v3, Baseline Requirements 6.3.2). Hier steht nur die Rechnung, ohne Datenbank und Oberfläche.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from .certparse import has_embedded_scts
from .repository import (
    RENEWAL_ACME,
    RENEWAL_ADCS,
    RENEWAL_LABELS,
    RENEWAL_MANUAL,
    CertificateRecord,
)

LEAD_DAYS = 14
"""Vorlauf: So viele Tage vor dem Ablauf ist das neue Zertifikat da. Wie beim Alarm „Erneuerung
ausgeblieben“."""

_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Stage:
    issued_from: date
    max_days: int


STAGES: tuple[Stage, ...] = (
    Stage(date(2026, 3, 15), 200),
    Stage(date(2027, 3, 15), 100),
    Stage(date(2029, 3, 15), 47),
)

GROUPS: tuple[tuple[str, str], ...] = (
    (RENEWAL_MANUAL, "manuell"),
    ("", "nicht angegeben"),
    (RENEWAL_ACME, RENEWAL_LABELS[RENEWAL_ACME]),
    (RENEWAL_ADCS, RENEWAL_LABELS[RENEWAL_ADCS]),
)
"""Erneuerung und Beschriftung, die Arbeit von Hand zuerst."""
_ORDER = {renewal: index for index, (renewal, _) in enumerate(GROUPS)}


@dataclass(frozen=True)
class PublicCertificate:
    record: CertificateRecord
    lifetime_days: int
    next_stage: Stage | None
    """Stufe bei der nächsten Erneuerung; None, wenn dann noch keine gilt."""


@dataclass(frozen=True)
class Effort:
    """Eine Zeile der Tabelle: Erneuerungen pro Jahr heute und je Stufe."""

    title: str
    certificates: int
    per_year: tuple[float, ...]
    """Heute, danach in der Reihenfolge von :data:`STAGES`."""


def lifetime_days(cert: CertificateRecord) -> int:
    """Ganze Tage von „gültig ab“ bis „gültig bis“; ein angefangener Tag zählt."""
    return max(1, -((cert.not_before - cert.not_after) // _DAY))


def lead_days(lifetime: int) -> float:
    """Der Vorlauf; bei sehr kurzer Laufzeit ein Drittel davon, sonst bliebe kein Abstand."""
    return min(LEAD_DAYS, lifetime / 3)


def renewals_per_year(lifetime: int) -> float:
    return 365 / (lifetime - lead_days(lifetime))


def stage_on(issued: date) -> Stage | None:
    """Die Stufe, die für eine Ausstellung an diesem Tag gilt."""
    return next((stage for stage in reversed(STAGES) if issued >= stage.issued_from), None)


def public_certificates(
    certificates: Iterable[CertificateRecord], now: datetime
) -> list[PublicCertificate]:
    """Aktive öffentliche Zertifikate, die von Hand erneuerten zuerst, dann nach Ablauf.

    Öffentlich heißt: Das PEM trägt eingebettete SCTs. Erneuert wird am Ablauftag, ein schon
    abgelaufenes heute.
    """
    found = [
        PublicCertificate(
            record=cert,
            lifetime_days=lifetime_days(cert),
            next_stage=stage_on(max(cert.not_after, now).astimezone(UTC).date()),
        )
        for cert in certificates
        if not cert.archived
        and cert.replaced_by_id is None
        and not cert.is_ca
        and has_embedded_scts(cert.pem)
    ]
    return sorted(
        found,
        key=lambda item: (
            _ORDER.get(item.record.metadata.renewal, len(_ORDER)),
            item.record.not_after,
            item.record.id,
        ),
    )


def _effort(title: str, lifetimes: Sequence[int]) -> Effort:
    limits = [None, *(stage.max_days for stage in STAGES)]
    return Effort(
        title=title,
        certificates=len(lifetimes),
        per_year=tuple(
            sum(renewals_per_year(min(days, limit or days)) for days in lifetimes)
            for limit in limits
        ),
    )


def efforts(certificates: Sequence[PublicCertificate]) -> tuple[list[Effort], Effort]:
    """Je Art der Erneuerung eine Zeile, dazu die Summe."""
    rows = [
        _effort(
            title,
            [c.lifetime_days for c in certificates if c.record.metadata.renewal == renewal],
        )
        for renewal, title in GROUPS
    ]
    return rows, _effort("Summe", [c.lifetime_days for c in certificates])

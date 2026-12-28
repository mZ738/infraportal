"""Stufen der Ablaufbenachrichtigung (z. B. 30/14/7/1 Tage, 0 = abgelaufen).

Bis 2.17 hat das Portal hier selbst per E-Mail und Webhook verschickt. Seit 3.0.0 laufen alle
Benachrichtigungen über den Alertmanager des Monitorings: Das Portal stellt je fälligem
Zertifikat eine Reihe ``portal_certificate_due`` bereit (``monitoring/sources.py``), und eine
Regel macht daraus den Alarm. Geblieben ist die Berechnung der Stufe.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from .repository import CertificateRecord

EXPIRED_STAGE = 0


def days_remaining(certificate: CertificateRecord, now: datetime) -> int:
    return (certificate.not_after - now).days


def days_expired(certificate: CertificateRecord, now: datetime) -> int:
    """Volle Tage seit dem Ablauf, für die Anzeige „abgelaufen seit“.

    ``days_remaining`` rundet nach unten und ist eine Stunde nach dem Ablauf schon -1; bis
    2.6.3 stand deshalb „abgelaufen seit 1 Tag(en)“ statt 0.
    """
    return max((now - certificate.not_after).days, 0)


def determine_stage(
    remaining: timedelta, thresholds_days: Sequence[int]
) -> tuple[int, list[int]] | None:
    """Ermittelt die dringendste zutreffende Stufe und die dadurch abgedeckten Stufen."""
    if remaining <= timedelta(0):
        return EXPIRED_STAGE, sorted(thresholds_days, reverse=True)
    applicable = [t for t in thresholds_days if remaining <= timedelta(days=t)]
    if not applicable:
        return None
    stage = min(applicable)
    return stage, [t for t in thresholds_days if t > stage]

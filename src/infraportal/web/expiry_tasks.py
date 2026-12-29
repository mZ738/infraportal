"""Verbindet die Anwendung Aufgaben mit Zertifikaten und Lizenzen (Aufgaben aus Abläufen).

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“).
Dieses Modul der Oberfläche gibt den Aufgaben die Quellen der eingeschalteten Anwendungen mit
und schreibt, was der Lauf anlegt und erledigt, ins Änderungsprotokoll. Ohne die Anwendung
Aufgaben oder ohne eine Quelle gibt es keinen Lauf.
"""

from __future__ import annotations

from ..audit import AuditLog
from ..certificates.expiry import CertificateExpiry
from ..certificates.repository import Repository as CertificateRepository
from ..config import CERTIFICATES_APP, FIREWALL_APP, LICENSES_APP, TASKS_APP, Settings
from ..db import Database
from ..expirytasks import Source
from ..firewall.repository import Repository as FirewallRepository
from ..firewall.reviews import ReviewStore, RuleReviews
from ..licenses.expiry import CredentialExpiry, LicenseExpiry
from ..licenses.repository import LicenseRepository
from ..monitoring.sources import RENEWAL_MISSING_DAYS
from ..tasks.expiry import ACTOR, ExpiryTasks
from ..tasks.repository import TaskRepository


def expiry_job(settings: Settings, database: Database) -> ExpiryTasks | None:
    if not settings.is_enabled(TASKS_APP):
        return None
    sources: list[Source] = []
    if settings.is_enabled(CERTIFICATES_APP):
        sources.append(
            CertificateExpiry(
                CertificateRepository(database),
                settings.certificates,
                settings.display_timezone,
                # Dieselbe Frist wie der Alarm „Erneuerung ausgeblieben“.
                missing_days=RENEWAL_MISSING_DAYS,
            )
        )
    if settings.is_enabled(LICENSES_APP):
        licenses = LicenseRepository(database)
        sources += [LicenseExpiry(licenses), CredentialExpiry(licenses)]
    if settings.is_enabled(FIREWALL_APP):
        store = ReviewStore(database, settings.firewall_review_months, settings.display_timezone)
        sources.append(RuleReviews(FirewallRepository(database), store))
    if not sources:
        return None
    audit = AuditLog(database, retention_days=settings.audit_retention_days)

    def note(action: str, target: str) -> None:
        audit.record(ACTOR, "", action, target=target)

    return ExpiryTasks(
        database,
        TaskRepository(database),
        sources,
        settings.tasks_expiry,
        settings.display_timezone,
        note,
    )

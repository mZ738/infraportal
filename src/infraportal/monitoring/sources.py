"""Woher die Messwerte kommen: die anderen Anwendungen des Portals (seit 3.0.0)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from ..certificates.config import CertificatesSettings
from ..certificates.notify import days_remaining, determine_stage
from ..certificates.repository import Repository as CertificateRepository
from ..integrations.prometheus.exposition import Family
from ..lists import split_list
from .metrics import (
    AdGroupWatch,
    CertificateDue,
    EndpointVerdict,
    ExternalRows,
    MetricSources,
    VulnerabilityRows,
)


def certificates_due(
    repository: CertificateRepository, settings: CertificatesSettings
) -> Callable[[datetime], list[CertificateDue]]:
    def collect(now: datetime) -> list[CertificateDue]:
        thresholds = settings.notify_thresholds_days
        if not settings.notify_enabled or not thresholds:
            return []
        horizon = now + timedelta(days=max(thresholds))
        items: list[CertificateDue] = []
        for cert in repository.active_certificates_expiring_before(
            horizon, settings.notify_skip_statuses
        ):
            if determine_stage(cert.remaining(now), thresholds) is None:
                continue
            items.append(
                CertificateDue(
                    id=cert.id,
                    name=cert.display_name,
                    days_left=days_remaining(cert, now),
                    system=", ".join(cert.metadata.system_list),
                    team=cert.metadata.team,
                    tenants=split_list(cert.metadata.tenants),
                )
            )
        return items

    return collect


RENEWAL_MISSING_DAYS = 14
"""Steht ein Zertifikat mit automatischer Erneuerung so kurz vor Ablauf noch im Inventar (nicht
ersetzt, nicht archiviert), ist die Erneuerung ausgeblieben (seit 3.68.0)."""


def certificate_renewals(
    repository: CertificateRepository, settings: CertificatesSettings
) -> Callable[[datetime], list[CertificateDue]]:
    """Zertifikate mit Erneuerung ACME oder ADCS, die in 14 Tagen ablaufen oder abgelaufen sind.

    Unabhängig von den Stufen der Benachrichtigung, aber nur, wenn sie eingeschaltet ist: Der
    Alarm gehört zu den Ablauf-Alarmen und schweigt mit ihnen."""

    def collect(now: datetime) -> list[CertificateDue]:
        if not settings.notify_enabled:
            return []
        horizon = now + timedelta(days=RENEWAL_MISSING_DAYS)
        return [
            CertificateDue(
                id=cert.id,
                name=cert.display_name,
                days_left=days_remaining(cert, now),
                system=", ".join(cert.metadata.system_list),
                team=cert.metadata.team,
                tenants=split_list(cert.metadata.tenants),
                renewal=cert.metadata.renewal,
            )
            for cert in repository.active_certificates_expiring_before(
                horizon, settings.notify_skip_statuses
            )
            if cert.metadata.renews_itself
        ]

    return collect


def endpoint_verdicts(views: Callable[[], Sequence[object]]) -> Callable[[], list[EndpointVerdict]]:
    def collect() -> list[EndpointVerdict]:
        verdicts: list[EndpointVerdict] = []
        for view in views():
            status = getattr(view, "status", "")
            # Ohne Urteil (nicht erreichbar, pausiert, gesperrt, neu): nur das Sachgebiet.
            judged = status in ("ok", "other", "unknown")
            target = view.target  # type: ignore[attr-defined]
            verdicts.append(
                EndpointVerdict(
                    endpoint=target.endpoint,
                    mismatch=judged and status != "ok",
                    result=status,
                    served=getattr(view, "served_name", ""),
                    team=getattr(view, "team", ""),
                    judged=judged,
                )
            )
        return verdicts

    return collect


def build_sources(
    *,
    list_view: Callable[[], object] | None,
    certificate_repository: CertificateRepository | None,
    certificate_settings: CertificatesSettings | None,
    monitor_views: Callable[[], Sequence[object]] | None,
    report_endpoints: bool,
    certificate_rows: Callable[[], Sequence[object]] | None = None,
    monitor_rows: Callable[[], Sequence[object] | None] | None = None,
    software_updates: Callable[[], Sequence[object]] | None = None,
    vulnerabilities: Callable[[], VulnerabilityRows] | None = None,
    ad_groups: Callable[[datetime], Sequence[AdGroupWatch]] | None = None,
    extra: tuple[Callable[[datetime], Sequence[Family]], ...] = (),
    external_probes: Callable[[], ExternalRows] | None = None,
    maintenance: Callable[[datetime], Sequence[str]] | None = None,
    base_url: str = "",
) -> MetricSources:
    return MetricSources(
        base_url=base_url,
        external_probes=external_probes,
        maintenance=maintenance,
        vulnerabilities=vulnerabilities,
        ad_groups=ad_groups,
        extra=extra,
        certificate_rows=certificate_rows,
        monitor_rows=monitor_rows,
        software_updates=software_updates,
        list_view=list_view,
        certificates_due=(
            certificates_due(certificate_repository, certificate_settings)
            if certificate_repository is not None and certificate_settings is not None
            else None
        ),
        certificate_renewals=(
            certificate_renewals(certificate_repository, certificate_settings)
            if certificate_repository is not None and certificate_settings is not None
            else None
        ),
        endpoints=(
            endpoint_verdicts(monitor_views)
            if monitor_views is not None and report_endpoints
            else None
        ),
    )

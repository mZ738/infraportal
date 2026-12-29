"""Abgleich der Konfiguration des Bündels und Übernahme der bisherigen Ziele (seit 3.0.0)."""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime

from .. import teamscope
from ..apitokens import ApiTokenStore
from ..certificates.config import CertificatesSettings
from ..config import (
    ADWATCH_APP,
    AUTOMIC_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    VULNERABILITIES_APP,
    Settings,
)
from ..db import Database, utc_now
from ..jobs import JOB_MONITORING_SYNC, log_failure, record_job
from ..notifications.digest import WeeklyRunner
from ..notifications.report_abo import ReportAboRunner
from ..notifications.routing import Personal
from ..notifications.store import SubscriptionStore, UserReceiverStore
from ..saphosts import links, servers_by_sid
from ..shared import keep
from ..systems.owners import OwnerStore
from ..systems.repositories import SystemRepository
from . import grafana
from .alertmanager import AlertmanagerClient, BundleError
from .availability import AvailabilityRepository
from .correlation import ancestry, sap_chains
from .generate import GenerateInputs, prometheus_auth, reload, render_all, write_all
from .plans import PlanRepository, schedule
from .probes import ProbeRepository, probe_targets
from .receivers import (
    ReceiverStore,
)
from .rules import RuleInputs
from .runbooks import RunbookRepository

logger = logging.getLogger(__name__)

RETRY_SECONDS = 30


@dataclass
class SyncState:
    """Ergebnis des letzten Abgleichs, für die Seite „Zustand“."""

    at: datetime | None = None
    digest: str = ""
    problems: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.at is not None and not self.errors


class MonitoringService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        receivers: ReceiverStore,
        *,
        systems: bool,
        certificates: bool,
    ) -> None:
        self._db = database
        self.settings = settings
        self.config = settings.monitoring
        self.receivers = receivers
        # Seit 3.44.0: eigene Ziele und Abonnements der Benutzer, mit demselben Schlüssel.
        self.user_receivers = UserReceiverStore(database, receivers.box_factory)
        self.subscriptions = SubscriptionStore(database)
        self.api_tokens = ApiTokenStore(database, receivers.box_factory)
        self.weekly = WeeklyRunner(
            database,
            settings,
            receivers=receivers,
            user_receivers=self.user_receivers,
            subscriptions=self.subscriptions,
        )
        # Seit 3.68.0: Abos der Management-Summary an eigene Ziele.
        self.report_abos = ReportAboRunner(database, settings, user_receivers=self.user_receivers)
        self._systems = systems
        self._certificates = certificates
        self._lock = keep(database.path, "monitoring.sync", threading.Lock)
        self.state: SyncState = keep(database.path, "monitoring.state", SyncState)

    def rule_inputs(self) -> RuleInputs:
        certificates: CertificatesSettings = self.settings.certificates
        return RuleInputs(
            settings=self.config,
            base_url=self.settings.base_url,
            forecast_warn_days=self.settings.systems_forecast_warn_days,
            systems=self._systems,
            certificates=self._certificates and certificates.notify_enabled,
            certificate_critical_days=min(certificates.notify_thresholds_days, default=1),
            # Seit 3.10.0 auch ohne Blackbox Exporter: Zulieferer melden über die API.
            probes=self._systems,
            vulnerability_fetch_days=(
                self.settings.vulnerabilities.alert_fetch_days
                if self.settings.is_enabled(VULNERABILITIES_APP)
                else 0
            ),
            ad_groups=(
                self.settings.is_enabled(ADWATCH_APP)
                and self.settings.adwatch.alert
                and bool(self.settings.adwatch.groups)
            ),
            automic=(self.settings.is_enabled(AUTOMIC_APP) and self.settings.automic.enabled),
            automic_silence_minutes=self.settings.automic.silence_minutes,
            licenses=self.settings.is_enabled(LICENSES_APP),
            sap=self.settings.is_enabled(SAP_APP),
            runbooks=RunbookRepository(self._db).everything(),
            licenses_failures=self.settings.licenses.failures_alert,
            endpoints=(
                self._certificates
                and certificates.monitoring.enabled
                and certificates.monitoring.notify != "off"
            ),
        )

    def probe_inputs(self) -> tuple[list, list]:
        """(Ziele, Prüfungen) der aktiven Prüfungen; leer ohne Blackbox Exporter."""
        if not (self.config.probes and self._systems):
            return [], []
        probes = ProbeRepository(self._db)
        checks = probes.all()
        inventory = self.settings.inventory
        networks = (
            *inventory.extra_networks,
            *self.settings.certificates.monitoring.extra_networks,
        )
        systems = SystemRepository(self._db)
        targets = probe_targets(
            systems.list_systems(),
            checks,
            probes.parents(),
            methods=probes.methods(),
            winrm_port=inventory.port,
            ssh_port=inventory.ssh_port,
            networks=networks,
            tags=systems.server_tags(),
        )
        return targets, checks

    def inputs(self) -> GenerateInputs:
        targets, checks = self.probe_inputs()
        return GenerateInputs(
            probes=targets,
            checks=checks,
            settings=self.config,
            rules=self.rule_inputs(),
            receivers=self.receivers.list(),
            receiver_secrets=self.receivers.secrets,
            personal=Personal(
                receivers=self.user_receivers.everything(),
                subscriptions=self.subscriptions.everything(),
                recipients=self.subscriptions.recipients(),
                owners=self._owner_routes(),
            ),
            user_receiver_secrets=self.user_receivers.secrets,
            smtp=self.settings.certificates.smtp,
            base_url=self.settings.base_url,
            dependencies=self._dependencies(),
            sap_dependencies=self._sap_dependencies(),
        )

    @teamscope.unrestricted()
    def sync(self, *, force_reload: bool = False) -> SyncState:
        """Konfiguration schreiben und bei Änderung Prometheus und Alertmanager neu laden."""
        if not self.config.enabled:
            return self.state
        with self._lock:
            rendered = render_all(self.inputs())
            errors: list[str] = []
            try:
                # Seit 4.0.0: das älteste gültige Token „nur lesen“ für Monitoring (bis 3.x
                # API_READ_TOKEN) ist das Passwort des Benutzers „token“ an Prometheus.
                result = write_all(
                    self.config,
                    rendered,
                    read_token=self.api_tokens.read_value(MONITORING_APP, utc_now()),
                )
            except OSError as exc:
                errors.append(f"Konfiguration nicht geschrieben ({type(exc).__name__})")
                result = None
            if result is not None:
                if result.prometheus_changed or force_reload:
                    problem = reload(
                        self.config.prometheus_url, headers=prometheus_auth(self.config)
                    )
                    if problem:
                        errors.append(f"Prometheus neu laden: {problem}")
                if self.config.probes and (result.blackbox_changed or force_reload):
                    problem = reload(self.config.blackbox_url)
                    if problem:
                        errors.append(f"Blackbox Exporter neu laden: {problem}")
                if result.alertmanager_changed or force_reload:
                    problem = reload(self.config.alertmanager_url)
                    if problem:
                        errors.append(f"Alertmanager neu laden: {problem}")
            if self.config.grafana:
                self._sync_grafana(rendered.problems, errors, force_reload=force_reload)
            self.state.at = utc_now()
            self.state.digest = result.digest if result else ""
            self.state.problems = list(rendered.problems)
            self.state.errors = errors
        self.schedule_maintenance()
        self.mirror_maintenance()
        summary = "; ".join(errors) if errors else f"Stand {self.state.digest}"
        record_job(self._db, JOB_MONITORING_SYNC, ok=not errors, summary=summary)
        if errors:
            logger.warning("Abgleich des Monitorings: %s", summary)
        return self.state

    def _dependencies(self) -> list[tuple[str, tuple[str, ...]]]:
        """Seit 3.67.0: Abhängigkeitsketten der Server für die Unterdrückung."""
        if not self._systems:
            return []
        probes = ProbeRepository(self._db)
        return ancestry(probes.parents(), probes.chain_names())

    def _sap_dependencies(self) -> list[tuple[str, tuple[str, ...]]]:
        """Seit 3.69.0: SAP-Systeme hängen von den Servern ihrer HANA-Datenbanken ab."""
        if not self._systems:
            return []
        return sap_chains(servers_by_sid(links(self._db)), self._dependencies())

    def _owner_routes(self) -> list[tuple[int, int, str]]:
        """Seit 3.66.0: Verantwortliche je Server für den Alertmanager."""
        if not self._systems:
            return []
        return [(r.server_id, r.user_id, r.level) for r in OwnerStore(self._db).routes()]

    def servers_of(self, user_id: int) -> int:
        """Zahl der Server, deren Alarme an diese Person gehen (Person oder Vertretung)."""
        return sum(1 for _, owner, _ in self._owner_routes() if owner == user_id)

    def _sync_grafana(self, problems: list[str], errors: list[str], *, force_reload: bool) -> None:
        """Dateien für Grafana (seit 3.38.0). Dashboards liest Grafana jede Minute von selbst,
        Datenquellen nach dem Neuladen über seine API; grafana.ini nur beim Start."""
        files, notes = grafana.render(
            grafana.GrafanaInputs(
                settings=self.config,
                base_url=self.settings.base_url,
                session_idle_minutes=self.settings.session_idle_minutes,
                session_ttl_hours=self.settings.session_ttl_hours,
            )
        )
        problems.extend(notes)
        try:
            written = grafana.write(self.config, files)
        except OSError as exc:
            errors.append(f"Grafana: Konfiguration nicht geschrieben ({type(exc).__name__})")
            return
        # Vor allem anderen: Die Aufrufe unten melden sich mit dem Admin-Konto an.
        note = grafana.check_admin_login(self.config)
        if note:
            problems.append(note)
        if written.datasources_changed or force_reload:
            problem = grafana.reload_datasources(self.config)
            # Beim ersten Start liest Grafana die Datei selbst; nicht erreichbar ist dann kein
            # Fehler des Abgleichs.
            if problem and not problem.startswith("nicht erreichbar"):
                errors.append(f"Grafana: Datenquellen neu laden: {problem}")
        if grafana.restart_needed(self.config, grafana.health(self.config)):
            problems.append(f"Grafana: {grafana.RESTART_HINT}")

    def schedule_maintenance(self) -> str:
        """Stummschaltungen der Wartungsfenster anlegen (seit 3.66.0); Problem oder ""."""
        try:
            created = schedule(
                PlanRepository(self._db),
                AlertmanagerClient(self.config.alertmanager_url),
                self.settings.display_timezone,
            )
        except BundleError as exc:
            logger.info("Wartungsfenster nicht eingeplant: %s", exc)
            return str(exc)
        if created:
            logger.info("Wartungsfenster: %d Stummschaltung(en) angelegt", created)
        return ""

    def mirror_maintenance(self) -> None:
        """Wartungen für den Verfügbarkeitsbericht merken (seit 3.11.0); scheitert still."""
        try:
            silences = AlertmanagerClient(self.config.alertmanager_url).silences()
        except BundleError as exc:
            logger.info("Wartungen nicht gelesen: %s", exc)
            return
        AvailabilityRepository(self._db).mirror(silences)


async def run_sync_scheduler(service: MonitoringService) -> None:
    """Erster Abgleich gleich beim Start, danach im eingestellten Abstand.

    Scheitert das Neuladen (beim gemeinsamen Start sind Prometheus und Alertmanager oft noch
    nicht bereit), folgt der nächste Versuch nach ``RETRY_SECONDS`` statt erst nach dem Takt;
    sonst stünde bis dahin ein Fehler auf der Seite Zustand.
    """
    interval = service.config.sync_minutes * 60
    force = True
    while True:
        failed = True
        try:
            state = await asyncio.to_thread(service.sync, force_reload=force)
            failed = bool(state.errors)
        except Exception as exc:  # ein Fehler darf den Takt nicht beenden
            log_failure(logger, JOB_MONITORING_SYNC, exc)
        # Nach einem Fehler beim nächsten Versuch auf jeden Fall neu laden.
        force = failed
        await asyncio.sleep(min(interval, RETRY_SECONDS) if failed else interval)

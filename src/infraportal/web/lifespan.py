"""Start und Ende des Portals: Migration, Ersteinrichtung, Hintergrundläufe."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from ..adperm.verify import run_order_check
from ..adwatch.sync import run_watch_scheduler
from ..automic.sync import run_automic_scheduler
from ..autoupdateplan import run_auto_update
from ..backup import run_backup_scheduler
from ..certificates.web import start_monitor_scheduler, start_ticket_scheduler
from ..config import Settings
from ..db import Database, sqlite_is_current, utc_now
from ..devopsreminder import run_reminder_scheduler
from ..docs.review import run_review_scheduler
from ..firewall.portcheck import run_portcheck_scheduler
from ..jobs import JOB_MATURITY, JOB_REPORT_STOCK, run_periodic
from ..licenses.sync import run_license_scheduler
from ..monitoring.alerthistory import AlertHistory
from ..monitoring.alertmanager import AlertmanagerClient
from ..monitoring.alertmemory import AlertMemory, run_alert_memory
from ..monitoring.availability import (
    AvailabilityRepository,
    prometheus_range,
    run_availability_scheduler,
)
from ..monitoring.generate import prometheus_auth
from ..monitoring.maintenance_end import run_maintenance_end
from ..monitoring.service import run_sync_scheduler
from ..monitoring.watchdog import run_watchdog
from ..notifications.digest import run_weekly_scheduler
from ..notifications.report_abo import run_report_abo_scheduler
from ..reports import stock
from ..repository import Repository
from ..software.scanner import run_software_scheduler
from ..systems.inventory import run_inventory_scheduler, run_state_scheduler
from ..systems.maturity import Summary
from ..tasks.expiry import run_expiry_scheduler
from ..tasks.notify import run_daily_scheduler
from ..tasks.ticketsync import run_ticket_sync
from ..team_term import TERM
from ..ticketboard.sync import run_board_scheduler
from ..vulnerabilities.sync import run_vulnerability_scheduler
from .apps import Apps
from .auto_update import background_service
from .common import _bootstrap_admin, _prepare_setup, logger
from .expiry_tasks import expiry_job
from .install_maintenance import install_maintenance, run_install_maintenance
from .settings_notes import ad_tls_warning


async def _record_maturity(record: Callable[[], Summary], database: Database) -> None:
    """Hält stündlich den Reifegrad des Tages fest; der letzte Wert des Tages bleibt."""
    await run_periodic(
        JOB_MATURITY,
        record,
        interval=3600,
        first_delay=180,
        log=logger,
        database=database,
        summary=lambda found: f"{found.servers} Server, {found.rated} bewertet",
    )


async def _record_stock(settings: Settings, database: Database, apps: Apps) -> None:
    """Hält stündlich den Bestand des Tages für die Berichte fest, je Team mit dem Reifegrad."""

    def record() -> int:
        ratings = apps.systems.state.maturity_ratings() if apps.systems is not None else []
        return stock.record(
            database,
            utc_now().astimezone(settings.display_timezone).date(),
            [(rating.system.id, rating.score) for rating in ratings],
            {rating.system.id for rating in ratings if rating.capped},
        )

    await run_periodic(
        JOB_REPORT_STOCK,
        record,
        interval=3600,
        first_delay=240,
        log=logger,
        database=database,
        summary=lambda teams: f"{teams} {TERM.many}",
    )


def make_lifespan(
    settings: Settings,
    database: Database,
    repository: Repository,
    setup_file: Path,
    apps: Apps,
    *,
    start_scheduler: bool,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    certificates_app = apps.certificates
    systems_app = apps.systems
    software_app = apps.software

    def prepare() -> None:
        """Migration und Ersteinrichtung; im Threadpool, weil der Lifespan auch beim Neuaufbau
        im laufenden Portal läuft. Bis dahin stand jede Anfrage."""
        database.migrate()
        _bootstrap_admin(repository, settings)
        _prepare_setup(repository, setup_file)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await asyncio.to_thread(prepare)
        if apps.git is not None:
            # Seit 3.57.0: #-Verweise in Ständen von Repositories, die noch nie gelesen wurden.
            try:
                await asyncio.to_thread(apps.git.state.index_commits)
            except (sqlite3.Error, OSError):
                logger.exception("Git: Verweise der Stände beim Start nicht gelesen")
        logger.info("Anwendungen: %s", ", ".join(a.id for a in settings.apps))
        if ad_tls_warning(settings):
            # In der Verwaltung steht dieselbe Warnung.
            logger.warning(
                "AD_TLS_VERIFY=false: Das Zertifikat der Domänencontroller wird nicht geprüft"
            )
        if not sqlite_is_current():
            logger.warning(
                "SQLite %s ist veraltet, das Paket aktualisieren", sqlite3.sqlite_version
            )
        tasks: list[asyncio.Task[None]] = []
        if certificates_app is not None and start_scheduler:
            for start in (
                start_ticket_scheduler,
                start_monitor_scheduler,
            ):
                task = start(settings.certificates, certificates_app)
                if task is not None:
                    tasks.append(task)
        if systems_app is not None and start_scheduler and settings.inventory.enabled:
            logger.info(
                "Inventarisierung aktiv: Abstand=%d h, Pause nach %d Tagen, Konto %s",
                settings.inventory.interval_hours,
                settings.inventory.pause_after_days,
                "hinterlegt" if settings.inventory.has_account else "fehlt",
            )
            tasks.append(asyncio.create_task(run_inventory_scheduler(systems_app.state.inventory)))
            # Seit 3.2.0: kurzer Lauf zwischen den vollen Abfragen (INVENTORY_STATE_MINUTES).
            tasks.append(asyncio.create_task(run_state_scheduler(systems_app.state.inventory)))
        if (
            apps.firewall is not None
            and apps.firewall.state.port_check is not None
            and apps.firewall.state.port_check.nightly
            and start_scheduler
        ):
            # Seit 3.68.0: nachts unbestätigte Firewall-Regeln von der Quelle aus prüfen; seit
            # 3.71.0 nur mit dem eigenen Schalter (Vorgabe aus).
            tasks.append(
                asyncio.create_task(
                    run_portcheck_scheduler(
                        apps.firewall.state.port_check, settings.display_timezone
                    )
                )
            )
        if systems_app is not None and start_scheduler:
            # Seit 3.26.0: einmal je Stunde den Reifegrad des Tages festhalten (Verlauf).
            tasks.append(
                asyncio.create_task(_record_maturity(systems_app.state.maturity_record, database))
            )
        if apps.reports is not None and start_scheduler:
            tasks.append(asyncio.create_task(_record_stock(settings, database, apps)))
        if software_app is not None and start_scheduler:
            tasks.append(
                asyncio.create_task(
                    run_software_scheduler(
                        software_app.state.scanner, settings.software.scan_interval_hours, database
                    )
                )
            )
            maintenance = install_maintenance(settings, database, None)
            if maintenance is not None:
                # Wartung während einer Installation wieder aufheben, auch die von vor dem Neustart.
                tasks.append(asyncio.create_task(run_install_maintenance(maintenance, database)))
        if (
            apps.ticketboard is not None
            and apps.ticketboard.state.sync is not None
            and start_scheduler
        ):
            # Seit 3.23.0: Stand der Ticket-Übersicht; ohne Azure DevOps gibt es keinen Abruf.
            tasks.append(asyncio.create_task(run_board_scheduler(apps.ticketboard.state.sync)))
        if apps.adwatch is not None and apps.adwatch.state.sync is not None and start_scheduler:
            # Seit 3.25.0: Prüfung der beobachteten AD-Gruppen; ohne AD-Zugang gibt es keine.
            tasks.append(asyncio.create_task(run_watch_scheduler(apps.adwatch.state.sync)))
        if apps.adperm is not None and apps.adperm.state.order_check and start_scheduler:
            # Rückmeldung zu offenen AD-Aufträgen; ohne AD-Zugang gibt es keine.
            tasks.append(asyncio.create_task(run_order_check(apps.adperm.state.order_check)))
        if apps.vulnerabilities is not None and start_scheduler:
            # Seit 3.5.0: Abruf aus dem Security Center; ohne Adresse und Schlüssel tut er nichts.
            tasks.append(
                asyncio.create_task(run_vulnerability_scheduler(apps.vulnerabilities.state.sync))
            )
        if apps.automic is not None and start_scheduler:
            # Seit 3.40.0: Läufe aus Automic; ohne Adresse, Mandant und Token tut er nichts.
            tasks.append(asyncio.create_task(run_automic_scheduler(apps.automic.state.sync)))
        if apps.licenses is not None and start_scheduler:
            # Seit 3.41.0: Dienstkonten aus dem AD und das PAT der Azure-DevOps-Anbindung.
            tasks.append(asyncio.create_task(run_license_scheduler(apps.licenses.state.sync)))
        if apps.monitoring is not None and start_scheduler and not settings.monitoring.enabled:
            # Seit 3.0.0 verschickt nur noch der Alertmanager. Fehlt das Bündel (z. B. nur das
            # Image getauscht, ohne die neue docker-compose.yml), darf das nicht still enden.
            logger.warning(
                "Monitoring aus: MONITORING_CONFIG_DIR und die Adressen fehlen. Es gehen keine "
                "Benachrichtigungen raus, auch nicht zu ablaufenden Zertifikaten. "
                "docs/monitoring.md, „So hängt es zusammen“."
            )
        if apps.monitoring is not None and start_scheduler and settings.monitoring.enabled:
            logger.info(
                "Monitoring: Konfiguration in %s, Abgleich alle %d min",
                settings.monitoring.config_dir,
                settings.monitoring.sync_minutes,
            )
            tasks.append(asyncio.create_task(run_sync_scheduler(apps.monitoring.state.service)))
            # Seit 3.63.0: den ersten Beginn der Alarme merken (Spalte „Seit“).
            bundle = AlertmanagerClient(settings.monitoring.alertmanager_url)
            tasks.append(
                asyncio.create_task(
                    run_alert_memory(
                        AlertMemory(database),
                        bundle.alerts,
                        database,
                        AlertHistory(database, bundle.silences),
                    )
                )
            )
            tasks.append(
                asyncio.create_task(
                    run_maintenance_end(apps.monitoring.state.maintenance_end, database)
                )
            )
            if sys.platform == "win32":
                # Seit 4.13.0: Unter Windows startet das Portal die Aufgabe eines ausgefallenen
                # Dienstes des Bündels neu. Unter Docker gibt es den Lauf nicht.
                tasks.append(
                    asyncio.create_task(run_watchdog(apps.monitoring.state.watchdog, database))
                )
            if apps.systems is not None:
                # Seit 3.11.0: Verfügbarkeit je abgeschlossenem Tag.
                tasks.append(
                    asyncio.create_task(
                        run_availability_scheduler(
                            AvailabilityRepository(database),
                            lambda: prometheus_range(
                                settings.monitoring.prometheus_url,
                                prometheus_auth(settings.monitoring),
                            ),
                            settings.display_timezone,
                            database,
                        )
                    )
                )
        if apps.monitoring is not None and start_scheduler:
            # Seit 3.44.0: Wochenübersicht der Abonnements; versendet das Portal selbst.
            tasks.append(
                asyncio.create_task(run_weekly_scheduler(apps.monitoring.state.service.weekly))
            )
            # Seit 3.68.0: Abos der Management-Summary.
            tasks.append(
                asyncio.create_task(
                    run_report_abo_scheduler(apps.monitoring.state.service.report_abos)
                )
            )
        if apps.tasks is not None and apps.tasks.state.daily is not None and start_scheduler:
            # Seit 3.47.0: Tagesübersicht der Aufgaben; nur mit Monitoring (persönliche Ziele).
            tasks.append(asyncio.create_task(run_daily_scheduler(apps.tasks.state.daily)))
        if apps.tasks is not None and apps.tasks.state.ticket_sync is not None and start_scheduler:
            # Seit 3.59.0: Tickets als Punkte der Checkliste, Abgleich mit Azure DevOps.
            tasks.append(
                asyncio.create_task(run_ticket_sync(apps.tasks.state.ticket_sync, database))
            )
        expiry = expiry_job(settings, database) if start_scheduler else None
        if expiry is not None:
            # Aufgaben aus ablaufenden Zertifikaten, Lizenzen und Zugängen, einmal am Tag.
            tasks.append(asyncio.create_task(run_expiry_scheduler(expiry)))
        if apps.devops_reminder is not None and start_scheduler:
            # Seit 4.3.0: Ablauf der eigenen Zugriffstoken für Azure DevOps.
            tasks.append(asyncio.create_task(run_reminder_scheduler(apps.devops_reminder)))
        if apps.docs is not None and start_scheduler:
            # Seit 3.52.0: Freigabe abgleichen und Aufgaben zur fälligen Prüfung anlegen.
            tasks.append(
                asyncio.create_task(run_review_scheduler(apps.docs.state.review_job, database))
            )
        if settings.backup is not None and start_scheduler:
            tasks.append(
                asyncio.create_task(
                    run_backup_scheduler(database, settings.database_path, settings.backup)
                )
            )
        if settings.auto_update.available and start_scheduler:
            updates = background_service(settings, database, apps)
            tasks.append(asyncio.create_task(run_auto_update(updates, database)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    return lifespan

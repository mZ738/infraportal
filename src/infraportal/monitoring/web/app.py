"""Anwendung „Monitoring“ (seit 3.0.0): einzige Oberfläche des Bündels.

Alarme ansehen und quittieren (Stummschaltung im Alertmanager), Wartung einplanen, Ziele der
Benachrichtigung pflegen und testen, Zustand des Bündels. Lesen dürfen alle mit Zugang, alles
Schreibende braucht die Rolle „Benutzer“ in dieser Anwendung (seit 3.0.3; vorher waren Ziele und
Abgleich Admins vorbehalten, entgegen der Regel der Anwendungen). Adresse und Token eines Ziels
zeigt die Oberfläche nie an.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import people
from ...alertgone import without_gone
from ...alertnotes import AlertNotes
from ...audit import AuditLog
from ...audit import note as audit_note
from ...config import CERTIFICATES_APP, SYSTEMS_APP, Settings
from ...db import Database, utc_now
from ...repository import Session
from ...runtime_settings import SettingsStore, secret_box
from ...shared import keep
from ...suggestions import team_choices_for
from ...systems.repositories import SystemRepository
from ...ui.kit import (
    install_error_page,
    install_security,
    make_templates,
    page_context,
)
from ..alertmanager import Alert, AlertmanagerClient, BundleError
from ..alertmemory import AlertMemory
from ..hints import HintService
from ..maintenance_end import MaintenanceEnd
from ..receivers import KIND_TITLES, SEVERITY_TITLES, ReceiverStore
from ..rules import TEST_ALERT, WATCHDOG
from ..service import MonitoringService
from ..texts import FLASH
from ..watchdog import Watchdog, WatchdogState
from . import alerts as alerts_web
from . import alerts_bulk as alerts_bulk_web
from . import availability as availability_web
from . import plans as plans_web
from . import probes as probes_web
from . import pushchecks as pushchecks_web
from . import receivers as receivers_web
from . import runbooks as runbooks_web
from . import silences as silences_web
from . import statistics as statistics_web
from . import status as status_web
from .common import PREFIX
from .context import MonitoringContext

logger = logging.getLogger("infraportal.monitoring.web")

_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 128 * 1024
"""Reicht für rund 1.000 angekreuzte Alarme mit ihrem Text; bearbeitet werden höchstens
``alerts_bulk.MAX_ALERTS``, aber die Meldung dazu soll die Seite liefern, kein HTTP 413."""
MAX_COMMENT = 300
SEVERITY_ORDER = {"critical": 0, "warning": 1}
SEVERITY_LABELS = {"critical": "kritisch", "warning": "Warnung"}


def _comment(raw: str) -> str:
    text = " ".join(raw.split())
    if len(text) > MAX_COMMENT:
        raise ValueError(f"Höchstens {MAX_COMMENT} Zeichen.")
    return text


def create_app(
    settings: Settings,
    database: Database,
    *,
    audit: AuditLog | None = None,
    task_backlinks: Callable[..., object] | None = None,
    alert_notes: AlertNotes | None = None,
) -> FastAPI:
    store = SettingsStore(database)
    key_env = {"DATABASE_PATH": str(settings.database_path)}
    if os.environ.get("SECRET_KEY_FILE"):
        key_env["SECRET_KEY_FILE"] = os.environ["SECRET_KEY_FILE"]
    receivers = ReceiverStore(database, lambda: secret_box(key_env, store))
    service = MonitoringService(
        database,
        settings,
        receivers,
        systems=settings.is_enabled(SYSTEMS_APP),
        certificates=settings.is_enabled(CERTIFICATES_APP),
    )
    client = AlertmanagerClient(settings.monitoring.alertmanager_url)
    system_repository = SystemRepository(database)

    app = FastAPI(title="Monitoring", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.service = service
    # Seit 4.13.0: Wächter der Dienste unter Windows; sein Zustand überlebt den Neuaufbau.
    app.state.watchdog = Watchdog(
        settings.monitoring, keep(database.path, "monitoring.watchdog", WatchdogState), audit=audit
    )
    app.state.settings_store = store
    templates = make_templates(
        _PACKAGE_DIR,
        PREFIX,
        settings.display_timezone,
        database=database,
        team_choices=team_choices_for(database, settings.enabled_apps),
        # Seit 3.57.0: #-Verweise im Grund einer Quittierung (tasklinks.Backlinks).
        task_backlinks=task_backlinks,
    )
    templates.env.globals["kind_titles"] = KIND_TITLES
    templates.env.globals["severity_titles"] = SEVERITY_TITLES
    templates.env.globals["severity_labels"] = SEVERITY_LABELS
    templates.env.globals["systems_prefix"] = f"/{SYSTEMS_APP}"
    templates.env.globals["bundle_enabled"] = settings.monitoring.enabled
    templates.env.globals["grafana_enabled"] = settings.monitoring.grafana
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)
    install_error_page(app, templates)

    def render(
        request: Request, name: str, session: Session, *, status_code: int = 200, **context: object
    ) -> Response:
        return templates.TemplateResponse(
            request,
            name,
            {
                **page_context(request, session, FLASH),
                **context,
            },
            status_code=status_code,
        )

    def note(request: Request, session: Session, action: str, target: str) -> None:
        logger.info("%s: %s von %s", action, target, session.user.username)
        audit_note(request, audit, session.user.username, action, target=target)

    def redirect(path: str, msg: str) -> RedirectResponse:
        # Der Pfad darf schon eine Abfrage tragen (?tab=wartungsfenster wählt den Reiter).
        sep = "&" if "?" in path else "?"
        return RedirectResponse(f"{PREFIX}{path}{sep}msg={msg}", status_code=303)

    def require_bundle() -> None:
        if not settings.monitoring.enabled:
            raise StarletteHTTPException(status_code=404)

    # -- Alarme ----------------------------------------------------------------------------

    def load_alerts() -> tuple[list[Alert], str]:
        """Alarme ohne Watchdog und Testalarm, nach Stufe und Beginn; dazu ein Fehlertext."""
        if not settings.monitoring.enabled:
            return [], ""
        try:
            alerts = [a for a in client.alerts() if a.name not in (WATCHDOG, TEST_ALERT)]
        except BundleError as exc:
            return [], str(exc)
        alerts = without_gone(database, alerts)
        # Seit 3.63.0 mit dem frühesten bekannten Beginn (vergessen darf nur der Hintergrundlauf).
        alerts = AlertMemory(database).observe(alerts, utc_now())
        earliest = datetime.min.replace(tzinfo=UTC)
        alerts.sort(key=lambda a: (SEVERITY_ORDER.get(a.severity, 9), a.since or earliest))
        return alerts, ""

    # -- Quittieren und „Ich kümmere mich“: alerts.py; Hinweise an die Ziele: hints.py --------

    notes = alert_notes or AlertNotes()
    hints = HintService(
        settings,
        client,
        receivers,
        service.user_receivers,
        name=people.names(database).text,
    )
    notes.connect(hints.sink)
    app.state.hints = hints
    # Nach einer Wartung: eine Nachricht je Ziel mit den Alarmen, die noch offen sind.
    app.state.maintenance_end = MaintenanceEnd(database, settings, client, hints.targets)

    ctx = MonitoringContext(
        settings=settings,
        database=database,
        client=client,
        receivers=receivers,
        service=service,
        system_repository=system_repository,
        notes=notes,
        hints=hints,
        render=render,
        redirect=redirect,
        note=note,
        require_bundle=require_bundle,
        load_alerts=load_alerts,
        clean_comment=_comment,
    )
    # Reihenfolge der Router = Reihenfolge der Routen (feste Pfade vor denen mit Platzhalter).
    app.include_router(alerts_web.create_router(ctx))
    app.include_router(alerts_bulk_web.create_router(ctx))
    # Stummschaltungen und Wartung
    app.include_router(silences_web.create_router(ctx))
    app.include_router(runbooks_web.create_router(ctx))
    app.include_router(plans_web.create_router(ctx))
    # Ziele
    app.include_router(receivers_web.create_router(ctx))
    # Erreichbarkeit (seit 3.9.0)
    app.include_router(probes_web.create_router(ctx))
    app.include_router(availability_web.create_router(ctx))
    app.include_router(statistics_web.create_router(ctx))
    # Seit 3.42.0: Push-Prüfungen, gemeldet per API (pushchecks.py).
    app.include_router(pushchecks_web.create_router(ctx))
    # Grafana (seit 3.38.0) und Zustand
    app.include_router(status_web.create_router(ctx))
    return app

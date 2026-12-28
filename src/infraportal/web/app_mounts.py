"""Die Anwendungen des Portals unter ihrem Pfad einhängen, hinter der Anmeldung."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from starlette.routing import Mount

from ..config import (
    AD_APP,
    ADCOMPARE_APP,
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    DOCS_APP,
    FIREWALL_APP,
    GIT_APP,
    LICENSES_APP,
    MONITORING_APP,
    REPORTS_APP,
    SAP_APP,
    SAPPACKAGES_APP,
    SOFTWARE_APP,
    SYSTEMS_APP,
    TASKS_APP,
    TICKETBOARD_APP,
    TICKETS_APP,
    VULNERABILITIES_APP,
    AppConfig,
    Settings,
)
from ..repository import Session
from ..scope import PortalNav
from .apps import Apps
from .middleware import SessionGate


def mount_apps(
    app: FastAPI,
    settings: Settings,
    apps: Apps,
    *,
    current_session: Callable[[Request], Session | None],
    login_redirect: Callable[[str | None], RedirectResponse],
    nav_for: Callable[..., PortalNav],
    denied_page: Callable[[Request, Session], Response],
) -> None:
    """Hängt jede Anwendung unter ihrem Pfad ein, hinter der Anmeldung des Portals."""
    certificates_app = apps.certificates
    firewall_app = apps.firewall
    ad_app = apps.adperm
    systems_app = apps.systems
    software_app = apps.software
    monitoring_app = apps.monitoring

    # --- Anwendungen ----------------------------------------------------------------------

    def app_root(target: AppConfig) -> Callable[[], Response]:
        def to_slash() -> Response:
            # Ohne abschließenden Schrägstrich auf /<id>/ umleiten.
            return RedirectResponse(target.path + "/", status_code=308)

        return to_slash

    # Klonen und Pushen liegt neben der Oberfläche der Anwendung Git, nicht hinter der
    # Anmeldung des Portals: git meldet sich mit Benutzername und Token an (git/smarthttp.py).
    # Die Route muss vor der Anwendung stehen, sonst fängt deren Anmeldung die Adresse ab.
    if apps.git is not None and settings.is_enabled(GIT_APP):
        app.router.routes.append(Mount(f"/{GIT_APP}/{{repo}}.git", app=apps.git.state.http))

    for target, module in (
        (next((a for a in settings.apps if a.id == CERTIFICATES_APP), None), certificates_app),
        (next((a for a in settings.apps if a.id == FIREWALL_APP), None), firewall_app),
        (next((a for a in settings.apps if a.id == AD_APP), None), ad_app),
        (next((a for a in settings.apps if a.id == SYSTEMS_APP), None), systems_app),
        (next((a for a in settings.apps if a.id == SOFTWARE_APP), None), software_app),
        (next((a for a in settings.apps if a.id == MONITORING_APP), None), monitoring_app),
        (
            next((a for a in settings.apps if a.id == VULNERABILITIES_APP), None),
            apps.vulnerabilities,
        ),
        (next((a for a in settings.apps if a.id == SAP_APP), None), apps.sap),
        (next((a for a in settings.apps if a.id == TICKETS_APP), None), apps.tickets),
        (next((a for a in settings.apps if a.id == ADCOMPARE_APP), None), apps.adcompare),
        (next((a for a in settings.apps if a.id == TICKETBOARD_APP), None), apps.ticketboard),
        (next((a for a in settings.apps if a.id == ADWATCH_APP), None), apps.adwatch),
        (next((a for a in settings.apps if a.id == REPORTS_APP), None), apps.reports),
        (next((a for a in settings.apps if a.id == AUTOMIC_APP), None), apps.automic),
        (next((a for a in settings.apps if a.id == LICENSES_APP), None), apps.licenses),
        (next((a for a in settings.apps if a.id == TASKS_APP), None), apps.tasks),
        (next((a for a in settings.apps if a.id == DOCS_APP), None), apps.docs),
        (next((a for a in settings.apps if a.id == GIT_APP), None), apps.git),
        (next((a for a in settings.apps if a.id == SAPPACKAGES_APP), None), apps.sappackages),
    ):
        if target is None or module is None:
            continue
        app.add_api_route(
            target.path, app_root(target), methods=["GET", "HEAD"], include_in_schema=False
        )
        app.router.routes.append(
            Mount(
                target.path,
                app=SessionGate(
                    module,
                    path=target.path,
                    app_id=target.id,
                    current_session=current_session,
                    login_redirect=login_redirect,
                    nav_for=nav_for,
                    no_access=denied_page,
                ),
            )
        )

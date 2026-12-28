"""Lizenzen und Zugänge: Übersicht mit fälligen Einträgen und Auslastung (seit 3.41.0)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ...ui.kit import SessionDep
from ..evaluate import CredentialView, LicenseView
from .context import WebContext


def create_router(ctx: WebContext) -> APIRouter:
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    def overview(request: Request, session: SessionDep) -> Response:
        result = ctx.current()
        due: list[LicenseView | CredentialView] = [
            *result.due_licenses,
            *result.due_credentials,
        ]
        due.sort(key=lambda view: view.due.days if view.due.days is not None else 10**6)
        return ctx.render(
            request,
            "overview.html",
            session,
            result=result,
            due=due,
            usage=result.usage_licenses,
            failures={key: value for key, value in result.failures.items() if value},
            stale_minutes=ctx.config.report_stale_minutes,
        )

    return router

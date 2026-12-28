"""Software: Produkte, verfügbare Updates, Exporte und das Einlesen aller Ordner."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import csvexport
from ...paging import page_url, paginate
from ...ui.kit import SessionDep, posted, require_write
from ..config import is_unc
from ..installer import KIND_TITLES
from ..repository import Product
from .common import PAGE_SIZE, PREFIX
from .context import SoftwareContext


def create_router(ctx: SoftwareContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    repository = ctx.repository
    scanner = ctx.scanner
    render = ctx.render
    note = ctx.note
    local_datetime = ctx.local_datetime

    @router.get("/", response_class=HTMLResponse)
    def product_list(request: Request, session: SessionDep) -> Response:
        products = repository.list_products()
        return render(
            request,
            "list.html",
            session,
            products=products,
            counts=repository.counts(),
            updates=len(repository.updates()),
            root=settings.software.root,
            # Hinweis nur, wenn eine Freigabe (UNC) im Spiel ist; lokale Pfade brauchen kein Konto.
            needs_account=not settings.software.has_account
            and (is_unc(settings.software.root) or any(is_unc(p.folder) for p in products)),
            running=scanner.running,
            interval=settings.software.scan_interval_hours,
        )

    @router.get("/updates", response_class=HTMLResponse)
    def update_list(request: Request, session: SessionDep, page: str = "1") -> Response:
        updates = repository.updates()
        shown = paginate(len(updates), page, PAGE_SIZE)
        return render(
            request,
            "updates.html",
            session,
            updates=updates[shown.start : shown.end],
            total=len(updates),
            page=shown,
            page_url=lambda number: page_url({}, number),
            systems=len({u.system_id for u in updates}),
            unassigned=[p for p in repository.list_products() if not p.is_assigned],
        )

    @router.get("/updates.csv")
    def update_export(_: SessionDep) -> Response:
        return csvexport.response(
            "verfuegbare-updates.csv",
            ("Server", "Produkt", "Anwendung", "Installiert", "Verfügbar", "Datei"),
            (
                (u.system, u.product, u.installed_name, u.installed, u.available, u.file_name)
                for u in repository.updates()
            ),
        )

    @router.get("/products.csv")
    def product_export(_: SessionDep) -> Response:
        counts = repository.counts()

        def row(product: Product) -> tuple[object, ...]:
            latest = product.latest
            installed, updates = counts.get(product.id, (0, 0))
            if product.upgrade_codes:
                assignment = "UpgradeCode (MSI)"
            elif product.has_rule:
                assignment = "Regel bestätigt"
            else:
                assignment = "Zuordnung prüfen"
            return (
                product.name,
                product.folder,
                latest.version if latest else "",
                KIND_TITLES.get(latest.kind, latest.kind) if latest else "",
                latest.file_name if latest else "",
                installed if product.is_assigned else "",
                updates if product.is_assigned else "",
                assignment,
                local_datetime(product.scanned_at) if product.scanned_at else "",
                product.scan_error,
            )

        return csvexport.response(
            "software-produkte.csv",
            (
                "Produkt",
                "Ordner",
                "Verfügbar",
                "Art",
                "Datei",
                "Installiert auf",
                "Updates",
                "Zuordnung",
                "Zuletzt eingelesen",
                "Lesefehler",
            ),
            (row(product) for product in repository.list_products()),
        )

    @router.post("/scan")
    async def scan_all(request: Request, session: SessionDep) -> Response:
        require_write(request)
        await posted(request, session)
        started = scanner.start_background()
        await run_in_threadpool(
            note,
            request,
            session,
            "Software einlesen",
            "alle Ordner",
            "gestartet" if started else "läuft schon",
        )
        return RedirectResponse(
            f"{PREFIX}/?msg={'run_started' if started else 'run_busy'}", status_code=303
        )

    return router

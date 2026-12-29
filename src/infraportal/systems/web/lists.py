"""Server / Systeme: Übersicht, Einlesen, Suche nach Anwendungen und die Exporte."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import csvexport
from ...paging import page_url, paginate, sort_url
from ...ui.kit import SessionDep, can_write, posted, require_write
from ..models import INVENTORY_AUTO, INVENTORY_TITLES, SystemRecord
from ..owners import OwnerStore
from .common import (
    DISK_FULL_PERCENT,
    FILTER_DISK_FULL,
    FILTER_FAILED,
    FILTER_TITLES,
    FILTER_UNKNOWN_CERT,
    FILTERS,
    INVENTORY_FILTERS,
    PAGE_SIZE,
    PREFIX,
    SERVER_PAGE_SIZE,
    logger,
)
from .context import SystemsContext
from .rating import (
    BAND_OPTIONS,
    SORT_NAME,
    SORTS,
    in_band,
    ratings_of,
    sorted_systems,
    valid_band,
)


def _tenant_options(tenants: dict[int, tuple[str, ...]]) -> list[str]:
    """Alle Mandanten, die an Servern stehen, alphabetisch, jeder einmal."""
    found: dict[str, str] = {}
    for values in tenants.values():
        for value in values:
            found.setdefault(value.casefold(), value)
    return sorted(found.values(), key=str.casefold)


def with_tenant(
    systems: list[SystemRecord], tenants: dict[int, tuple[str, ...]], tenant: str
) -> list[SystemRecord]:
    """Nur Server mit diesem Mandanten (seit 3.42.0); leer = alle."""
    wanted = tenant.strip().casefold()
    if not wanted:
        return systems
    return [
        system
        for system in systems
        if any(value.casefold() == wanted for value in tenants.get(system.id, ()))
    ]


MINE = "1"
UNOWNED = "none"
MINE_VALUES = (MINE, UNOWNED)


class Without(set[int]):
    """Systeme, die der Filter ausschließt (statt einschließt): „ohne Verantwortliche“."""


def valid_mine(mine: str) -> str:
    return mine if mine in MINE_VALUES else ""


def only_mine(systems: list[SystemRecord], mine: set[int] | None) -> list[SystemRecord]:
    """Seit 3.66.0: nur Server, für die der Benutzer Person oder Vertretung ist; None = alle.
    Seit 4.13.0 auch umgekehrt (:class:`Without`): nur Server ohne verantwortliche Person."""
    if mine is None:
        return systems
    if isinstance(mine, Without):
        return [system for system in systems if system.id not in mine]
    return [system for system in systems if system.id in mine]


def mine_ids(ctx: SystemsContext, user_id: int, mine: str) -> set[int] | None:
    """Filter „Verantwortlich“: ``mine=1`` die Systeme des Benutzers, ``mine=none`` alle ohne
    verantwortliche Person, sonst None."""
    store = OwnerStore(ctx.repository.database)
    if mine == MINE:
        return store.systems_of(user_id)
    return Without(store.owned()) if mine == UNOWNED else None


def create_router(ctx: SystemsContext) -> APIRouter:
    router = APIRouter()
    settings = ctx.settings
    repository = ctx.repository
    inventory = ctx.inventory
    render = ctx.render
    note = ctx.note
    load = ctx.load
    local_datetime = ctx.local_datetime
    filtered = ctx.filtered

    @router.get("/", response_class=HTMLResponse)
    def system_list(
        request: Request,
        session: SessionDep,
        q: str = "",
        page: str = "1",
        status: str = "",
        tenant: str = "",
        mine: str = "",
        band: str = "",
        sort: str = "",
        direction: Annotated[str, Query(alias="dir")] = "",
    ) -> Response:
        query = q.strip()[:200]
        tenant = tenant.strip()[:200]
        mine = valid_mine(mine)
        view = filtered(query, status)
        tenants = repository.tenants()
        owned = OwnerStore(repository.database).owned()
        # Reifegrad: Spalte, Filter nach Stufe und Reihenfolge, wie auf der Seite „Reifegrad“.
        ratings = ratings_of(ctx, view)
        band = valid_band(band)
        sort = sort if sort in SORTS else SORT_NAME
        descending = direction == "desc"
        systems = only_mine(
            with_tenant(view.systems, tenants, tenant), mine_ids(ctx, session.user.id, mine)
        )
        systems = sorted_systems(in_band(systems, ratings, band), ratings, sort, descending)
        shown = paginate(len(systems), page, SERVER_PAGE_SIZE)
        base_query = {
            key: value
            for key, value in (
                ("q", query),
                ("status", status),
                ("tenant", tenant),
                ("mine", mine),
                ("band", band),
            )
            if value
        }
        sort_query = (
            {"sort": sort, "dir": "desc" if descending else "asc"}
            if sort != SORT_NAME or descending
            else {}
        )
        full_query = {**base_query, **sort_query}
        # Die Statusknöpfe behalten die übrigen Filter; ihre Zahlen gelten für diese Auswahl.
        chosen: set[int] | None = None
        if tenant or mine or band:
            every = filtered(query, "") if status else view
            rated = ratings_of(ctx, every) if status and band else ratings
            mine_set = mine_ids(ctx, session.user.id, mine)
            picked = only_mine(with_tenant(every.systems, tenants, tenant), mine_set)
            chosen = {system.id for system in in_band(picked, rated, band)}

        def count(ids: Iterable[int]) -> int:
            return len(set(ids) if chosen is None else chosen & set(ids))

        kept = {key: value for key, value in full_query.items() if key != "status"}

        def status_url(key: str) -> str:
            query_text = urlencode({"status": key, **kept} if key else kept)
            return f"{PREFIX}/" + (f"?{query_text}" if query_text else "")

        return render(
            request,
            "list.html",
            session,
            systems=systems[shown.start : shown.end],
            products=repository.products(),
            environments=repository.environments(),
            tenants=tenants,
            tenant=tenant,
            tenant_options=_tenant_options(tenants),
            # Seit 3.66.0: Verantwortliche je Server und der Filter „Meine Server“.
            mine=mine,
            unowned_count=sum(1 for system in view.systems if system.id not in owned),
            owners=OwnerStore(repository.database).all(),
            shown_count=len(systems),
            entered=repository.entered_addresses(),
            total=view.total,
            incomplete=view.incomplete if can_write(request) else 0,
            export_url="systems.csv" + ("?" + urlencode(full_query) if full_query else ""),
            ratings=ratings,
            band=band,
            band_options=BAND_OPTIONS,
            sort=sort,
            descending=descending,
            sort_query=sort_query,
            sort_url=lambda column: sort_url(
                base_query, column, current=sort, descending=descending, default=SORT_NAME
            ),
            status=status if status in FILTERS else "",
            page=shown,
            page_url=lambda number: page_url(full_query, number),
            query=query,
            states=view.states,
            status_url=status_url,
            failed_count=count(view.failed_ids),
            only_failed=status == FILTER_FAILED,
            full_count=count(view.full_ids),
            unknown_count=count(view.unknown),
            only_unknown=status == FILTER_UNKNOWN_CERT,
            only_full=status == FILTER_DISK_FULL,
            health=view.health,
            missing_count=count(view.missing_ids),
            reboot_count=count(view.reboot_ids),
            filling_count=count(view.filling_ids),
            # Seit 2.15.0: je Prüfung Schlüssel, Titel und Zahl der Server.
            check_buttons=[
                (key, title, count(view.check_ids.get(key, ())))
                for key, title in FILTER_TITLES.items()
            ],
            # Seit 3.1.0: je Art der Inventarisierung Schlüssel, Titel und Zahl der Server.
            inventory_buttons=[
                (key, INVENTORY_TITLES[mode], count(view.inventory_ids.get(key, ())))
                for key, mode in INVENTORY_FILTERS.items()
            ],
            external_count=count(view.external_ids),
            check_flags=view.check_flags,
            forecast_warn_days=settings.systems_forecast_warn_days,
            disk_full_percent=DISK_FULL_PERCENT,
            inventory_enabled=settings.inventory.enabled,
            inventory_running=inventory.running,
        )

    @router.post("/inventory/run")
    async def inventory_run(request: Request, session: SessionDep) -> Response:
        """Alle fälligen Systeme jetzt abfragen, im Hintergrund (nur Admins)."""
        require_write(request)
        await posted(request, session)
        if not settings.inventory.enabled:
            return RedirectResponse(f"{PREFIX}/?msg=run_off", status_code=303)
        started = await run_in_threadpool(inventory.start_background, force=True)
        logger.info("Inventarisierung von %s angestoßen", session.user.username)
        await run_in_threadpool(
            note,
            request,
            session,
            "Server abfragen (alle)",
            "gestartet" if started else "läuft schon",
        )
        return RedirectResponse(
            f"{PREFIX}/?msg={'run_started' if started else 'run_busy'}", status_code=303
        )

    @router.post("/systems/{system_id}/inventory/run")
    async def inventory_run_one(request: Request, system_id: int, session: SessionDep) -> Response:
        """Ein System jetzt abfragen und das Ergebnis zeigen (nur Admins)."""
        require_write(request)
        await posted(request, session)
        system = await run_in_threadpool(load, system_id)
        # Der Knopf fehlt bei „extern“ und „keine“; die Route lehnt es ebenfalls ab.
        if not settings.inventory.enabled or system.inventory != INVENTORY_AUTO:
            return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg=run_off", status_code=303)
        if inventory.running:
            return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg=run_busy", status_code=303)

        def done(state) -> None:
            # Läuft im Hintergrund, nachdem die Seite längst geantwortet hat (seit 2.4.1).
            result = state.result if state else "?"
            logger.info(
                "System %s von %s abgefragt: %s", system.name, session.user.username, result
            )
            note(request, session, "Server abfragen", f"{system.name}: {result}")

        if not await run_in_threadpool(inventory.start_one, system.id, done):
            return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg=run_busy", status_code=303)
        return RedirectResponse(f"{PREFIX}/systems/{system.id}?msg=query_started", status_code=303)

    def software_hits(name: str, version: str) -> list:
        # Ohne Suchbegriff gibt es keine Treffer: Die ganze Tabelle wäre zu lang.
        if not name.strip() and not version.strip():
            return []
        return repository.search_software(name[:200], version[:100])

    @router.get("/software", response_class=HTMLResponse)
    def software_search(
        request: Request, session: SessionDep, q: str = "", version: str = "", page: str = "1"
    ) -> Response:
        """Wo läuft eine Anwendung, in welcher Version (seit 1.31.0)."""
        name, wanted = q.strip()[:200], version.strip()[:100]
        hits = software_hits(name, wanted)
        shown = paginate(len(hits), page, PAGE_SIZE)
        query = {key: value for key, value in (("q", name), ("version", wanted)) if value}
        return render(
            request,
            "software.html",
            session,
            hits=hits[shown.start : shown.end],
            systems=len({hit.system_id for hit in hits}),
            searched=bool(name or wanted),
            page=shown,
            page_url=lambda number: page_url(query, number),
            export_url="software.csv?" + urlencode(query),
            query=name,
            version=wanted,
        )

    @router.get("/software.csv")
    def software_export(_: SessionDep, q: str = "", version: str = "") -> Response:
        return csvexport.response(
            "server-anwendungen.csv",
            ("Server", "Anwendung", "Version", "Hersteller", "Installiert"),
            (
                (hit.system, hit.name, hit.version, hit.publisher, hit.installed)
                for hit in software_hits(q, version)
            ),
        )

    @router.get("/systems.csv")
    def system_export(
        session: SessionDep,
        q: str = "",
        status: str = "",
        tenant: str = "",
        mine: str = "",
        band: str = "",
        sort: str = "",
        direction: Annotated[str, Query(alias="dir")] = "",
    ) -> Response:
        """Die Serverliste mit Suche und Statusfilter der Übersicht als CSV (seit 1.43.0; der
        Statusfilter seit 1.45.0, der Mandant seit 3.42.0)."""
        view = filtered(q.strip()[:200], status)
        states = view.states
        products = repository.products()
        environments = repository.environments()
        tenants = repository.tenants()
        owners = OwnerStore(repository.database).all()
        ratings = ratings_of(ctx, view)

        def row(system: SystemRecord) -> tuple[object, ...]:
            disk = system.fullest_disk
            state = states.get(system.id)
            condition = view.health.get(system.id)
            soonest = condition.soonest if condition else None
            rating = ratings[system.id]
            return (
                system.name,
                system.os_label,
                system.build_label,
                ", ".join(a.label for a in system.addresses),
                system.last_update,
                local_datetime(system.last_boot) if system.last_boot else "",
                ""
                if system.reboot_pending is None
                else ("ja" if system.reboot_pending else "nein"),
                system.hardware.cpu_logical or "",
                system.memory_gb,
                f"{disk.name} {disk.used_percent} %" if disk else "",
                system.software_count,
                system.inventory_title,
                state.reason_title if state and state.failed else "",
                local_datetime(system.last_report_at) if system.has_report else "",
                soonest[1].days if soonest else "",
                condition.patch.title if condition else "",
                products.get(system.id, ""),
                environments.get(system.id, ""),
                ", ".join(view.check_flags(system.id)),
                ", ".join(tenants.get(system.id, ())),
                owners[system.id].owner if system.id in owners else "",
                owners[system.id].deputy if system.id in owners else "",
                "" if rating.score is None else rating.score,
                rating.band,
            )

        return csvexport.response(
            "server.csv",
            (
                "Server",
                "Betriebssystem",
                "Build",
                "Adressen",
                "Letztes Update",
                "Letzter Neustart",
                "Neustart ausstehend",
                "Logische CPUs",
                "Arbeitsspeicher GB",
                "Vollstes Laufwerk",
                "Anwendungen",
                "Inventarisierung",
                "Abfrage fehlgeschlagen",
                "Letzte Meldung",
                "Voll in Tagen",
                "Patch-Stand",
                "Produkte",
                "Umgebung",
                "Hinweise",
                # Seit 3.42.0, neue Spalte am Ende.
                "Mandanten",
                # Seit 3.66.0.
                "Verantwortlich",
                "Vertretung",
                "Reifegrad (%)",
                "Stufe",
            ),
            (
                row(system)
                for system in sorted_systems(
                    in_band(
                        only_mine(
                            with_tenant(view.systems, tenants, tenant[:200]),
                            mine_ids(ctx, session.user.id, mine),
                        ),
                        ratings,
                        valid_band(band),
                    ),
                    ratings,
                    sort,
                    direction == "desc",
                )
            ),
        )

    @router.get("/lookup")
    def system_lookup(_: SessionDep, name: str = "") -> Response:
        """Sprungadresse für Querverweise: System nach Name, sonst Suche."""
        found = repository.find_by_name(name[:200])
        if found is not None:
            return RedirectResponse(f"{PREFIX}/systems/{found.id}", status_code=303)
        target = (
            f"{PREFIX}/?{urlencode({'q': name.strip()[:200]})}" if name.strip() else f"{PREFIX}/"
        )
        return RedirectResponse(target, status_code=303)

    return router

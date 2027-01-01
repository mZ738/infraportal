"""AD-Vergleich: Gruppen eines oder zweier Benutzer anzeigen und vergleichen (seit 3.20.0).

Seit 3.22.0 auch von der Gruppe aus: die Mitglieder einer oder zweier Gruppen, und beide
Ansichten als CSV.

Nur lesend. Die Anwendung nutzt den AD-Zugang des Portals (Verwaltung → Anbindungen) und dieselbe
Suche nach Benutzern wie die AD-Berechtigungen. Jede Abfrage steht im Änderungsprotokoll, weil
sie zeigt, wer in welchen Gruppen ist.

Hier: Dienste, Vorlagen, gemeinsame Helfer und die Router.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from ...audit import AuditLog
from ...config import Settings
from ...db import Database
from ...devopstickets import REASON_PARAM, explain
from ...integrations.azuredevops.client import WorkItemClient
from ...integrations.ldap.directory import DirectoryError, LdapDirectory, SearchDirectory
from ...repository import Session
from ...ui.kit import install_error_page, install_security, make_templates, page_context
from ..compare import SAME, align, counts
from ..members import GroupSide, align_members, member_counts
from ..targets import TargetStore
from . import groups as group_pages
from . import people, suggest, targets
from . import users as user_pages
from .common import (
    _MAX_BODY_BYTES,
    _PACKAGE_DIR,
    _STATUS,
    DOMAIN_ERROR,
    PREFIX,
    SHOW_ALL,
    SHOW_DIFF,
    Domains,
    GroupResult,
    Side,
    UserResult,
    _clean,
    domain_allowed,
)
from .context import AdcompareContext
from .targets import FLASH, TICKET_FAILED, TargetView


def create_app(
    settings: Settings,
    *,
    directory: SearchDirectory | None = None,
    domains: Domains | None = None,
    audit: AuditLog | None = None,
    database: Database | None = None,
    work_items: WorkItemClient | None = None,
    ticket_client: Callable[[int], WorkItemClient | None] = lambda user_id: None,
    has_pat: Callable[[int], bool] = lambda user_id: True,
) -> FastAPI:
    ad = settings.ad
    lookup = directory or LdapDirectory(ad)
    configured = directory is not None or ad.configured
    app = FastAPI(title="AD-Vergleich", docs_url=None, redoc_url=None, openapi_url=None)
    templates = make_templates(_PACKAGE_DIR, PREFIX, settings.display_timezone, database=database)
    templates.env.globals["configured"] = configured
    app.mount("/static", StaticFiles(directory=_PACKAGE_DIR / "static"), name="static")
    install_security(app, PREFIX, _MAX_BODY_BYTES)
    install_error_page(app, templates)

    def known_domains() -> list[tuple[str, str]]:
        """Jede Domäne einmal; teilen sich mehrere Mandanten eine, stehen alle Namen dabei."""
        found: dict[str, list[str]] = {}
        for domain, label in domains() if domains is not None else []:
            key = domain.strip().lower().rstrip(".")
            if key:
                names = found.setdefault(key, [])
                if label and label != key and label not in names:
                    names.append(label)
        choices = [
            (key, f"{', '.join(names)} ({key})" if names else key) for key, names in found.items()
        ]
        return sorted(choices, key=lambda choice: choice[1].casefold())

    def domain_known(domain: str) -> bool:
        """Nur Domänen der Auswahl; für jede andere gibt es keine Verbindung ins AD."""
        return domain_allowed(domain, (key for key, _ in known_domains()))

    def read(term: str, domain: str) -> Side:
        """Sucht den Benutzer wie die AD-Berechtigungen (Konto, sonst Name), liest die Gruppen."""
        term, domain = _clean(term, domain)
        if not term:
            return Side()
        if not domain_known(domain):
            return Side(term, domain, error=DOMAIN_ERROR)
        try:
            resolution = lookup.resolve(term, domain)
            if resolution.status == "ambiguous":
                return Side(
                    term,
                    domain,
                    error="Mehrere Benutzer passen. Bitte das Konto eines Treffers wählen.",
                    candidates=resolution.candidates,
                )
            if resolution.status != "found" or resolution.user is None:
                return Side(term, domain, error=f"Kein Benutzer „{term}“ in {domain} gefunden.")
            found = lookup.user_groups(resolution.user.sam, domain)
        except DirectoryError as exc:
            return Side(term, domain, error=str(exc))
        if found is None:
            return Side(term, domain, error=f"Das Konto „{term}“ ist im AD nicht eindeutig.")
        return Side(term, domain, found)

    def read_group(term: str, domain: str) -> GroupSide:
        """Sucht die Gruppe genau dieses Namens und liest ihre Mitglieder, auch verschachtelte."""
        term, domain = _clean(term, domain)
        if not term:
            return GroupSide()
        if not domain_known(domain):
            return GroupSide(term, domain, error=DOMAIN_ERROR)
        try:
            group = lookup.find_group(term, domain)
            if group is None:
                return GroupSide(term, domain, error=f"Keine Gruppe „{term}“ in {domain} gefunden.")
            found = lookup.members(group.name, domain)
        except DirectoryError as exc:
            return GroupSide(term, domain, error=str(exc))
        return GroupSide(term, domain, group, tuple(found))

    def flags(query: Mapping[str, str]) -> tuple[bool, str]:
        return query.get("nested") == "1", (
            SHOW_DIFF if query.get("show") == SHOW_DIFF else SHOW_ALL
        )

    def users(query: Mapping[str, str]) -> UserResult:
        nested, show = flags(query)
        left = read(query.get("a", ""), query.get("da", "")) if configured else Side()
        right = read(query.get("b", ""), query.get("db", "")) if configured else Side()
        # Nur der zweite Benutzer ausgefüllt: Er ist der eine, der gezeigt wird.
        if right.asked and not left.asked:
            left, right = right, Side()
        both = left.found is not None and right.found is not None
        rows = align(left.groups(nested), right.groups(nested)) if both else []
        totals = counts(rows)
        if show == SHOW_DIFF:
            rows = [row for row in rows if row.status != SAME]
        return UserResult(left, right, nested, show, rows, totals)

    def groups(query: Mapping[str, str]) -> GroupResult:
        nested, show = flags(query)
        left = read_group(query.get("a", ""), query.get("da", "")) if configured else GroupSide()
        right = read_group(query.get("b", ""), query.get("db", "")) if configured else GroupSide()
        if right.asked and not left.asked:
            left, right = right, GroupSide()
        both = left.group is not None and right.group is not None
        rows = align_members(left.members(nested), right.members(nested)) if both else []
        totals = member_counts(rows)
        if show == SHOW_DIFF:
            rows = [row for row in rows if row.status != SAME]
        return GroupResult(left, right, nested, show, rows, totals)

    def log(request: Request, session: Session, action: str, labels: list[str]) -> None:
        if labels and audit is not None:
            audit.record(
                session.user.username,
                request.client.host if request.client else "",
                action,
                target=", ".join(labels),
            )

    def page(
        request: Request,
        session: Session,
        name: str,
        result: UserResult | GroupResult,
        target: TargetView | None = None,
    ) -> Response:
        base = page_context(request, session, FLASH)
        if request.query_params.get("msg") in TICKET_FAILED:
            # Mit dem Grund aus Azure DevOps, den die Anlage gemerkt hat (devopstickets).
            base["flash"] = explain(
                FLASH[request.query_params["msg"]],
                session.user.id,
                request.query_params.get(REASON_PARAM, ""),
            )
        return templates.TemplateResponse(
            request,
            name,
            {
                **base,
                "target": target,
                "result": result,
                "left": result.left,
                "right": result.right,
                "nested": result.nested,
                "show": result.show,
                "show_diff": SHOW_DIFF,
                "domains": known_domains(),
                "status": _STATUS,
                "export_query": request.url.query,
            },
        )

    def render_target(request: Request, session: Session, name: str, **context) -> Response:
        status_code = context.pop("status_code", 200)
        return templates.TemplateResponse(
            request,
            name,
            {**page_context(request, session, FLASH), **context},
            status_code=status_code,
        )

    store = TargetStore(database) if database is not None else None
    if database is not None:
        ticket_settings = settings.adcompare_tickets
        devops = settings.azure_devops
        project = ticket_settings.project
        if devops is not None and work_items is not None and project:
            templates.env.globals["ticket_url"] = lambda number: devops.work_item_url(
                project, number
            )
        else:
            templates.env.globals["ticket_url"] = None
    templates.env.globals["targets_enabled"] = database is not None
    templates.env.globals["needs_pat"] = lambda user: not has_pat(user.id)

    ctx = AdcompareContext(
        settings=settings,
        lookup=lookup,
        configured=configured,
        domain_known=domain_known,
        read=read,
        users=users,
        groups=groups,
        note=log,
        page=page,
        render=render_target,
        audit=audit,
        database=database,
        store=store,
        work_items=work_items,
        ticket_client=ticket_client,
        has_pat=has_pat,
        target_view=targets.create_view(store) if store is not None else None,
        domains=known_domains,
    )
    # Die Sollvorlagen (seit 3.69.0) kommen wie bisher vor den Seiten „Benutzer“ und „Gruppen“.
    if store is not None:
        app.include_router(targets.create_router(ctx))
        app.include_router(people.create_router(ctx))
    app.include_router(user_pages.create_router(ctx))
    app.include_router(group_pages.create_router(ctx))
    app.include_router(suggest.create_router(ctx))
    return app

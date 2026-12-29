"""Regel-Check und Bestätigen der Regeln (firewall/rulecheck.py, firewall/reviews.py)."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from ... import csvexport
from ...fielderrors import FormError
from ...repository import Session
from ...ui.kit import SessionDep, form_str, recorded, require_write
from ..models import RuleMatch
from ..reviews import MAX_REASON, ReviewStore, split_accepted
from ..rulecheck import (
    ADMIN_PREFIX,
    MANY_PORTS_LIMIT,
    TITLES,
    WIDE_PREFIX,
    CheckedRule,
    check,
)
from .common import ViewerDep, unlocked
from .context import WebContext

logger = logging.getLogger(__name__)

MAX_CONFIRM = 2000
"""Regeln je Absenden; so viele hat kein Server."""
CSV_COLUMNS = (
    "Server / System",
    "Quelle",
    "Ziel",
    "Protokoll",
    "Port",
    "Zweck",
    "Befund",
    "Einzelheiten",
    "Akzeptiert",
    "Begründung",
)


def create_router(ctx: WebContext, store: ReviewStore) -> APIRouter:
    router = APIRouter()
    repository = ctx.repository

    def page(
        request: Request,
        session: Session,
        *,
        code: str = "",
        error: ValueError | None = None,
        error_rule: int = 0,
        reason: str = "",
        status_code: int = 200,
    ) -> Response:
        matches = repository.rule_matches()
        checked = check(matches)
        still_open, taken = split_accepted(checked, store.acceptances())
        reviews = store.reviews(match.rule for match in matches)
        due = sorted(
            ((match, reviews[match.rule.id]) for match in matches if reviews[match.rule.id].due),
            key=lambda item: (item[1].due_on, item[0].server.name.casefold()),
        )
        counts = {key: sum(1 for item in still_open if key in item.codes) for key in TITLES}
        return ctx.render(
            request,
            "rulecheck.html",
            session,
            rows=[item for item in still_open if not code or code in item.codes],
            total=len(still_open),
            taken=taken,
            due=due,
            counts=counts,
            titles=TITLES,
            code=code,
            months=store.months,
            rule_total=len(matches),
            limits=(WIDE_PREFIX, ADMIN_PREFIX, MANY_PORTS_LIMIT),
            max_reason=MAX_REASON,
            error=error,
            error_rule=error_rule,
            reason=reason,
            status_code=status_code,
        )

    @router.get("/regelcheck", response_class=HTMLResponse)
    def overview(
        request: Request,
        session: ViewerDep,
        code: Annotated[str, Query(alias="befund", max_length=20)] = "",
    ) -> Response:
        return page(request, session, code=code if code in TITLES else "")

    @router.get("/regelcheck.csv")
    def export(_: ViewerDep) -> Response:
        still_open, taken = split_accepted(check(repository.rule_matches()), store.acceptances())
        reasons = {item.match.rule.id: found.reason for item, found in taken}
        items = [*still_open, *(item for item, _found in taken)]
        return csvexport.response(
            "firewall-regelcheck.csv",
            CSV_COLUMNS,
            (
                (
                    item.match.server.name,
                    item.match.rule.source(item.match.server.own_label),
                    item.match.rule.destination(item.match.server.own_label),
                    item.match.rule.protocol.title,
                    item.match.rule.ports,
                    item.match.rule.description,
                    ", ".join(finding.title for finding in item.findings),
                    "; ".join(finding.detail for finding in item.findings),
                    "ja" if item.match.rule.id in reasons else "nein",
                    reasons.get(item.match.rule.id, ""),
                )
                for item in items
            ),
        )

    def finding_of(match: RuleMatch) -> CheckedRule | None:
        """Der Befund zu genau dieser Regel; „abgedeckt“ braucht die übrigen ihres Servers."""
        siblings = repository.rule_matches({match.server.id})
        return next((c for c in check(siblings) if c.match.rule.id == match.rule.id), None)

    @router.post("/servers/{server_id}/rules/{rule_id}/accept", response_class=HTMLResponse)
    async def accept(
        request: Request, server_id: int, rule_id: int, session: SessionDep
    ) -> Response:
        async with ctx.read_form(request, session.csrf_token) as form:
            reason = " ".join(form_str(form.get("reason")).split())
            seen = form_str(form.get("signature"))

        def handle() -> Response:
            require_write(request)
            server = unlocked(ctx.load_server(server_id))
            rule = ctx.load_rule(server.id, rule_id)
            item = finding_of(RuleMatch(server, rule))
            if item is None or item.signature != seen:
                return ctx.redirect("/regelcheck?msg=finding_changed")
            if not reason or len(reason) > MAX_REASON:
                text = (
                    f"Höchstens {MAX_REASON} Zeichen."
                    if reason
                    else "Bitte begründen, warum die Regel so bleiben soll."
                )
                return page(
                    request,
                    session,
                    error=FormError.one("reason", text),
                    error_rule=rule.id,
                    reason=reason,
                    status_code=400,
                )
            with recorded(
                ctx.note,
                request,
                session,
                "Firewall-Befund akzeptieren",
                f"{server.name}: Regel {rule.id}",
            ):
                store.accept(item, reason, session.user.username)
            logger.info("Befund zu Regel %s von %s akzeptiert", rule.id, session.user.username)
            return ctx.redirect("/regelcheck?msg=finding_accepted")

        return await run_in_threadpool(handle)

    @router.post("/servers/{server_id}/rules/{rule_id}/accept/withdraw")
    async def withdraw(
        request: Request, server_id: int, rule_id: int, session: SessionDep
    ) -> Response:
        async with ctx.read_form(request, session.csrf_token):
            pass

        def handle() -> Response:
            require_write(request)
            server = unlocked(ctx.load_server(server_id))
            rule = ctx.load_rule(server.id, rule_id)
            if store.withdraw(rule.id):
                ctx.note(
                    request,
                    session,
                    "Firewall-Befund wieder öffnen",
                    f"{server.name}: Regel {rule.id}",
                )
            return ctx.redirect("/regelcheck?msg=finding_reopened#auffaellig")

        return await run_in_threadpool(handle)

    @router.get("/servers/{server_id}/rules/confirm", response_class=HTMLResponse)
    def confirm_form(request: Request, server_id: int, session: SessionDep) -> Response:
        require_write(request)
        server = unlocked(ctx.load_server(server_id))
        rules = repository.list_rules(server.id)
        reviews = store.reviews(rules)
        # Fällige zuerst; die Sortierung lässt die übrige Reihenfolge stehen.
        rules.sort(key=lambda rule: not reviews[rule.id].due)
        return ctx.render(
            request,
            "rules_confirm.html",
            session,
            server=server,
            rules=rules,
            reviews=reviews,
            months=store.months,
            due_total=sum(1 for review in reviews.values() if review.due),
        )

    @router.post("/servers/{server_id}/rules/confirm")
    async def confirm(request: Request, server_id: int, session: SessionDep) -> Response:
        async with ctx.read_form(request, session.csrf_token, max_fields=MAX_CONFIRM + 5) as form:
            chosen = [form_str(value) for value in form.getlist("rule")]

        def handle() -> Response:
            require_write(request)
            server = unlocked(ctx.load_server(server_id))
            stamps = {}
            for value in chosen:
                number, _, stamp = value.partition("|")
                if number.isascii() and number.isdecimal() and len(number) < 16:
                    stamps[int(number)] = stamp
            if not stamps:
                return ctx.redirect(f"/servers/{server.id}/rules/confirm?msg=confirm_none")
            with recorded(
                ctx.note, request, session, "Firewall-Regeln bestätigen", server.name
            ) as entry:
                done = store.confirm(server.id, stamps, session.user.username)
                entry.target = f"{server.name}: {done} Regel(n)"
            logger.info(
                "%d Regel(n) an Server %s von %s bestätigt", done, server.id, session.user.username
            )
            if done < len(stamps):
                return ctx.redirect(f"/servers/{server.id}/rules/confirm?msg=confirm_changed")
            return ctx.redirect(f"/servers/{server.id}?msg=rules_confirmed#rules")

        return await run_in_threadpool(handle)

    return router

"""AD-Vergleich: Sollvorlagen gegen viele Personen, als Tabelle und als CSV.

Die Eingabe kommt per POST, damit die Konten nicht in der Adresse stehen. Beide Routen lesen nur
und stehen deshalb auch „Nur-Lesen“ offen; jede Abfrage steht einmal im Änderungsprotokoll.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import csvexport
from ...integrations.ldap.directory import DirectoryError
from ...repository import Session
from ...security import tokens_equal
from ...ui.kit import SessionDep, form_str
from ..people import MAX_PEOPLE, PeopleError, PersonRow, check_people, parse_people, too_many
from ..targets import MAX_COMBINED, STATE_INHERITED, Target, combine
from .common import DOMAIN_ERROR, _clean
from .context import AdcompareContext
from .targets import picked

MAX_TEXT = 200
"""So viel eines Ziels hält das Änderungsprotokoll fest (``audit.py``)."""
BUSY = "Es läuft schon eine Abfrage für viele Personen. Bitte gleich noch einmal versuchen."


@dataclass(frozen=True)
class PeopleQuery:
    """Die Eingabe der Seite."""

    domain: str = ""
    accounts: str = ""
    group: str = ""
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class PeopleResult:
    target: Target
    rows: list[PersonRow]
    source: str
    """Woher die Personen kommen, für Überschrift und Änderungsprotokoll."""

    @property
    def read(self) -> list[PersonRow]:
        return [row for row in self.rows if not row.problem]


def create_router(ctx: AdcompareContext) -> APIRouter:
    store, lookup, log, render = ctx.store, ctx.lookup, ctx.note, ctx.render
    if store is None:
        raise ValueError("Sollvorlagen brauchen die Datenbank.")
    router = APIRouter()
    running = threading.Lock()

    def show(
        request: Request,
        session: Session,
        query: PeopleQuery,
        *,
        result: PeopleResult | None = None,
        error: str = "",
        status_code: int = 200,
    ) -> Response:
        targets = store.all()
        return render(
            request,
            session,
            "people.html",
            targets=targets,
            chosen=[target.id for target in picked(targets, query.targets)],
            query=query,
            result=result,
            error=error,
            domains=ctx.domains(),
            max_people=MAX_PEOPLE,
            status_code=status_code,
        )

    async def entered(request: Request, session: Session) -> PeopleQuery:
        async with request.form(max_files=0, max_fields=MAX_COMBINED + 20) as form:
            if not tokens_equal(form_str(form.get("csrf_token")), session.csrf_token):
                raise StarletteHTTPException(status_code=403)
            group, domain = _clean(form_str(form.get("a")), form_str(form.get("da")))
            return PeopleQuery(
                domain,
                form_str(form.get("konten")).strip(),
                group,
                tuple(form_str(value) for value in form.getlist("vorlage")),
            )

    def members_of(group: str, domain: str) -> tuple[list[str], str]:
        found = lookup.find_group(group, domain)
        if found is None:
            raise PeopleError(f"Keine Gruppe „{group}“ in {domain} gefunden.")
        members = lookup.first_members(found.name, domain, MAX_PEOPLE + 1)
        if len(members) > MAX_PEOPLE:
            raise too_many(f"Die Gruppe „{found.name}“ hat mehr als {MAX_PEOPLE} Mitglieder.")
        if not members:
            raise PeopleError(f"Die Gruppe „{found.name}“ hat keine Mitglieder.")
        return [user.sam for user in members], f"Mitglieder von {found.name}"

    def run(query: PeopleQuery) -> PeopleResult:
        """Liest das AD; :class:`PeopleError` und ``DirectoryError`` tragen die Meldung."""
        chosen = picked(store.all(), query.targets)
        if not chosen:
            raise PeopleError("Bitte mindestens eine Sollvorlage wählen.")
        if query.accounts and query.group:
            raise PeopleError("Bitte entweder Konten oder eine Gruppe eingeben, nicht beides.")
        if not ctx.domain_known(query.domain):
            raise PeopleError(DOMAIN_ERROR)
        if not running.acquire(blocking=False):
            raise PeopleError(BUSY)
        try:
            if query.group:
                accounts, source = members_of(query.group, query.domain)
            else:
                accounts, source = list(parse_people(query.accounts)), "Liste"
            target = combine(chosen)
            rows = check_people(target, accounts, query.domain, lookup.user_groups)
        finally:
            running.release()
        return PeopleResult(target, rows, source)

    def record(request: Request, session: Session, action: str, result: PeopleResult) -> None:
        """Ein Eintrag je Abfrage, mit den Konten, deren Gruppen gelesen wurden."""
        if not result.read:
            return
        label = f"{result.target.name} ({result.source}, {len(result.read)} Personen): "
        for left, row in zip(range(len(result.read), 0, -1), result.read, strict=True):
            # Das Protokoll fasst höchstens MAX_TEXT Zeichen; was nicht passt, wird gezählt.
            if len(label) + len(row.account) > MAX_TEXT - 20:
                label += f"und {left} weitere"
                break
            label += f"{row.account}, " if left > 1 else row.account
        log(request, session, action, [label])

    def answer(request: Request, session: Session, query: PeopleQuery, *, csv: bool) -> Response:
        if not ctx.configured:
            raise StarletteHTTPException(status_code=404)
        try:
            result = run(query)
        except (PeopleError, DirectoryError) as exc:
            code = 400 if isinstance(exc, PeopleError) else 502
            return show(request, session, query, error=str(exc), status_code=code)
        if not csv:
            record(request, session, "AD-Sollvorlagen für Personen prüfen", result)
            return show(request, session, query, result=result)
        record(request, session, "AD-Sollvorlagen für Personen exportieren", result)
        return csvexport.response(
            "ad-sollvorlagen-personen.csv",
            ["Konto", "Name", "Domäne", "Fehlen", "Hinweis", *result.target.groups],
            [
                (
                    row.account,
                    row.name,
                    row.domain,
                    "" if row.problem else row.missing,
                    row.problem,
                    *(
                        f"geerbt über {state.via}"
                        if state.state == STATE_INHERITED
                        else state.state
                        for state in row.states
                    ),
                )
                for row in result.rows
            ],
        )

    @router.get("/personen", response_class=HTMLResponse)
    def people_page(request: Request, session: SessionDep) -> Response:
        wanted = tuple(request.query_params.getlist("vorlage"))
        return show(request, session, PeopleQuery(targets=wanted))

    @router.post("/personen", response_class=HTMLResponse)
    async def people_check(request: Request, session: SessionDep) -> Response:
        query = await entered(request, session)
        return await run_in_threadpool(lambda: answer(request, session, query, csv=False))

    @router.post("/personen/export.csv")
    async def people_export(request: Request, session: SessionDep) -> Response:
        query = await entered(request, session)
        return await run_in_threadpool(lambda: answer(request, session, query, csv=True))

    return router

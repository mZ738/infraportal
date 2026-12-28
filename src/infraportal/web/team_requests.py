"""Sachgebiet anfragen und Anfragen entscheiden (Daten: ``teamrequests.py``).

Wer keinem Sachgebiet angehört, fragt eines an: im Einrichtungs-Dialog (Schritt „Sachgebiet“,
``setup_wizard.py``) oder unter Konto → Team. Zur Wahl stehen die bekannten Sachgebiete,
dieselbe Liste wie unter Verwaltung → Standard-Berechtigungen. Nichts davon ist Pflicht.

Entscheiden darf jedes nicht gesperrte Mitglied des angefragten Sachgebiets und jeder Admin, nie
die Person selbst (``TeamRequests.decide`` prüft das beim Schließen der Anfrage). Die Seite
``/account/anfragen`` zeigt die offenen Anfragen, die der Betrachter entscheiden darf; die
Portalleiste zeigt ihre Zahl, solange es welche gibt. Es wird nichts verschickt.

Eine Genehmigung ordnet die Person dem Sachgebiet zu. Ob sie damit eingeschränkt ist, folgt
aus dem Schalter des Sachgebiets (``teamrestrictions.py``). Danach trägt das Portal die
Standard-Berechtigungen des Sachgebiets ein, über denselben Aufruf wie Verwaltung → Benutzer
(``TeamDefaults.apply``): nur anheben, nie herabstufen.

Die Person erfährt das Ergebnis als einmalige Meldung auf der nächsten Seite des Portals
(``base.html`` ruft ``team_notices`` auf; was dort erscheint, gilt als gesehen).
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import teamdefaults, teamscope
from ..audit import ACTOR_SYSTEM
from ..audit import note as audit_note
from ..repository import Session, User
from ..team_term import TERM
from ..teamrequests import (
    APPROVED,
    MAX_REASON,
    REJECTED,
    OpenRequestError,
    TeamRequest,
    TeamRequests,
)
from .common import _FLASH_MESSAGES
from .context import PortalContext

PAGE = "/account/anfragen"
REQUEST_PATH = "/account/team/anfragen"
WITHDRAW_PATH = "/account/team/zurueckziehen"
ACCOUNT_TAB = "/account?msg={}#team"

MESSAGES: dict[str, tuple[str, str]] = {
    "team_requested": (
        "success",
        "Die Anfrage ist gestellt. Ein Mitglied des {TERM.genitive} oder ein Admin entscheidet.",
    ),
    "team_request_open": ("warning", "Du hast schon eine offene Anfrage."),
    "team_request_invalid": ("error", "Bitte ein {TERM.one} aus der Liste wählen."),
    "team_request_member": ("info", "Du gehörst schon einem {TERM.one} an."),
    "team_withdrawn": ("success", "Die Anfrage ist zurückgezogen."),
    "team_withdraw_none": ("info", "Es gab keine offene Anfrage."),
    "team_approved": (
        "success",
        "Die Anfrage ist genehmigt. Die Person gehört jetzt zum {TERM.one}.",
    ),
    "team_rejected": ("success", "Die Anfrage ist abgelehnt."),
    "team_request_gone": (
        "warning",
        "Die Anfrage ist nicht mehr offen, oder du darfst nicht über sie entscheiden.",
    ),
}
# Die Meldungen des Portals stehen in ``common.py``; diese hier gehören zu diesem Modul und
# kommen beim Laden dazu, damit jede Seite des Portals sie nach einer Weiterleitung zeigt.
_FLASH_MESSAGES.update(MESSAGES)


class TeamRequestPages:
    """Was Konto, Einrichtungs-Dialog, Portalleiste und die Seite „Anfragen“ gemeinsam nutzen."""

    def __init__(self, ctx: PortalContext) -> None:
        self._ctx = ctx
        self.store = TeamRequests(ctx.database)
        self._defaults = teamdefaults.TeamDefaults(ctx.database)

    def known(self) -> list[str]:
        """Die bekannten Sachgebiete: die der Benutzer, die Vorschlagsliste und die mit
        Standard-Berechtigungen. Ohne Einschränkung gelesen: Zur Wahl steht jedes."""
        ctx = self._ctx
        with teamscope.unrestricted():
            return teamdefaults.team_names(
                ctx.repository.user_rows(),
                ctx.suggestion_store.for_forms().get("team", []),
                self._defaults.all(),
            )[: teamdefaults.MAX_TEAMS]

    def applies(self, user: User) -> bool:
        """Kann dieses Konto ein Sachgebiet anfragen? Kein Admin, noch kein Sachgebiet, und es
        gibt mindestens eines."""
        if user.is_admin or self._ctx.repository.member_teams(user.id):
            return False
        return bool(self.known())

    def missing(self, user: User) -> bool:
        return self.store.open_for(user.id) is None

    def context(self, user: User) -> dict[str, object]:
        """Für Konto und Schritt: Auswahl, offene Anfrage und der Stand der jüngsten."""
        self.sweep()
        member = self._ctx.repository.member_teams(user.id)
        choices = [] if user.is_admin or member else self.known()
        return {
            "member_teams": member,
            "team_choices": choices,
            "team_request": self.store.open_for(user.id),
            "team_last": self.store.latest_for(user.id),
        }

    def sweep(self) -> None:
        """Anfragen für Sachgebiete, die es nicht mehr gibt, verfallen (mit Eintrag)."""
        if not self.store.any_open():
            return
        for gone in self.store.expire_unknown(self.known()):
            self._ctx.audit.record(
                ACTOR_SYSTEM,
                "",
                f"Anfrage auf {TERM.one} verfallen",
                target=f"{gone.username}: {gone.team} ({TERM.one} gibt es nicht mehr)",
            )

    def submit(self, request: Request, user: User, raw: str) -> str:
        """Stellt die Anfrage; liefert den Schlüssel der Meldung (``team_requested`` = gestellt).
        Angenommen wird nur ein Sachgebiet aus der Liste, in deren Schreibweise."""
        if user.is_admin or self._ctx.repository.member_teams(user.id):
            return "team_request_member"
        wanted = " ".join(raw.split()).casefold()
        team = next((name for name in self.known() if name.casefold() == wanted), "")
        if not team:
            return "team_request_invalid"
        try:
            self.store.create(user.id, team)
        except OpenRequestError:
            return "team_request_open"
        self._note(request, user, f"{TERM.one} anfragen", f"{user.username}: {team}")
        return "team_requested"

    def withdraw(self, request: Request, user: User) -> str:
        gone = self.store.withdraw(user.id)
        if gone is None:
            return "team_withdraw_none"
        self._note(
            request, user, f"Anfrage auf {TERM.one} zurückziehen", f"{user.username}: {gone.team}"
        )
        return "team_withdrawn"

    def count(self, user: User) -> int:
        """Offene Anfragen, über die dieses Konto entscheiden darf (Zähler der Portalleiste)."""
        return self.store.count_for(user.id)

    def notices(self, session: Session | None) -> Callable[[], list[TeamRequest]]:
        """Für ``base.html``: liefert beim Aufruf die Entscheidungen, die die Person noch nicht
        gesehen hat, und merkt sie als gesehen. Erst die Seite ruft auf: Was nicht angezeigt
        wird, bleibt ungesehen."""
        if session is None:
            return list
        return partial(self.store.take_notices, session.user.id)

    def approve(self, request: Request, decider: User, request_id: int) -> str:
        self.sweep()
        closed = self.store.decide(request_id, decider.id, APPROVED)
        if closed is None:
            return "team_request_gone"
        self._note(
            request,
            decider,
            f"Anfrage auf {TERM.one} genehmigen",
            f"{closed.username}: {closed.team}",
        )
        self._assign(request, decider, closed)
        return "team_approved"

    def reject(self, request: Request, decider: User, request_id: int, reason: str) -> str:
        self.sweep()
        closed = self.store.decide(request_id, decider.id, REJECTED, reason=reason)
        if closed is None:
            return "team_request_gone"
        target = f"{closed.username}: {closed.team}"
        if closed.reason:
            target += f"; Grund: {closed.reason}"
        self._note(request, decider, f"Anfrage auf {TERM.one} ablehnen", target)
        return "team_rejected"

    def _assign(self, request: Request, decider: User, closed: TeamRequest) -> None:
        """Wirkung der Genehmigung: zuordnen und Standard-Berechtigungen eintragen. Ob die
        Person damit eingeschränkt ist, folgt aus den Schaltern ihrer Sachgebiete
        (``teamrestrictions.py``). Hat sie inzwischen von einem Admin Sachgebiete bekommen,
        kommt das genehmigte dazu."""
        repository = self._ctx.repository
        row = next((r for r in repository.user_rows() if r.username == closed.username), None)
        if row is None:
            return
        before = row.member_teams
        if closed.team.casefold() in {team.casefold() for team in before}:
            return
        repository.set_teams(row.username, (*before, closed.team), leads=row.lead_teams)
        # Wie Verwaltung → Benutzer beim Zuordnen (admin_users.py): nur anheben.
        raised = self._defaults.apply(row.username, [closed.team])
        if raised:
            self._note(
                request,
                decider,
                f"Standard-Berechtigungen des {TERM.genitive} eintragen",
                f"{row.username}: {teamdefaults.describe(raised)}",
            )

    def _note(self, request: Request, actor: User, action: str, target: str) -> None:
        audit_note(request, self._ctx.audit, actor.username, action, target=target[:200])


def install(app: FastAPI, ctx: PortalContext) -> TeamRequestPages:
    """Hängt die Routen ein und liefert, was Leiste und Meldung brauchen."""
    pages = TeamRequestPages(ctx)
    router = APIRouter()
    current_session = ctx.current_session

    def number(form: dict[str, str]) -> int:
        raw = form.get("id", "")
        return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else 0

    @router.get(PAGE, response_class=HTMLResponse)
    def requests_page(request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return ctx.login_redirect(PAGE)
        pages.sweep()
        return ctx.render(
            request,
            "account_requests.html",
            session,
            active="requests",
            requests=pages.store.decidable(session.user.id),
            max_reason=MAX_REASON,
        )

    async def own(request: Request) -> tuple[Session | None, dict[str, str]]:
        session = await run_in_threadpool(current_session, request)
        if session is None:
            return None, {}
        return session, await ctx.read_form(request, session.csrf_token)

    @router.post(PAGE + "/genehmigen", response_class=HTMLResponse)
    async def requests_approve(request: Request) -> Response:
        session, form = await own(request)
        if session is None:
            return ctx.login_redirect(PAGE)
        key = await run_in_threadpool(pages.approve, request, session.user, number(form))
        return ctx.redirect(f"{PAGE}?msg={key}")

    @router.post(PAGE + "/ablehnen", response_class=HTMLResponse)
    async def requests_reject(request: Request) -> Response:
        session, form = await own(request)
        if session is None:
            return ctx.login_redirect(PAGE)
        key = await run_in_threadpool(
            pages.reject, request, session.user, number(form), form.get("reason", "")
        )
        return ctx.redirect(f"{PAGE}?msg={key}")

    @router.post(REQUEST_PATH, response_class=HTMLResponse)
    async def team_request(request: Request) -> Response:
        session, form = await own(request)
        if session is None:
            return ctx.login_redirect("/account")
        key = await run_in_threadpool(pages.submit, request, session.user, form.get("team", ""))
        return ctx.redirect(ACCOUNT_TAB.format(key))

    @router.post(WITHDRAW_PATH, response_class=HTMLResponse)
    async def team_withdraw(request: Request) -> Response:
        session, _ = await own(request)
        if session is None:
            return ctx.login_redirect("/account")
        key = await run_in_threadpool(pages.withdraw, request, session.user)
        return ctx.redirect(ACCOUNT_TAB.format(key))

    app.include_router(router)
    return pages

"""Abschnitt „Berichte“ unter Benachrichtigungen (``report_abo``).

Eigenes Modul, damit ``web.py`` (heute ``web/subscriptions.py``) unter der Grenze für
Oberflächenmodule bleibt. Die Seite selbst baut ``owner.py`` (``OwnerPages.overview``); hier
stehen, was sie dafür braucht, und die Formulare.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import REPORTS_APP, Settings
from ...db import utc_now
from ...fielderrors import FormError
from ...reports.kinds import KINDS, SUMMARY, Kind
from ...repository import Session
from ...team_term import TERM
from ..pages import Owner, path_id
from ..report_abo import CADENCE_TITLES, CADENCE_WEEK, AboError, ReportAbo, ReportAboRunner
from .common import recorded
from .context import NotificationsContext

Note = Callable[[Request, Session, Owner, str, str], None]
Build = Callable[[Request, Session, Owner, dict[str, str], list[str]], Response]


@dataclass(frozen=True)
class ReportAboPages:
    settings: Settings
    runner: ReportAboRunner
    known_teams: Callable[[], list[str]]
    redirect: Callable[[str], Response]

    @classmethod
    def of(cls, ctx: NotificationsContext, runner: ReportAboRunner) -> ReportAboPages:
        def known() -> list[str]:
            return list(ctx.suggestion_store.for_forms().get("team", []))

        return cls(ctx.settings, runner, known, ctx.redirect)

    def go(self, owner: Owner, msg: str) -> Response:
        return self.redirect(f"{owner.base}?msg={msg}#berichte")

    def shown(self, owner: Owner) -> bool:
        return (
            self.settings.is_enabled(REPORTS_APP)
            and not owner.is_target
            and owner.recipient is not None
            and owner.recipient.can_see(REPORTS_APP)
        )

    def teams(self, owner: Owner) -> list[str]:
        """Wählbare Sachgebiete: die eines Eingeschränkten, sonst die bekannten."""
        found = self.runner.owner(owner.user_id)  # type: ignore[arg-type]
        if found is not None and found.teams is not None:
            return list(found.teams)
        return self.known_teams()

    def kinds(self, owner: Owner) -> list[Kind]:
        """Die Berichte, die der Besitzer öffnen darf."""
        found = self.runner.owner(owner.user_id)  # type: ignore[arg-type]
        allowed = found.allowed if found is not None else {}
        return [kind for kind in KINDS.values() if not kind.app or kind.app in allowed]

    def context(self, owner: Owner, report: dict[str, Any]) -> dict[str, Any]:
        """``report``: nach einem Fehler ``values`` und ``error`` des Formulars."""
        shown = self.shown(owner)
        return {
            "report_abos": self.runner.abos.for_user(owner.user_id) if shown else None,  # type: ignore[arg-type]
            "report_teams": self.teams(owner) if shown else [],
            "report_kinds": self.kinds(owner) if shown else [],
            "report_schedule": self.runner.schedule_text(),
            "cadence_titles": CADENCE_TITLES,
            "report_values": report.get("values") or {"cadence": CADENCE_WEEK, "report": SUMMARY},
            "report_error": report.get("error"),
        }

    def load(self, owner: Owner, request: Request) -> ReportAbo:
        if not self.shown(owner):
            raise StarletteHTTPException(status_code=404)
        number = path_id(request.path_params.get("aid"))
        found = self.runner.abos.get_for(owner.user_id, number) if number else None  # type: ignore[arg-type]
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return found

    def routes(self, note: Note, overview: Callable[..., Response]) -> list[tuple[str, Build]]:
        abos = self.runner.abos
        go = self.go

        def new(
            request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
        ) -> Response:
            if not self.shown(owner):
                raise StarletteHTTPException(status_code=404)
            team = " ".join(fields.get("team", "").split())
            cadence = fields.get("cadence", "")
            report = fields.get("report") or SUMMARY
            try:
                if report not in {kind.key for kind in self.kinds(owner)}:
                    raise AboError("report", "Bitte einen Bericht aus der Liste wählen.")
                if team and team not in self.teams(owner):
                    raise AboError("team", f"Bitte ein {TERM.one} aus der Liste wählen.")
                abos.add(
                    owner.user_id,  # type: ignore[arg-type]
                    path_id(fields.get("receiver", "")) or 0,
                    cadence,
                    team,
                    utc_now(),
                    report,
                )
            except AboError as exc:
                values = {
                    "report": report,
                    "cadence": cadence,
                    "team": team,
                    "receiver": fields.get("receiver", ""),
                }
                return overview(
                    request,
                    session,
                    owner,
                    report={
                        "values": values,
                        "error": FormError.one(f"report_{exc.field}", str(exc)),
                    },
                    status_code=400,
                )
            what = f"{KINDS[report].title}, {CADENCE_TITLES[cadence]}"
            what += f", {TERM.one} {team}" if team else ""
            note(request, session, owner, "Bericht abonnieren", what)
            return go(owner, "notif_report_added")

        def delete(
            request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
        ) -> Response:
            found = self.load(owner, request)
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, owner, "Bericht abbestellen", found.label):
                abos.delete(owner.user_id, found.id)  # type: ignore[arg-type]
            return go(owner, "notif_report_deleted")

        def enabled(
            request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
        ) -> Response:
            found = self.load(owner, request)
            abos.set_enabled(owner.user_id, found.id, not found.enabled)  # type: ignore[arg-type]
            what = "einschalten" if not found.enabled else "ausschalten"
            note(request, session, owner, f"Abo eines Berichts {what}", found.label)
            return go(owner, "notif_report_on" if not found.enabled else "notif_report_off")

        def send(
            request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
        ) -> Response:
            found = self.load(owner, request)
            ok, _result = self.runner.send_now(found)
            note(request, session, owner, "Bericht jetzt senden", found.label)
            return go(owner, "notif_report_sent" if ok else "notif_report_failed")

        return [
            ("/reports/new", new),
            ("/reports/{aid}/delete", delete),
            ("/reports/{aid}/enabled", enabled),
            ("/reports/{aid}/send", send),
        ]

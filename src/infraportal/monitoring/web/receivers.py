"""Monitoring: Ziele der Benachrichtigung ansehen, anlegen, ändern, löschen und testen.

Adresse und Token eines Ziels zeigt die Oberfläche nie an; ein erneut gezeigtes Formular bekommt
sie nicht zurück.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import edits, fielderrors
from ...notifications.routing import Personal
from ...repository import Session
from ...ui.kit import SessionDep, posted, recorded, require_write
from ..alertmanager import BundleError
from ..receivers import (
    KIND_EMAIL,
    KIND_TITLES,
    SEVERITY_TITLES,
    SEVERITY_WARNING,
    Receiver,
    ReceiverError,
    ReceiverInput,
)
from ..texts import FIELD_TITLES
from .context import MonitoringContext
from .silences import may_broad, require_broad

# Name wie vor der Aufteilung (bis dahin stand dies in web.py), damit Filter im Log weiter greifen.
logger = logging.getLogger("infraportal.monitoring.web")


def form_titles() -> edits.Fields:
    """Die geprüften Felder; Adresse und Token sind Secrets und fehlen deshalb."""
    onoff = {"1": "an", "": "aus"}
    return {
        "name": FIELD_TITLES["name"],
        "kind": edits.Field(FIELD_TITLES["kind"], KIND_TITLES),
        "address": FIELD_TITLES["address"],
        "min_severity": edits.Field(FIELD_TITLES["min_severity"], SEVERITY_TITLES),
        "watchdog": edits.Field("Lebenszeichen", onoff),
        "enabled": edits.Field("Aktiv", onoff),
    }


def create_router(ctx: MonitoringContext) -> APIRouter:
    """Die Seiten der Ziele; feste Pfade vor ``/receivers/{receiver_id}``."""
    router = APIRouter()
    settings, client, receivers, service = ctx.settings, ctx.client, ctx.receivers, ctx.service
    render, redirect, note, require_bundle = ctx.render, ctx.redirect, ctx.note, ctx.require_bundle

    @router.get("/receivers", response_class=HTMLResponse)
    def receivers_page(request: Request, session: SessionDep) -> Response:
        return render(
            request,
            "receivers.html",
            session,
            receivers=receivers.list(),
            can_change=may_broad(request),
            problems=service.state.problems,
            # Seit 3.44.0: Ziele mit Abonnements bekommen nur noch, was diese treffen. Seit
            # 3.72.0 dieselbe Regel wie im Alertmanager: nur eingeschaltete Abonnements „sofort“
            # eines Bereichs mit Alarmen (bis dahin zählte hier jedes eingeschaltete).
            subscribed=Personal(
                subscriptions=service.subscriptions.everything()
            ).monitor_receivers_with_subscriptions(),
        )

    def receiver_form(
        request: Request,
        session: Session,
        *,
        receiver: Receiver | None,
        values: dict[str, str],
        error: object = None,
        reenter: bool = False,
        status_code: int = 200,
    ) -> Response:
        """``reenter``: Adresse oder Token waren eingegeben und müssen es noch einmal werden."""
        return render(
            request,
            "receiver_form.html",
            session,
            receiver=receiver,
            values=values,
            error=error,
            reenter=reenter,
            titles=FIELD_TITLES,
            smtp=settings.certificates.smtp is not None,
            status_code=status_code,
        )

    def receiver_input(fields: dict[str, str]) -> ReceiverInput:
        return ReceiverInput(
            name=fields["name"],
            kind=fields["kind"],
            address=fields["address"],
            url=fields["url"],
            token=fields["token"],
            min_severity=fields["min_severity"] or SEVERITY_WARNING,
            watchdog=fields["watchdog"] == "1",
            enabled=fields["enabled"] == "1",
        )

    receiver_fields = (
        "name",
        "kind",
        "address",
        "url",
        "token",
        "min_severity",
        "watchdog",
        "enabled",
        "drop_token",
        edits.SEEN,
    )

    def _safe(fields: dict[str, str]) -> dict[str, str]:
        """Werte für das erneut gezeigte Formular: Secrets nie zurück in die Seite."""
        return {k: ("" if k in ("url", "token") else v) for k, v in fields.items()}

    def _entered(fields: dict[str, str]) -> bool:
        return any(fields[name].strip() for name in ("url", "token", "drop_token"))

    def _values(receiver: Receiver) -> dict[str, str]:
        return {
            "name": receiver.name,
            "kind": receiver.kind,
            "address": receiver.address,
            "min_severity": receiver.min_severity,
            "watchdog": "1" if receiver.watchdog else "",
            "enabled": "1" if receiver.enabled else "",
        }

    def load_receiver(receiver_id: int) -> Receiver:
        receiver = receivers.get(receiver_id)
        if receiver is None:
            raise StarletteHTTPException(status_code=404)
        return receiver

    def after_change() -> None:
        try:
            service.sync()
        except Exception:
            logger.exception("Abgleich nach Änderung eines Ziels fehlgeschlagen")

    @router.get("/receivers/new", response_class=HTMLResponse)
    def receiver_new_form(request: Request, session: SessionDep) -> Response:
        require_write(request)
        require_broad(may_broad(request))
        values = {
            "name": "",
            "kind": KIND_EMAIL,
            "address": "",
            "min_severity": SEVERITY_WARNING,
            "watchdog": "",
            "enabled": "1",
        }
        return receiver_form(request, session, receiver=None, values=values)

    @router.post("/receivers/new", response_class=HTMLResponse)
    async def receiver_new(request: Request, session: SessionDep) -> Response:
        require_write(request)
        require_broad(may_broad(request))
        fields = await posted(request, session, *receiver_fields, max_fields=12)

        def handle() -> Response:
            try:
                receiver_id = receivers.add(receiver_input(fields))
            except ReceiverError as exc:
                return receiver_form(
                    request,
                    session,
                    receiver=None,
                    values=_safe(fields),
                    reenter=_entered(fields),
                    error=fielderrors.FormError.one(exc.field, str(exc)),
                    status_code=400,
                )
            note(request, session, "Ziel des Monitorings anlegen", " ".join(fields["name"].split()))
            after_change()
            return redirect(f"/receivers/{receiver_id}", "added")

        return await run_in_threadpool(handle)

    @router.get("/receivers/{receiver_id}", response_class=HTMLResponse)
    def receiver_edit_form(request: Request, receiver_id: int, session: SessionDep) -> Response:
        require_write(request)
        require_broad(may_broad(request))
        receiver = load_receiver(receiver_id)
        values = edits.marked(_values(receiver))
        return receiver_form(request, session, receiver=receiver, values=values)

    @router.post("/receivers/{receiver_id}", response_class=HTMLResponse)
    async def receiver_edit(request: Request, receiver_id: int, session: SessionDep) -> Response:
        require_write(request)
        require_broad(may_broad(request))
        fields = await posted(request, session, *receiver_fields, max_fields=12)

        def handle() -> Response:
            receiver = load_receiver(receiver_id)
            try:
                forget = bool(fields["drop_token"])  # Ankreuzfeld: "1" oder leer
                with edits.guard(
                    ctx.database,
                    f"monitoring/receivers/{receiver_id}",
                    lambda: _values(load_receiver(receiver_id)),
                    fields,
                    form_titles(),
                    session,
                ):
                    receivers.update(receiver_id, receiver_input(fields), drop_token=forget)
            except edits.EditConflictError as exc:
                return receiver_form(
                    request,
                    session,
                    receiver=load_receiver(receiver_id),
                    values=_safe(exc.values),
                    error=exc,
                    reenter=_entered(fields),
                    status_code=exc.status_code,
                )
            except ReceiverError as exc:
                return receiver_form(
                    request,
                    session,
                    receiver=receiver,
                    values=_safe(fields),
                    reenter=_entered(fields),
                    error=fielderrors.FormError.one(exc.field, str(exc)),
                    status_code=400,
                )
            note(request, session, "Ziel des Monitorings ändern", receiver.name)
            after_change()
            return redirect(f"/receivers/{receiver_id}", "saved")

        return await run_in_threadpool(handle)

    @router.post("/receivers/{receiver_id}/delete", response_class=HTMLResponse)
    async def receiver_delete(request: Request, receiver_id: int, session: SessionDep) -> Response:
        require_write(request)
        require_broad(may_broad(request))
        fields = await posted(request, session, "confirm")

        def handle() -> Response:
            receiver = load_receiver(receiver_id)
            if fields["confirm"] != "1":
                return redirect(f"/receivers/{receiver_id}", "confirm_delete")
            action = "Ziel des Monitorings löschen"
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, action, receiver.name) as entry:
                receivers.delete(receiver_id)
            if entry.written:
                # Die Zeile, die sonst note schreibt.
                logger.info("%s: %s von %s", action, receiver.name, session.user.username)
            after_change()
            return redirect("/receivers", "deleted")

        return await run_in_threadpool(handle)

    @router.post("/receivers/{receiver_id}/test", response_class=HTMLResponse)
    async def receiver_test(request: Request, receiver_id: int, session: SessionDep) -> Response:
        require_write(request)
        require_broad(may_broad(request))
        await posted(request, session)
        require_bundle()

        def handle() -> Response:
            receiver = load_receiver(receiver_id)
            if not receiver.enabled:
                return redirect(f"/receivers/{receiver_id}", "test_disabled")
            state = service.sync()
            # Ohne eigene Route im Alertmanager ginge der Test an "keiner" und verschwände.
            if state.errors or any(receiver.name in p for p in state.problems):
                return redirect(f"/receivers/{receiver_id}", "test_failed")
            try:
                client.send_test(receiver.id, receiver.name, session.user.label)
            except BundleError:
                return redirect(f"/receivers/{receiver_id}", "test_failed")
            note(request, session, "Testnachricht senden", receiver.name)
            return redirect(f"/receivers/{receiver_id}", "test_sent")

        return await run_in_threadpool(handle)

    return router

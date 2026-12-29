"""Eigene Ziele eines Benutzers (seit 3.44.0): anlegen, ändern, löschen, Standard, Testnachricht.

Die Routen trägt ``subscriptions.py`` ein, für das eigene Konto und für einen Benutzer in der
Verwaltung; ein Ziel der Verwaltung hat keine eigenen Ziele.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...fielderrors import FormError
from ...monitoring.alertmanager import AlertmanagerClient, BundleError
from ...monitoring.receivers import ReceiverError
from ...repository import Session
from ..pages import Owner, path_id, receiver_input, safe_back, safe_receiver_values
from ..routing import test_receiver_id
from .owner import OwnerPages


def add_receiver(
    pages: OwnerPages, request: Request, session: Session, owner: Owner, fields: dict[str, str]
) -> int:
    """Legt ein eigenes Ziel an, hält es im Änderungsprotokoll fest und gleicht den Alertmanager
    ab; liefert seine Nummer. ``ReceiverError`` bei ungültiger Eingabe, dann ist nichts
    angelegt. Der eine Weg für Mein Konto → Benachrichtigungen und für den Einrichtungs-Dialog
    (seit 4.10.0)."""
    number = pages.user_receivers.add_for(owner.user_id, receiver_input(fields))  # type: ignore[arg-type]
    pages.note(request, session, owner, "Ziel anlegen", " ".join(fields.get("name", "").split()))
    pages.after_change()
    return number


class ReceiverPages:
    """Formulare der eigenen Ziele; ``pages`` liefert Besitzer, Protokoll und Abgleich."""

    def __init__(self, pages: OwnerPages) -> None:
        self.pages = pages
        self.client = AlertmanagerClient(pages.settings.monitoring.alertmanager_url)

    def new(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        try:
            add_receiver(pages, request, session, owner, fields)
        except ReceiverError as exc:
            return pages.overview(
                request,
                session,
                owner,
                values=safe_receiver_values(fields),
                error=FormError.one(exc.field, str(exc)),
                status_code=400,
            )
        # Aus dem Hinweis einer Anwendung: zurück dorthin, wo die Auswahl schon aufgeklappt wartet.
        if next_page := safe_back(fields.get("next", ""), ""):
            return pages.ctx.redirect(next_page)
        return pages.go(owner, "notif_receiver_added", tab="ziele")

    def load(self, owner: Owner, request: Request):
        number = path_id(request.path_params.get("rid"))
        found = self.pages.user_receivers.get_for(owner.user_id, number) if number else None  # type: ignore[arg-type]
        if found is None:
            raise StarletteHTTPException(status_code=404)
        return found

    def show(self, request: Request, session: Session, owner: Owner) -> Response:
        found = self.load(owner, request)
        values = {
            "name": found.name,
            "kind": found.kind,
            "address": found.address,
            "enabled": "1" if found.enabled else "",
        }
        return self.pages.ctx.render(
            request,
            "notification_receiver.html",
            session,
            receiver=found,
            values=values,
            error=None,
            **self.pages.common(owner),
        )

    def save(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        found = self.load(owner, request)
        try:
            pages.user_receivers.update_for(
                owner.user_id,  # type: ignore[arg-type]
                found.id,
                receiver_input(fields),
                drop_token=bool(fields.get("drop_token")),
            )
        except ReceiverError as exc:
            return pages.ctx.render(
                request,
                "notification_receiver.html",
                session,
                receiver=found,
                values=safe_receiver_values(fields),
                error=FormError.one(exc.field, str(exc)),
                status_code=400,
                **pages.common(owner),
            )
        pages.note(request, session, owner, "Ziel ändern", found.name)
        pages.after_change()
        return pages.go(owner, "notif_receiver_saved", tab="ziele")

    def delete(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        found = self.load(owner, request)
        if fields.get("confirm") != "1":
            return pages.go(owner, "notif_confirm_delete", f"/receivers/{found.id}")
        # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
        with pages.recorded(request, session, owner, "Ziel löschen", found.name):
            pages.user_receivers.delete_for(owner.user_id, found.id)  # type: ignore[arg-type]
        pages.after_change()
        return pages.go(owner, "notif_receiver_deleted", tab="ziele")

    def default(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        found = self.load(owner, request)
        pages.user_receivers.set_default(owner.user_id, found.id)  # type: ignore[arg-type]
        pages.note(request, session, owner, "Standardziel wählen", found.name)
        return pages.go(owner, "notif_default_set", tab="ziele")

    def test(
        self, request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        pages = self.pages
        found = self.load(owner, request)
        if not pages.settings.monitoring.enabled:
            return pages.go(owner, "notif_bundle_off")
        if not found.enabled:
            return pages.go(owner, "notif_test_disabled")
        state = pages.service.sync()
        if state.errors or any(found.name in p for p in state.problems):
            return pages.go(owner, "notif_test_failed")
        try:
            self.client.send_test(test_receiver_id(found), found.name, session.user.label)
        except BundleError:
            return pages.go(owner, "notif_test_failed")
        pages.note(request, session, owner, "Testnachricht senden", found.name)
        return pages.go(owner, "notif_test_sent")

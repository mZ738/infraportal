"""Glocke am Eintrag (seit 3.44.0): einen Eintrag mit einem Klick abonnieren oder abmelden.

Seit 3.68.0 ein eigenes Modul, damit ``web.py`` (heute ``web/subscriptions.py``) unter der
Grenze für Oberflächenmodule bleibt.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ...config import Settings
from ...repository import Session
from ..areas import AREAS
from ..pages import Owner, safe_back
from ..store import SubscriptionError, SubscriptionInput, SubscriptionStore, UserReceiverStore
from .common import recorded

Note = Callable[[Request, Session, Owner, str, str], None]
Build = Callable[[Request, Session, Owner, dict[str, str], list[str]], Response]


def bell_toggle(
    settings: Settings,
    subscriptions: SubscriptionStore,
    user_receivers: UserReceiverStore,
    *,
    home: str,
    note: Note,
    after_change: Callable[[], None],
    redirect: Callable[[str], Response],
) -> Build:
    """Formular der Glocke; ``home`` ist die eigene Seite der Benachrichtigungen."""

    def toggle(
        request: Request, session: Session, owner: Owner, fields: dict[str, str], _: list[str]
    ) -> Response:
        back = safe_back(fields.get("back", ""), home)
        area = AREAS.get(fields.get("area", ""))
        kind = fields.get("kind", "")
        key = fields.get("key", "")
        if (
            area is None
            or area.selection(kind) is None
            or not key
            or area not in owner.areas(settings)
        ):
            raise StarletteHTTPException(status_code=404)
        user_id: int = owner.user_id  # type: ignore[assignment]
        existing = subscriptions.single(user_id, area.key, kind, key)
        if existing is not None:
            # Seit 3.71.0: der Eintrag in der Transaktion der Löschung.
            with recorded(note, request, session, owner, "abmelden", f"{area.title}: {kind} {key}"):
                subscriptions.delete(existing.id)
            after_change()
            return redirect(back)
        if any(item.covers(area.key, kind, key) for item in subscriptions.for_user(user_id)):
            return redirect(back)
        default = user_receivers.default_for(user_id)
        if default is None:
            return redirect(f"{home}?msg=notif_need_receiver#ziel-neu")
        try:
            subscriptions.add(
                SubscriptionInput(area=area.key, objects=((kind, key),)),
                created_by=session.user.username,
                user_id=user_id,
                user_receiver_id=default.id,
            )
        except SubscriptionError:
            raise StarletteHTTPException(status_code=404) from None
        note(request, session, owner, "abonnieren", f"{area.title}: {kind} {key}")
        after_change()
        return redirect(back)

    return toggle

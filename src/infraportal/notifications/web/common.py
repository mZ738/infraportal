"""Konstanten der Seiten je Besitzer (``owner.py``, ``receivers.py``, ``subscriptions.py``)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager

from fastapi import Request
from fastapi.responses import Response

from ...audit import Pending
from ...repository import Session
from ...ui import kit
from ..pages import Owner

SELF = "/account/notifications"
USER = "/admin/notifications/users/{user_id}"
TARGET = "/admin/notifications/targets/{receiver_id}"
MAX_FORM_FIELDS = 260
"""Formular eines Abonnements: bis zu 200 Einträge plus die übrigen Felder."""

Handler = Callable[[Request], Awaitable[Response]]
OwnerNote = Callable[[Request, Session, Owner, str, str], None]
"""``OwnerPages.note``: Eintrag im Änderungsprotokoll für einen Besitzer."""


def entry_texts(session: Session, owner: Owner, action: str, target: str) -> tuple[str, str]:
    """Aktion und Ziel, wie sie im Änderungsprotokoll stehen: „Benachrichtigung: …“, und für
    einen anderen Besitzer „(für …)“ am Ziel."""
    if owner.user_id != session.user.id:
        target = f"{target} (für {owner.username})"
    return f"Benachrichtigung: {action}", target


def recorded(
    note: OwnerNote, request: Request, session: Session, owner: Owner, action: str, target: str
) -> AbstractContextManager[Pending]:
    """Seit 3.71.0: ``ui.kit.recorded`` für die Seiten eines Besitzers.

    Der Eintrag steht in der Transaktion der Aktion im Block, mit den fertigen Texten aus
    ``entry_texts``. Schreibt der Block nichts, schreibt ``note`` ihn wie bisher danach."""
    full_action, full_target = entry_texts(session, owner, action, target)

    def fallback(request: Request, session: Session, _action: str, _target: str) -> None:
        note(request, session, owner, action, target)

    return kit.recorded(fallback, request, session, full_action, full_target)

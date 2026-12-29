"""Benachrichtigungen in der Leiste und auf den Startseiten der Anwendungen: Stand der Glocken
und der Hinweis „Du bekommst zu … keine Benachrichtigungen“ (``notifications/quickchoice.py``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI

from ..config import Settings
from ..db import Database
from ..notifications.quickchoice import HiddenHints, Hint, hint
from ..notifications.reception import Reception
from ..notifications.store import Recipient, SubscriptionStore
from ..repository import Session

HOME = "/account/notifications"


def create(
    settings: Settings, database: Database, monitoring_app: FastAPI | None
) -> Callable[[Session, str | None], dict[str, Any]]:
    """Felder von ``scope.PortalNav``; leer ohne die Anwendung Monitoring."""
    subscriptions = SubscriptionStore(database)
    hidden = HiddenHints(database)

    def hint_for(session: Session, app_id: str) -> Callable[[str], Hint | None]:
        """Erst die Vorlage der Startseite ruft das auf; andere Seiten fragen nichts ab."""
        user = session.user

        def build(state: str) -> Hint | None:
            if monitoring_app is None:
                return None
            recipient = Recipient(
                user.username,
                user.is_admin,
                False,
                frozenset(app.id for app in settings.apps if user.can_use(app.id)),
            )
            service = monitoring_app.state.service
            reception = Reception(service, database, settings, user.id, recipient)
            return hint(reception, hidden, app_id, state)

        return build

    def fields(session: Session, app_id: str | None) -> dict[str, Any]:
        """Glocken der Seite: eine Abfrage je Anfrage."""
        if monitoring_app is None:
            return {}
        items = [s for s in subscriptions.for_user(session.user.id) if s.enabled]
        plain = [s for s in items if not s.tenants and not s.team]
        single = {
            f"{s.area}:{s.objects[0][0]}:{s.objects[0][1]}" for s in plain if len(s.objects) == 1
        }
        covered = {
            f"{s.area}:{kind}:{key}" for s in plain if len(s.objects) > 1 for kind, key in s.objects
        }
        return {
            "notifications": HOME,
            "subscription_count": len(items),
            "bells": frozenset(single),
            "bell_covered": frozenset(covered - single),
            "bell_areas": frozenset(s.area for s in plain if not s.objects),
            "notification_hint": hint_for(session, app_id) if app_id else None,
        }

    return fields

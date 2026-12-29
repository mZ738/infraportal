"""Was bei einer Person ankommt: Ziele, wirksame Abonnements und Alarme eigener Server.

Grundlage für den Hinweis auf der Startseite einer Anwendung (``quickchoice.py``) und für den
Reiter „Was bekomme ich?“ (``overview.py``). Beide sollen dasselbe sagen wie das Routing im
Alertmanager (``routing.py``) und der Versand des Portals; deshalb steht hier an einer Stelle, wann
ein Abonnement wirkt. Jede Angabe wird erst gelesen, wenn sie jemand braucht: Der Hinweis fragt
bei jedem Aufruf einer Startseite.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import cached_property
from typing import Protocol

from ..config import AUTOMIC_APP, CERTIFICATES_APP, SYSTEMS_APP, Settings
from ..db import Database
from ..monitoring.rules import RuleInputs
from ..team_term import TERM
from ..teamrestrictions import restricted_sql
from . import owner_levels
from .areas import AREAS, Area
from .preview import previews
from .store import (
    Recipient,
    Subscription,
    SubscriptionStore,
    UserReceiver,
    UserReceiverStore,
    allowed,
)

SERVER_APPS = (SYSTEMS_APP, CERTIFICATES_APP, AUTOMIC_APP)
"""Anwendungen, deren Alarme das Label ``server_id`` tragen können: Sie erreichen auch ohne
Abonnement, wer für den Server verantwortlich ist (``routing.owner_routes``)."""


class Sources(Protocol):
    """Was der Dienst des Monitorings dafür mitbringt (``MonitoringService``)."""

    user_receivers: UserReceiverStore
    subscriptions: SubscriptionStore

    def rule_inputs(self) -> RuleInputs: ...

    def servers_of(self, user_id: int) -> int: ...


class Reception:
    """Eine Person und was bei ihr ankommt; gilt für eine Anfrage."""

    def __init__(
        self,
        service: Sources,
        database: Database,
        settings: Settings,
        user_id: int,
        recipient: Recipient,
    ) -> None:
        self._service = service
        self._db = database
        self.settings = settings
        self.user_id = user_id
        self.recipient = recipient

    # -- Ziele --------------------------------------------------------------------------------

    @cached_property
    def receivers(self) -> list[UserReceiver]:
        return self._service.user_receivers.for_user(self.user_id)

    @property
    def default(self) -> UserReceiver | None:
        """Das Standardziel, ob an oder aus."""
        return next((r for r in self.receivers if r.is_default), None)

    @property
    def target(self) -> UserReceiver | None:
        """Das Standardziel, wenn es zustellt: Dorthin geht alles ohne Abonnement."""
        found = self.default
        return found if found is not None and found.enabled else None

    @property
    def usable(self) -> UserReceiver | None:
        """Ziel für ein neues Abonnement: das Standardziel, sonst das erste eingeschaltete."""
        return self.target or next((r for r in self.receivers if r.enabled), None)

    # -- Abonnements --------------------------------------------------------------------------

    @cached_property
    def subscriptions(self) -> list[Subscription]:
        return self._service.subscriptions.for_user(self.user_id)

    def of(self, areas: Iterable[Area]) -> list[Subscription]:
        keys = {area.key for area in areas}
        return [s for s in self.subscriptions if s.area in keys]

    def obstacle(self, item: Subscription) -> str:
        """Warum ein Abonnement nichts liefert, als Satz; leer, wenn es wirkt."""
        if not item.enabled:
            return "Das Abonnement ist ausgeschaltet."
        if not allowed(item, {self.user_id: self.recipient}):
            return "Für das Abonnement fehlt die Berechtigung."
        receiver = next((r for r in self.receivers if r.id == item.user_receiver_id), None)
        if receiver is None or not receiver.enabled:
            return f"Das Ziel „{item.receiver_name}“ ist ausgeschaltet."
        if (
            item.team
            and item.owner_teams is not None
            and item.team.casefold() not in {t.casefold() for t in item.owner_teams}
        ):
            return f"„{item.team}“ gehört nicht (mehr) zu den eigenen {TERM.dative}."
        area = AREAS[item.area]
        if not area.event and not self.settings.monitoring.enabled:
            return "Prometheus und Alertmanager sind nicht eingerichtet."
        return ""

    def effective(self, areas: Iterable[Area]) -> list[Subscription]:
        return [s for s in self.of(areas) if not self.obstacle(s)]

    # -- Bereiche -----------------------------------------------------------------------------

    def areas(self, app_id: str) -> list[Area]:
        """Bereiche der Anwendung, die die Person abonnieren darf."""
        if not self.settings.is_enabled(app_id) or not self.recipient.can_see(app_id):
            return []
        return [area for area in AREAS.values() if area.app == app_id]

    @cached_property
    def reporting(self) -> frozenset[str]:
        """Bereiche, die in dieser Installation etwas melden: Ein Ereignis stellt das Portal
        selbst zu, ein Alarm braucht eine Regel und das eingerichtete Monitoring."""
        found = {area.key for area in AREAS.values() if area.event}
        if self.settings.monitoring.enabled:
            found |= {key for key, rows in previews(self._service.rule_inputs()).items() if rows}
        return frozenset(found)

    # -- Verantwortlich für Server --------------------------------------------------------------

    @cached_property
    def level(self) -> str:
        return owner_levels.level(self._db, self.user_id)

    @cached_property
    def servers(self) -> int:
        """Server, deren Alarme der Person zustehen (Person oder Vertretung, darf sie sehen,
        Stufe nicht „keine“); 0 ohne eingerichtetes Monitoring."""
        if not (
            self.settings.monitoring.enabled
            and self.settings.is_enabled(SYSTEMS_APP)
            and self.recipient.can_see(SYSTEMS_APP)
        ):
            return 0
        return self._service.servers_of(self.user_id)

    # -- Teams --------------------------------------------------------------------------------

    @cached_property
    def _membership(self) -> tuple[tuple[str, ...], bool]:
        with self._db.connect() as conn:
            row = conn.execute(
                f"SELECT {restricted_sql('u')} AS restricted FROM users u WHERE u.id = ?",  # noqa: S608 - fester Ausdruck
                (self.user_id,),
            ).fetchone()
            teams = conn.execute(
                "SELECT team FROM user_teams WHERE user_id = ? ORDER BY team COLLATE NOCASE",
                (self.user_id,),
            ).fetchall()
        return tuple(r["team"] for r in teams), bool(row and row["restricted"])

    @property
    def teams(self) -> tuple[str, ...]:
        return self._membership[0]

    @property
    def restricted(self) -> bool:
        """Auf die eigenen Teams eingeschränkt: Abonnements liefern nur deren Einträge."""
        return self._membership[1]

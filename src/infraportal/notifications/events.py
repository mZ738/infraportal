"""Ereignisse, die das Portal selbst zustellt (seit 3.72.0).

Ein Bereich mit ``Area.event`` hat keinen Alarm in Prometheus: Tritt das Ereignis ein, geht die
Nachricht sofort an jedes Ziel, das den Bereich abonniert hat. Erstes Ereignis ist „neuer
kritischer Fund“ der Anwendung Schwachstellen (docs/benachrichtigungen.md).

Wer etwas bekommt, entscheidet dieselbe Prüfung wie bei den Alarmen (``routing.matches``,
``store.allowed``): Abonnement eingeschaltet, Besitzer darf die Anwendung sehen, Sachgebiet des
Abonnements und die Einschränkung des Besitzers passen. Ein Ereignis ohne Sachgebiet trifft nur
Abonnements ohne Filter von Besitzern ohne Einschränkung.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from ..config import Settings
from ..monitoring.receivers import Receiver, ReceiverStore
from .areas import AREAS
from .delivery import DeliveryError
from .digest import Secrets, Sender, send_digest
from .routing import LabelValue, matches, user_receiver_name
from .store import MODE_NOW, Subscription, SubscriptionStore, UserReceiverStore, allowed
from .weekly import Digest

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Event:
    """Eine Nachricht zu einem Ereignis eines Bereichs."""

    area: str
    team: str
    """Sachgebiet, das das Ereignis betrifft; leer = keins."""
    key: str
    """Tag (JJJJ-MM-TT), für die Nachricht an einen Webhook."""
    digest: Digest


@dataclass(frozen=True)
class _Target:
    key: str
    owner: str
    receiver: Receiver
    secrets: Secrets
    subscriptions: tuple[Subscription, ...]


class EventNotifier:
    """Stellt Ereignisse an die Ziele zu, deren Abonnements sie treffen: je Ziel und Ereignis
    höchstens eine Nachricht, auch wenn mehrere Abonnements passen."""

    def __init__(
        self,
        settings: Settings,
        *,
        receivers: ReceiverStore,
        user_receivers: UserReceiverStore,
        subscriptions: SubscriptionStore,
        send: Sender | None = None,
    ) -> None:
        self.settings = settings
        self._receivers = receivers
        self._user_receivers = user_receivers
        self._subscriptions = subscriptions
        self._send = send or send_digest(settings)

    def targets(self, area_key: str) -> list[_Target]:
        """Eingeschaltete Ziele mit ausgelieferten Abonnements des Bereichs."""
        area = AREAS.get(area_key)
        if area is None or not area.event or not self.settings.is_enabled(area.app):
            return []
        recipients = self._subscriptions.recipients()
        wanted = [
            s
            for s in self._subscriptions.everything()
            if s.area == area_key and s.mode == MODE_NOW and allowed(s, recipients)
        ]
        if not wanted:
            return []
        own = {r.id: r for r in self._user_receivers.everything() if r.enabled}
        admin = {r.id: r for r in self._receivers.list() if r.enabled}
        grouped: dict[str, list[Subscription]] = {}
        heads: dict[str, tuple[str, Receiver, Secrets]] = {}
        for item in wanted:
            if item.user_receiver_id in own:
                receiver: Receiver = own[item.user_receiver_id]
                key = user_receiver_name(own[item.user_receiver_id])
                owner = recipients[item.user_id].username if item.user_id else ""
                heads[key] = (owner, receiver, self._user_receivers.secrets)
            elif item.monitor_receiver_id in admin:
                receiver = admin[item.monitor_receiver_id]
                key = f"ziel-{receiver.id}"
                heads[key] = (receiver.name, receiver, self._receivers.secrets)
            else:
                continue
            grouped.setdefault(key, []).append(item)
        return [_Target(key, *heads[key], tuple(items)) for key, items in sorted(grouped.items())]

    def deliver(self, events: Sequence[Event]) -> tuple[int, int]:
        """(gesendet, gescheitert). Ein Ziel, das nicht annimmt, hält die übrigen nicht auf;
        die Meldung im Protokoll ist ohne Secrets (``delivery.py``)."""
        sent = failed = 0
        targets: dict[str, list[_Target]] = {}
        for event in events:
            if event.area not in targets:
                targets[event.area] = self.targets(event.area)
            labels: dict[str, LabelValue] = {"bereich": event.area, "sachgebiet": event.team}
            for target in targets[event.area]:
                if not any(matches(item, labels) for item in target.subscriptions):
                    continue
                try:
                    self._send(
                        target.receiver,
                        target.secrets,
                        event.digest,
                        event.key,
                        target.owner,
                    )
                except DeliveryError as exc:
                    failed += 1
                    logger.warning("Ereignis %s an %s: %s", event.area, target.key, exc)
                except Exception as exc:
                    failed += 1
                    logger.error(
                        "Ereignis %s an %s: %s", event.area, target.key, type(exc).__name__
                    )
                else:
                    sent += 1
        if sent or failed:
            logger.info("Ereignisse: %d gesendet, %d gescheitert", sent, failed)
        return sent, failed

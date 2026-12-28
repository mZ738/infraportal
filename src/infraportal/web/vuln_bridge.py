"""Verbindet die Anwendung Schwachstellen mit den Benachrichtigungen (seit 3.72.0).

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“).
Dieses Modul der Oberfläche gibt die Sammelmeldungen „neuer kritischer Fund“ eines Abrufs an die
Abonnements des Bereichs „Schwachstellen“ weiter, in der Form der Wochenübersicht.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ..config import Settings
from ..monitoring.receivers import ReceiverStore
from ..notifications.areas import AREA_VULNERABILITIES
from ..notifications.events import Event, EventNotifier
from ..notifications.store import SubscriptionStore, UserReceiverStore
from ..notifications.weekly import Digest, Line, Section
from ..vulnerabilities.alerts import Announce, Notice

SECTION = "Neue kritische Funde"


class _Stores(Protocol):
    """Was der Dienst des Monitorings dafür mitbringt (``MonitoringService``)."""

    receivers: ReceiverStore
    user_receivers: UserReceiverStore
    subscriptions: SubscriptionStore


def event_notifier(settings: Settings, service: _Stores) -> EventNotifier:
    return EventNotifier(
        settings,
        receivers=service.receivers,
        user_receivers=service.user_receivers,
        subscriptions=service.subscriptions,
    )


def as_event(notice: Notice, base_url: str) -> Event:
    def link(path: str) -> str:
        # Ohne BASE_URL gibt es keinen Link: Eine Adresse ab „/“ führt in einer E-Mail nirgends hin.
        return f"{base_url.rstrip('/')}{path}" if base_url else ""

    digest = Digest(
        title=notice.title,
        intro=notice.intro,
        sections=(
            Section(
                AREA_VULNERABILITIES,
                SECTION,
                tuple(Line(text, link(path), "critical") for text, path in notice.lines),
                notice.more,
            ),
        ),
        base_url=base_url,
        links=tuple(Line(text, link(path)) for text, path in notice.links),
        kind=notice.kind,
        period="day",
    )
    return Event(AREA_VULNERABILITIES, notice.team, notice.key, digest)


def critical_announcer(base_url: str, notifier: EventNotifier) -> Announce:
    """Je Sammelmeldung ein Ereignis; wer es bekommt, entscheiden die Abonnements."""

    def announce(batch: Sequence[Notice]) -> None:
        notifier.deliver([as_event(notice, base_url) for notice in batch])

    return announce

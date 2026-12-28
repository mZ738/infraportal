"""Zustellen an das Standardziel einer Person: der gemeinsame Teil der Brücken zum Versand.

Aufgaben, Dokumentation, Git und die Erinnerung an das Zugriffstoken verschicken Nachrichten an
einzelne Personen. Die Anwendungen dürfen Monitoring und Benachrichtigungen nicht importieren
(``pyproject.toml``, Vertrag „anwendungen“), der Kern keine Anwendung. Dieses Modul der
Oberfläche verbindet sie: Es nimmt das Standardziel der Person
(``UserReceiverStore.default_for``, Mein Konto → Benachrichtigungen) und verschickt in der Form
der Wochenübersicht (``notifications.weekly.Digest``, ``send_digest``).

Was in der Nachricht steht, baut jede Brücke selbst (``task_notifications.py``,
``doc_bridge.py``, ``git_bridge.py``, ``devops_reminder.py``). Gemeinsam ist: ohne
(eingeschaltetes) Standardziel geht nichts raus, und ein Fehler des Versands kommt ohne Secrets
als Fehler der Brücke zurück.
"""

from __future__ import annotations

from collections.abc import Callable

from ..config import Settings
from ..notifications.delivery import DeliveryError
from ..notifications.digest import Sender, send_digest
from ..notifications.store import UserReceiverStore
from ..notifications.weekly import Digest, Line, Section
from ..personalnotice import Notice, NotifyError, Send

FOOTER = "Benachrichtigungen ändern"
"""Text des Verweises auf Mein Konto → Benachrichtigungen am Ende jeder dieser Nachrichten."""
PERIOD = "day"
"""Der Schlüssel der Nachricht ist ein Tag (an Webhooks als ``day``)."""

ToDefault = Callable[[int, Digest, str, str], bool]
"""(Benutzer, Nachricht, Tag, Besitzer) → True gesendet, False ohne Standardziel."""


def default_target(
    settings: Settings,
    user_receivers: UserReceiverStore,
    deliver: Sender | None = None,
    *,
    error: type[Exception],
) -> ToDefault:
    """Zustellen an das Standardziel; False, wenn die Person keins (eingeschaltet) hat.

    Scheitert der Versand, wirft ``send`` einen Fehler der Art ``error`` mit der Meldung des
    Versands (ohne Secrets, ``notifications/delivery.py``)."""
    deliver = deliver or send_digest(settings)

    def send(user_id: int, digest: Digest, key: str, owner: str) -> bool:
        receiver = user_receivers.default_for(user_id)
        if receiver is None:
            return False
        try:
            deliver(receiver, user_receivers.secrets, digest, key, owner)
        except DeliveryError as exc:  # Meldung ohne Secrets (delivery.py)
            raise error(str(exc)) from None
        return True

    return send


def notice_sender(
    settings: Settings,
    user_receivers: UserReceiverStore,
    deliver: Sender | None = None,
    *,
    area: str,
    title: str,
) -> Send:
    """Versand der Hinweise einer Anwendung (``personalnotice.Notice``): ein Abschnitt mit dem
    Namen der Anwendung, darin die eine Zeile mit ihrem Verweis."""
    to_default = default_target(settings, user_receivers, deliver, error=NotifyError)
    base_url = settings.base_url or ""

    def send(user_id: int, notice: Notice) -> bool:
        digest = Digest(
            title=notice.title,
            intro=notice.intro,
            sections=(Section(area, title, (Line(notice.line, notice.link),)),),
            base_url=base_url,
            footer=FOOTER,
            kind=notice.kind,
            period=PERIOD,
        )
        return to_default(user_id, digest, notice.key, "")

    return send

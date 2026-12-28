"""Versand der Anwendung Aufgaben über die persönlichen Ziele der Anwendung Monitoring (3.47.0).

Die Anwendung Aufgaben darf Monitoring und Benachrichtigungen nicht importieren
(``pyproject.toml``, Vertrag „anwendungen“). Dieses Modul der Oberfläche verbindet beide: Es
bringt die Nachricht in die Form der Wochenübersicht (``notifications.weekly.Digest``) und
schickt sie an das Standardziel der Person (``default_target.py``).
"""

from __future__ import annotations

from ..config import Settings
from ..notifications.digest import Sender
from ..notifications.store import UserReceiverStore
from ..notifications.weekly import Digest, Line, Section
from ..tasks.notify import Message, NotifyError, Send
from .default_target import FOOTER, PERIOD, default_target

AREA = "aufgaben"


def as_digest(message: Message, base_url: str) -> Digest:
    return Digest(
        title=message.title,
        intro=message.intro,
        sections=tuple(
            Section(
                AREA,
                section.title,
                tuple(Line(line.text, line.link) for line in section.lines),
                section.more,
            )
            for section in message.sections
        ),
        base_url=base_url,
        links=tuple(Line(line.text, line.link) for line in message.links),
        footer=FOOTER,
        kind=message.kind,
        period=PERIOD,
    )


def task_sender(
    settings: Settings, user_receivers: UserReceiverStore, deliver: Sender | None = None
) -> Send:
    """Zustellen an das Standardziel; False, wenn die Person keins (eingeschaltet) hat."""
    to_default = default_target(settings, user_receivers, deliver, error=NotifyError)
    base_url = settings.base_url or ""

    def send(user_id: int, message: Message) -> bool:
        return to_default(user_id, as_digest(message, base_url), message.key, message.owner)

    return send

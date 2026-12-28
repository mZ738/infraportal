"""Verschickt die Erinnerung an ein ablaufendes Zugriffstoken an das Standardziel (seit 4.3.0)."""

from __future__ import annotations

from ..config import Settings
from ..devopsreminder import Reminder, ReminderError, Send
from ..notifications.digest import Sender
from ..notifications.store import UserReceiverStore
from ..notifications.weekly import Digest, Line, Section
from .default_target import FOOTER, PERIOD, default_target

KIND = "portal.devops.token"


def reminder_sender(
    settings: Settings, user_receivers: UserReceiverStore, deliver: Sender | None = None
) -> Send:
    """Zustellen an das Standardziel; False, wenn die Person keins (eingeschaltet) hat."""
    to_default = default_target(settings, user_receivers, deliver, error=ReminderError)
    base_url = settings.base_url or ""

    def send(reminder: Reminder) -> bool:
        link = f"{base_url.rstrip('/')}/account#devops" if base_url else ""
        line = Line("Neues Token im Konto eintragen", link)
        digest = Digest(
            title=reminder.title,
            intro=reminder.text,
            sections=(Section("devops", "Azure DevOps", (line,)),),
            base_url=base_url,
            footer=FOOTER,
            kind=KIND,
            period=PERIOD,
        )
        return to_default(reminder.user_id, digest, reminder.key, reminder.username)

    return send

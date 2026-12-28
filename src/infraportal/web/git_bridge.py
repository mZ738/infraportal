"""Verbindet die Anwendung Git mit Monitoring und der AD-Anmeldung (seit 3.53.0).

Die Anwendungen dürfen einander nicht importieren (``pyproject.toml``, Vertrag „anwendungen“).
Dieses Modul der Oberfläche verschickt die Nachrichten der Anwendung Git über das Standardziel
der Person und prüft ein AD-Konto nach, bevor sein Token für git gilt.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from ..adauth import AdLogin
from ..config import Settings
from ..git.notify import Send
from ..notifications.digest import Sender
from ..notifications.store import UserReceiverStore
from ..repository import Repository, User
from .default_target import notice_sender

AREA = "git"


def git_sender(
    settings: Settings, user_receivers: UserReceiverStore, deliver: Sender | None = None
) -> Send:
    """Zustellen an das Standardziel; False, wenn die Person keins (eingeschaltet) hat."""
    return notice_sender(settings, user_receivers, deliver, area=AREA, title="Git")


def account_check(
    settings: Settings,
    ad_login: AdLogin | None,
    repository: Repository,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[User], bool]:
    """Ob das Konto hinter einem Token noch Zugang hat.

    Eine Sitzung mit AD-Konto prüft das Portal alle ``AUTH_AD_RECHECK_MINUTES`` gegen das AD
    nach (web/sessions.py). Ein Token hat keine Sitzung; ohne diese Prüfung gälte es weiter,
    nachdem das Konto im AD deaktiviert oder aus der Zugangsgruppe genommen wurde. Geprüft
    wird im selben Abstand; antwortet das AD nicht, gilt das Token weiter wie eine Sitzung.
    Lokale Konten sperrt ein Admin im Portal; das wirkt sofort (Repository.active_user).
    """
    checked: dict[int, float] = {}
    guard = threading.Lock()

    def allowed(user: User) -> bool:
        every = settings.ad_login.recheck_minutes
        if ad_login is None or not user.ad_sid or not every:
            return True
        now = clock()
        with guard:
            last = checked.get(user.id)
        if last is not None and now - last < every * 60:
            return True
        groups = ad_login.allowed_groups(user.ad_sid, user.ad_domain)
        if groups is None:
            return True
        if not groups:
            with guard:
                checked.pop(user.id, None)
            return False
        repository.set_ad_groups(user.username, groups)
        with guard:
            checked[user.id] = now
        return True

    return allowed

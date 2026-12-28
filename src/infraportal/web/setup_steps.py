"""Einrichtungs-Dialog (seit 4.10.0): welche Schritte für wen gelten und wann er beginnt.

Fünf Schritte (``setupsteps.STEPS``): Begrüßung, Sachgebiet, Design, Benachrichtigungsziel für
die Anwendung Aufgaben, eigenes Zugriffstoken für Azure DevOps. Die Regeln:

- Begrüßung und Design gelten für jedes Konto, genau einmal.
- Das Sachgebiet gilt für Konten ohne Sachgebiet, die keine Admins sind, sobald es mindestens
  ein Sachgebiet gibt (``team_requests.TeamRequestPages.applies``); es fehlt, solange keine
  Anfrage offen ist. Bestehende Konten ohne Sachgebiet bekommen den Schritt einmalig.
- Das Ziel gilt, wenn Aufgaben und Monitoring eingeschaltet sind und der Benutzer die Anwendung
  Aufgaben öffnen darf; es fehlt, solange er kein eingeschaltetes Standardziel hat. Das ist
  dieselbe Frage, die das Pop-up der Anwendung stellt (``users_with_receiver``).
- Das Token gilt, wenn Azure DevOps über https angebunden ist und der Benutzer in einer
  Anwendung schreiben darf, die Tickets nur mit dem eigenen Token anlegt (``TOKEN_APPS``); es
  fehlt, solange keines hinterlegt ist.
- Angeboten wird bei der Anmeldung, was gilt, fehlt und noch nicht gezeigt wurde
  (:func:`due`). Bekommt jemand ein Recht später, ist der Schritt bei der nächsten Anmeldung
  fällig.

Das Modul liest nur; die Seiten stehen in ``setup_wizard.py``. Es zwingt niemanden: Die
Anmeldung leitet einmal weiter (:func:`entry`), jede andere Adresse bleibt erreichbar.
"""

from __future__ import annotations

from urllib.parse import urlencode

from ..config import (
    ADCOMPARE_APP,
    CERTIFICATES_APP,
    FIREWALL_APP,
    MONITORING_APP,
    TASKS_APP,
    TICKETS_APP,
)
from ..devopsaccounts import is_secure_url
from ..notifications.store import users_with_receiver
from ..repository import User
from ..setupsteps import DESIGN, TARGET, TEAM, TOKEN, WELCOME, SetupSteps
from .common import safe_next_path
from .context import PortalContext
from .team_requests import TeamRequestPages

BASE = "/account/setup"
TOKEN_APPS = (TICKETS_APP, CERTIFICATES_APP, FIREWALL_APP, ADCOMPARE_APP)
"""Anwendungen, die ein Ticket nur mit dem eigenen Zugriffstoken der Person anlegen
(``ticket_writer`` in ``apps.py``, ``devopsaccounts.own_client``)."""


def target_applies(ctx: PortalContext, user: User) -> bool:
    settings = ctx.settings
    return (
        settings.is_enabled(TASKS_APP)
        and settings.is_enabled(MONITORING_APP)
        and user.can_use(TASKS_APP)
    )


def target_missing(ctx: PortalContext, user: User) -> bool:
    return user.id not in users_with_receiver(ctx.database)


def token_applies(ctx: PortalContext, user: User) -> bool:
    settings = ctx.settings
    if ctx.devops_account is None or settings.azure_devops is None:
        return False
    if not is_secure_url(settings.azure_devops.url):
        return False  # ohne https nimmt das Portal kein persönliches Token an
    return any(settings.is_enabled(app) and user.within(app).can_write for app in TOKEN_APPS)


def token_missing(ctx: PortalContext, user: User) -> bool:
    return ctx.devops_account is not None and ctx.devops_account(user.id) is None


def team_applies(ctx: PortalContext, user: User) -> bool:
    return TeamRequestPages(ctx).applies(user)


def team_missing(ctx: PortalContext, user: User) -> bool:
    return TeamRequestPages(ctx).missing(user)


def applicable(ctx: PortalContext, user: User) -> list[str]:
    """Schritte, die dieses Konto betreffen, auch wenn dort nichts mehr fehlt („Einrichtung
    erneut starten“)."""
    steps = [WELCOME, DESIGN]
    if team_applies(ctx, user):
        steps.append(TEAM)
    if target_applies(ctx, user):
        steps.append(TARGET)
    if token_applies(ctx, user):
        steps.append(TOKEN)
    return steps


def due(ctx: PortalContext, user: User) -> list[str]:
    """Schritte, die die Anmeldung jetzt anbietet: gilt, fehlt und wurde noch nicht gezeigt."""
    shown = SetupSteps(ctx.database).shown(user.id)
    steps = [step for step in (WELCOME, DESIGN) if step not in shown]
    if TEAM not in shown and team_applies(ctx, user) and team_missing(ctx, user):
        steps.append(TEAM)
    if TARGET not in shown and target_applies(ctx, user) and target_missing(ctx, user):
        steps.append(TARGET)
    if TOKEN not in shown and token_applies(ctx, user) and token_missing(ctx, user):
        steps.append(TOKEN)
    return steps


def step_url(step: str, next_path: str | None = None, msg: str = "") -> str:
    """Adresse eines Schritts; ``next_path`` ist das Ziel nach dem letzten Schritt."""
    query = {}
    if msg:
        query["msg"] = msg
    if next_path and next_path != "/":
        query["next"] = next_path
    return f"{BASE}/{step}" + (f"?{urlencode(query)}" if query else "")


def entry(
    ctx: PortalContext, user: User, next_path: str | None = None, msg: str = ""
) -> str | None:
    """Nach der Anmeldung: Ist etwas fällig, beginnt ein Lauf, und die Adresse seines ersten
    Schritts kommt zurück; sonst None. ``next_path`` ist das Ziel der Anmeldung."""
    steps = due(ctx, user)
    if not steps:
        return None
    run = SetupSteps(ctx.database).offer(user.id, steps)
    return step_url(run[0], safe_next_path(next_path), msg)


def restart(ctx: PortalContext, user: User) -> str:
    """„Einrichtung erneut starten“: ein Lauf mit allen Schritten, die das Konto betreffen."""
    store = SetupSteps(ctx.database)
    store.forget(user.id)
    return step_url(store.offer(user.id, applicable(ctx, user))[0])

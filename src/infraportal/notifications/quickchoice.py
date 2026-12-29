"""Abonnieren ohne Umweg: der Hinweis auf der Startseite einer Anwendung und seine Auswahl.

Wer zu einer Anwendung nichts abonniert hat, merkt es sonst erst, wenn eine Nachricht ausbleibt.
Der Hinweis nennt das und klappt eine kurze Auswahl auf (``QuickChoice``): eigenes Team oder
alles, Stufe, Art. Er verschwindet mit jedem wirksamen Abonnement der Anwendung, auch einem über
die Glocke, oder dauerhaft mit „Nicht mehr zeigen“ (Tabelle ``notification_hints_hidden``). Die
Auswahl steht ebenso im Reiter „Was bekomme ich?“ (``overview.py``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..config import (
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SYSTEMS_APP,
    VULNERABILITIES_APP,
)
from ..db import Database, to_db_timestamp, utc_now
from ..monitoring.receivers import SEVERITY_CRITICAL, SEVERITY_WARNING
from ..team_term import TERM
from .areas import Area
from .owner_levels import LEVEL_CRITICAL
from .reception import SERVER_APPS, Reception
from .store import MODE_NOW, SubscriptionInput, UserReceiver

TOPICS = {
    LICENSES_APP: "Lizenzen und Zugängen",
    CERTIFICATES_APP: "Zertifikaten",
    AUTOMIC_APP: "Automic-Jobs",
    MONITORING_APP: "gemeldeten Prüfungen",
    SYSTEMS_APP: "Servern",
    ADWATCH_APP: "AD-Gruppen",
    SAP_APP: "SAP-Systemen",
    VULNERABILITIES_APP: "Schwachstellen",
}
"""Wozu man etwas bekommt, im dritten Fall („Du bekommst zu … keine Benachrichtigungen“); eine
Zeile je Anwendung mit abonnierbarem Bereich."""

SCOPE_TEAM = "team"
SCOPE_ALL = "all"
SUBSCRIBED = "ok"
NO_AREA = "bereich"
"""``?abo=ok``: zurück auf der Startseite nach dem Abonnieren. ``?abo=bereich``: in der Auswahl
war kein Bereich angekreuzt. Jeder andere Wert klappt die Auswahl nur auf (zurück vom Anlegen
eines Ziels)."""


class HiddenHints:
    """Ausgeblendete Hinweise je Person und Anwendung."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def of(self, user_id: int) -> frozenset[str]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT app FROM notification_hints_hidden WHERE user_id = ?", (user_id,)
            ).fetchall()
        return frozenset(row["app"] for row in rows)

    def set(self, user_id: int, app_id: str, hidden: bool) -> None:
        with self._db.transaction() as conn:
            if hidden:
                conn.execute(
                    "INSERT OR IGNORE INTO notification_hints_hidden (user_id, app, hidden_at)"
                    " VALUES (?, ?, ?)",
                    (user_id, app_id, to_db_timestamp(utc_now())),
                )
            else:
                conn.execute(
                    "DELETE FROM notification_hints_hidden WHERE user_id = ? AND app = ?",
                    (user_id, app_id),
                )


@dataclass(frozen=True)
class QuickChoice:
    """Was die kurze Auswahl anbietet (``_quick_subscribe.html``)."""

    app: str
    areas: tuple[Area, ...]
    teams: tuple[str, ...]
    restricted: bool
    """Eingeschränkte bekommen ohnehin nur ihre Teams; „alle Einträge“ gibt es nicht."""
    receiver: UserReceiver | None
    """Wohin es geht; None, solange kein eigenes Ziel eingeschaltet ist."""
    has_receiver: bool
    """Ob es überhaupt ein eigenes Ziel gibt (dann ist es nur ausgeschaltet)."""

    @property
    def event(self) -> bool:
        """Nur Ereignisse: Stufe und Art stehen fest."""
        return all(area.event for area in self.areas)

    @property
    def team_label(self) -> str:
        own = f"Eigenes {TERM.one}" if len(self.teams) == 1 else f"Eigene {TERM.many}"
        return f"{own} ({', '.join(self.teams)})"


def quick_choice(reception: Reception, app_id: str, areas: Sequence[Area]) -> QuickChoice:
    return QuickChoice(
        app=app_id,
        areas=tuple(areas),
        teams=reception.teams,
        restricted=reception.restricted,
        receiver=reception.usable,
        has_receiver=bool(reception.receivers),
    )


def quick_inputs(choice: QuickChoice, fields: dict[str, str]) -> list[SubscriptionInput]:
    """Die Abonnements zu einer abgeschickten Auswahl, je Bereich und Team eines.

    Ohne angekreuzten Bereich keines. Eingeschränkte bekommen eines ohne Team: Es folgt damit
    ihren Teams, wenn sich diese ändern (``Subscription.owner_teams``). Unbekannte
    Werte prüft ``SubscriptionStore``."""
    areas = [area for area in choice.areas if fields.get(f"area_{area.key}")]
    by_team = fields.get("scope") == SCOPE_TEAM and choice.teams and not choice.restricted
    return [
        SubscriptionInput(
            area=area.key,
            mode=MODE_NOW if area.event else fields.get("mode") or MODE_NOW,
            min_severity=(
                SEVERITY_CRITICAL if area.event else fields.get("min_severity") or SEVERITY_WARNING
            ),
            team=team,
        )
        for area in areas
        for team in (choice.teams if by_team else ("",))
    ]


@dataclass(frozen=True)
class Hint:
    """Der Hinweis auf der Startseite einer Anwendung (``_notification_hint.html``)."""

    app: str
    text: str
    quick: QuickChoice | None = None
    """None, wenn es schon ein Abonnement gibt, das nur nicht wirkt: Dann führt der Knopf
    dorthin, statt ein zweites anzulegen."""
    state: str = ""
    """Wert von ``?abo=``; nicht leer klappt die Auswahl auf."""
    done: bool = False
    """Gerade abonniert: eine Bestätigung statt des Hinweises."""


def hint(reception: Reception, hidden: HiddenHints, app_id: str, state: str = "") -> Hint | None:
    """Der Hinweis für die Startseite einer Anwendung; None, wenn es nichts zu sagen gibt.
    ``state`` ist der Wert von ``?abo=`` (``SUBSCRIBED``)."""
    areas = reception.areas(app_id)
    if not areas:
        return None
    topic = TOPICS[app_id]
    working = reception.effective(areas)
    if working:
        if state != SUBSCRIBED:
            return None
        names = ", ".join(dict.fromkeys(f"„{s.receiver_name}“" for s in working))
        return Hint(app_id, f"Abonniert: Nachrichten zu {topic} gehen an {names}.", done=True)
    if app_id in hidden.of(reception.user_id):
        return None
    areas = [area for area in areas if area.key in reception.reporting]
    if not areas:
        return None
    if app_id in SERVER_APPS and reception.target is not None and reception.servers:
        kind = "kritische Alarme" if reception.level == LEVEL_CRITICAL else "Alarme"
        which = (
            "des Servers, für den du verantwortlich bist"
            if reception.servers == 1
            else f"der {reception.servers} Server, für die du verantwortlich bist"
        )
        text = f"Du bekommst zu {topic} nur {kind} {which}, sonst keine Benachrichtigungen."
    else:
        text = f"Du bekommst zu {topic} keine Benachrichtigungen."
    idle = reception.of(areas)
    if idle:
        return Hint(app_id, f"{text} {reception.obstacle(idle[0])}")
    quick = quick_choice(reception, app_id, areas)
    if quick.receiver is None and quick.has_receiver:
        text = f"{text} Dein Ziel ist ausgeschaltet."
    return Hint(app_id, text, quick, state="" if state == SUBSCRIBED else state)

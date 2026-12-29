"""Routen im Alertmanager für Abonnements „sofort“ (seit 3.44.0).

Je Ziel ein Block (:func:`once`): eine Route, die jeden Alarm des Portals annimmt, darunter je
Grund (verantwortlich für den Server, Abonnement) und Schweregrad eine Route. Innerhalb des
Blocks gewinnt die erste passende, ein Ziel bekommt denselben Alarm also nur einmal. Der Block
selbst trägt ``continue: true``: Der Alarm geht danach weiter an die übrigen Ziele. Bündeln,
Erinnern und Entwarnung gelten wie bei den Zielen der Verwaltung.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ..monitoring.receivers import SEVERITY_CRITICAL, Receiver
from .areas import AREAS, quote, regex_escape, tenant_matcher
from .store import MODE_NOW, Recipient, Subscription, UserReceiver, allowed


def user_receiver_name(receiver: UserReceiver) -> str:
    return f"benutzer-{receiver.user_id}-ziel-{receiver.id}"


def test_receiver_id(receiver: UserReceiver) -> str:
    """Label ``receiver_id`` der Testnachricht an ein eigenes Ziel (die Verwaltung nutzt Zahlen)."""
    return f"u{receiver.id}"


@dataclass(frozen=True)
class Personal:
    """Was der Alertmanager für die persönlichen Benachrichtigungen braucht."""

    receivers: Sequence[UserReceiver] = ()
    subscriptions: Sequence[Subscription] = ()
    recipients: dict[int, Recipient] = field(default_factory=dict)
    owners: Sequence[tuple[int, int, str]] = ()
    """Seit 3.66.0: (Server, Benutzer, Stufe) der Verantwortlichen; Stufe warning oder critical.
    Der Server als Nummer wie im Label ``server_id`` (übersteht ein Umbenennen)."""

    def active(self) -> list[Subscription]:
        """Abonnements „sofort“, die der Alertmanager ausliefert (ohne Ereignisse, die das
        Portal selbst zustellt)."""
        return [
            s
            for s in self.subscriptions
            if s.mode == MODE_NOW and allowed(s, self.recipients) and not is_event(s)
        ]

    def monitor_receivers_with_subscriptions(self) -> set[int]:
        """Ziele der Verwaltung mit Abonnement: Sie bekommen nur noch, was diese treffen."""
        return {
            s.monitor_receiver_id
            for s in self.subscriptions
            if s.monitor_receiver_id is not None
            and s.enabled
            and s.mode == MODE_NOW
            # Seit 3.72.0: Ein Abonnement eines Ereignisses grenzt die Alarme nicht ein.
            and not is_event(s)
        }


def is_event(subscription: Subscription) -> bool:
    """Seit 3.72.0: Abonnement eines Bereichs, dessen Nachrichten das Portal selbst zustellt."""
    area = AREAS.get(subscription.area)
    return area is not None and bool(area.event)


def subscription_matchers(subscription: Subscription) -> list[list[str]]:
    """Matcher-Listen ohne Schweregrad; jede Liste wird eine eigene Route."""
    area = AREAS.get(subscription.area)
    if area is None or area.event:
        return []
    base = ['source="portal"', f'bereich="{quote(area.key)}"']
    if subscription.team:
        base.append(f'sachgebiet="{quote(subscription.team)}"')
    if subscription.owner_teams is not None:
        base.append(team_matcher(subscription.owner_teams))
    if subscription.tenants and area.tenants:
        base.append(tenant_matcher(subscription.tenants))
    if not subscription.objects:
        return [base]
    by_kind: dict[str, list[str]] = {}
    for kind, key in subscription.objects:
        by_kind.setdefault(kind, []).append(key)
    routes: list[list[str]] = []
    for selection in area.selections:
        keys = by_kind.get(selection.kind)
        if keys:
            routes.extend(base + extra for extra in selection.matchers(keys))
    return routes


def team_matcher(teams: Sequence[str]) -> str:
    """Seit 3.45.0: Matcher für einen eingeschränkten Besitzer; ohne Sachgebiet trifft nichts.

    Groß-/Kleinschreibung egal wie in der Einschränkung selbst (``(?i)``). Ohne Sachgebiete
    ein Matcher, der nie trifft: Jeder Wert, auch der leere, passt auf ``.*``.
    """
    if not teams:
        return 'sachgebiet!~".*"'
    pattern = "|".join(regex_escape(t) for t in teams)
    return f'sachgebiet=~"{quote(f"(?i)({pattern})")}"'


def _any_team(labels: Mapping[str, LabelValue], teams: Sequence[str]) -> bool:
    found = labels.get("sachgebiet")
    values = found if isinstance(found, frozenset) else {found or ""}
    wanted = {t.casefold() for t in teams}
    return any(v and v.casefold() in wanted for v in values)


LabelValue = str | frozenset[str]


def _has(labels: Mapping[str, LabelValue], name: str, value: str) -> bool:
    found = labels.get(name)
    if isinstance(found, frozenset):
        return value in found
    return found == value


def matches(subscription: Subscription, labels: Mapping[str, LabelValue]) -> bool:
    """Ob ein Eintrag mit diesen Labels das Abonnement trifft (Wochenübersicht).

    Dieselbe Bedeutung wie die Matcher der Routen; ein Wert als Menge trifft, wenn einer passt
    (ein Zertifikat auf mehreren Servern). Der Schweregrad zählt hier nicht.
    """
    area = AREAS.get(subscription.area)
    if area is None or labels.get("bereich") != area.key:
        return False
    if subscription.team and not _has(labels, "sachgebiet", subscription.team):
        return False
    if subscription.owner_teams is not None and not _any_team(labels, subscription.owner_teams):
        return False
    if subscription.tenants and area.tenants:
        raw = labels.get("mandanten", "")
        present = set(raw) if isinstance(raw, frozenset) else set(filter(None, raw.split("|")))
        if not present & set(subscription.tenants):
            return False
    if not subscription.objects:
        return True
    for kind, key in subscription.objects:
        selection = area.selection(kind)
        if selection is None:
            continue
        if selection.split:
            first, _, second = key.partition(selection.split)
            if _has(labels, selection.label, first) and _has(
                labels, selection.second_label, second
            ):
                return True
        elif _has(labels, selection.label, selection.value.format(key)):
            return True
    return False


Route = dict[str, object]


def once(routes: Sequence[Route], *, nowhere: str, group_by: Sequence[str]) -> list[Route]:
    """Die Routen **eines** Ziels als Block, aus dem ein Alarm höchstens eine Nachricht macht.

    Der Alertmanager schickt je passender Route eine Nachricht. Ohne ``continue`` hört er unter
    den Kindern einer Route bei der ersten passenden auf ("If continue is set to false, it stops
    after the first matching child"). Was irgendeine der Routen träfe, trifft weiterhin genau
    eine: Alle führen zum selben Ziel und haben je Schweregrad denselben Abstand der
    Erinnerung, es geht also nichts verloren.

    Trifft keines der Kinder, gilt die Route des Blocks selbst; ``nowhere`` ist deshalb der
    Empfänger ohne Zustellung. ``source`` ist an jedem Alarm des Portals gleich: So hält der
    Alertmanager dafür je Ziel nur eine Gruppe statt einer je Alarm. ``group_by`` ist die
    Bündelung der Kinder, die sonst die des Blocks erbten."""
    if not routes:
        return []
    children = [{**route, "group_by": list(group_by)} for route in routes]
    return [
        {
            "receiver": nowhere,
            "matchers": ['source="portal"'],
            "group_by": ["source"],
            "continue": True,
            "routes": children,
        }
    ]


def subscription_routes(
    subscription: Subscription,
    receiver: str,
    *,
    repeat_critical: str,
    repeat_warning: str,
) -> list[Route]:
    severities = [("critical", repeat_critical)]
    if subscription.min_severity != SEVERITY_CRITICAL:
        severities.append(("warning", repeat_warning))
    return [
        {
            "receiver": receiver,
            "matchers": [*matchers, f'severity="{severity}"'],
            "repeat_interval": repeat,
        }
        for matchers in subscription_matchers(subscription)
        for severity, repeat in severities
    ]


def owner_routes(
    personal: Personal,
    names: Mapping[int, str],
    *,
    repeat_critical: str,
    repeat_warning: str,
) -> list[Route]:
    """Seit 3.66.0: Alarme eines Servers an das Standardziel seiner Person und Vertretung.

    ``names``: Kennung eines eigenen Ziels -> Name im Alertmanager (nur eingeschaltete mit
    Adresse). Wer kein solches Standardziel hat, bekommt nichts."""
    default = {r.user_id: names[r.id] for r in personal.receivers if r.is_default and r.id in names}
    routes: list[Route] = []
    for server_id, user_id, level in personal.owners:
        receiver = default.get(user_id)
        if receiver is None:
            continue
        severities = [("critical", repeat_critical)]
        if level != SEVERITY_CRITICAL:
            severities.append(("warning", repeat_warning))
        routes.extend(
            {
                "receiver": receiver,
                "matchers": ['source="portal"', f'server_id="{server_id}"', f'severity="{sev}"'],
                "repeat_interval": repeat,
            }
            for sev, repeat in severities
        )
    return routes


def admin_receiver_routes(
    personal: Personal,
    receiver: Receiver,
    name: str,
    *,
    repeat_critical: str,
    repeat_warning: str,
) -> list[Route]:
    """Routen eines Ziels der Verwaltung, das Abonnements hat."""
    return [
        route
        for subscription in personal.active()
        if subscription.monitor_receiver_id == receiver.id
        for route in subscription_routes(
            subscription, name, repeat_critical=repeat_critical, repeat_warning=repeat_warning
        )
    ]

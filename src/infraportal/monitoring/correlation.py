"""Alarm-Korrelation (seit 3.67.0): Folgealarme unter ihrer Ursache.

Der Alertmanager unterdrückt Alarme, deren Ursache feststeht (``inhibit_rules`` in
``generate.py``) und nennt die auslösenden Alarme in ``inhibitedBy``. Hier wird daraus ein
Baum für die Alarmliste: Jeder Folgealarm hängt unter dem obersten sichtbaren Alarm seiner
Ursachenkette. Zwei Fälle brauchen eine Übersetzung:

- ``ElternServerNichtErreichbar`` hat keine Stufe und steht nicht in der Liste; er steht für
  den Ausfall des Servers im Label ``parent``, also für dessen ``ServerNichtErreichbar``.
- Ist die Ursache selbst unterdrückt (etwa der Hypervisor hinter dem Gateway), wandert der
  Folgealarm weiter nach oben bis zur ersten Ursache, die nicht unterdrückt ist.

Bleibt keine sichtbare Ursache (quittiert oder schon beendet), steht der Alarm als eigener
Eintrag in der Liste, mit dem Zustand „unterdrückt“.

Außerdem die Abhängigkeitsketten für die Unterdrückungsregeln: Hängt ein Server von einem
anderen ab, der wiederum von einem dritten, schweigen bei jedem Ausfall in der Kette alle
Alarme der Server darunter, nicht nur ihre Erreichbarkeit.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .alertmanager import Alert
from .rules import PARENT_DOWN, SERVER_DOWN

MAX_DEPTH = 20
"""Schutz gegen Ringe; das Formular verhindert sie ohnehin (``ProbeRepository.set_parent``)."""


@dataclass
class AlertGroup:
    alert: Alert
    followers: list[Alert] = field(default_factory=list)
    """Folgealarme, nach Stufe und Beginn wie die Liste selbst."""


def group(alerts: Sequence[Alert]) -> list[AlertGroup]:
    """Ursachen mit ihren Folgealarmen; die Reihenfolge der Eingabe bleibt erhalten."""
    by_fingerprint = {a.fingerprint: a for a in alerts}
    server_down = {
        a.labels.get("server", ""): a
        for a in alerts
        if a.name == SERVER_DOWN and a.labels.get("server")
    }

    def resolve(fingerprint: str) -> Alert | None:
        alert = by_fingerprint.get(fingerprint)
        if alert is not None and alert.name == PARENT_DOWN:
            return server_down.get(alert.labels.get("parent", ""))
        return alert

    def cause_of(alert: Alert) -> Alert | None:
        current, seen = alert, {alert.fingerprint}
        for _ in range(MAX_DEPTH):
            causes = [c for f in current.inhibited_by if (c := resolve(f)) is not None]
            causes = [c for c in causes if c.fingerprint not in seen]
            if not causes:
                return None if current is alert else current
            # Mehrere Ursachen: die, die selbst nicht unterdrückt ist, zuerst.
            causes.sort(key=lambda c: bool(c.inhibited_by))
            current = causes[0]
            seen.add(current.fingerprint)
            if not current.inhibited_by:
                return current
        return current

    groups: dict[str, AlertGroup] = {}
    order: list[str] = []
    placed: dict[str, str] = {}
    for alert in alerts:
        if alert.name == PARENT_DOWN:
            continue
        cause = cause_of(alert) if alert.inhibited_by else None
        if cause is None or cause.name == PARENT_DOWN:
            groups.setdefault(alert.fingerprint, AlertGroup(alert))
            order.append(alert.fingerprint)
        else:
            placed[alert.fingerprint] = cause.fingerprint
    for alert in alerts:
        root = placed.get(alert.fingerprint)
        if root is None:
            continue
        if root not in groups:
            # Ursache steht weiter hinten oder fehlt in der Liste (etwa quittiert).
            cause = by_fingerprint.get(root)
            if cause is None or cause.fingerprint in placed:
                groups[alert.fingerprint] = AlertGroup(alert)
                order.append(alert.fingerprint)
                continue
            groups[root] = AlertGroup(cause)
            order.append(root)
        groups[root].followers.append(alert)
    return [groups[f] for f in dict.fromkeys(order)]


def ancestry(
    parents: Mapping[int, int], names: Mapping[int, str]
) -> list[tuple[str, tuple[str, ...]]]:
    """(Server, alle Server, von denen er abhängt) nach Namen; Ringe brechen ab."""
    result: list[tuple[str, tuple[str, ...]]] = []
    for child in sorted(parents, key=lambda i: names.get(i, "")):
        chain: list[str] = []
        seen, current = {child}, parents.get(child)
        while current is not None and current not in seen and len(chain) < MAX_DEPTH:
            if name := names.get(current):
                chain.append(name)
            seen.add(current)
            current = parents.get(current)
        if chain and names.get(child):
            result.append((names[child], tuple(chain)))
    return result


def inhibit_rules(dependencies: Sequence[tuple[str, tuple[str, ...]]]) -> list[dict[str, object]]:
    """Je abhängigem Server eine Regel: Fällt einer seiner Vorgänger aus, schweigt er ganz."""
    rules: list[dict[str, object]] = []
    for child, ancestors in dependencies:
        pattern = "|".join(_quote(re.escape(a)) for a in ancestors)
        rules.append(
            {
                "source_matchers": [f'alertname="{SERVER_DOWN}"', f'server=~"{pattern}"'],
                "target_matchers": ['source="portal"', f'server="{_quote(child)}"'],
                "equal": [],
            }
        )
    return rules


def sap_chains(
    sap_servers: Mapping[str, Sequence[str]],
    dependencies: Sequence[tuple[str, tuple[str, ...]]],
) -> list[tuple[str, tuple[str, ...]]]:
    """Seit 3.69.0: (SID, Server seiner HANA und alle, von denen diese abhängen)."""
    ancestors = dict(dependencies)
    result: list[tuple[str, tuple[str, ...]]] = []
    for sid in sorted(sap_servers):
        chain: list[str] = []
        for server in sap_servers[sid]:
            for name in (server, *ancestors.get(server, ())):
                if name not in chain:
                    chain.append(name)
        if chain:
            result.append((sid, tuple(chain)))
    return result


def sap_inhibit_rules(chains: Sequence[tuple[str, tuple[str, ...]]]) -> list[dict[str, object]]:
    """Seit 3.69.0: Fällt ein Server einer HANA oder einer seiner Vorgänger aus, schweigen alle
    Alarme des SAP-Systems (Label ``sid``)."""
    rules: list[dict[str, object]] = []
    for sid, servers in chains:
        pattern = "|".join(_quote(re.escape(s)) for s in servers)
        rules.append(
            {
                "source_matchers": [f'alertname="{SERVER_DOWN}"', f'server=~"{pattern}"'],
                "target_matchers": ['source="portal"', f'sid="{_quote(sid)}"'],
                "equal": [],
            }
        )
    return rules


def _quote(value: str) -> str:
    """Für einen Matcher in doppelten Anführungszeichen (Alertmanager-Syntax)."""
    return value.replace("\\", "\\\\").replace('"', '\\"')

"""Filter der Alarmliste und der quittierten Alarme (seit 5.0.0).

Die Filter stehen in der Adresse (GET), damit ein Lesezeichen und das Neuladen sie behalten; ein
Formular der Seite gibt sie als eine Zeichenkette mit (:meth:`AlertFilter.query`), die hier
gelesen und neu zusammengesetzt wird. So führt keine Eingabe aus der Seite hinaus.

**Folgealarme:** Sie stehen unter ihrer Ursache. Trifft der Filter nur einen Folgealarm, bleibt
die Ursache als Zeile stehen, gekennzeichnet und aufgeklappt (:attr:`Hit.direct` ist dann
falsch). Sonst wäre ein Treffer unsichtbar, solange die Ursache besteht. Auswählen lässt sie sich
in dieser Ansicht nicht: „Alle“ soll nur treffen, was dem Filter entspricht.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from urllib.parse import parse_qsl, urlencode

from .alertmanager import Alert
from .correlation import AlertGroup
from .maintenance_scope import TEAM_LABEL
from .rules import PARENT_DOWN

CLAIM_NONE = "none"
CLAIM_ME = "me"
CLAIM_OTHERS = "others"
CLAIMS = {CLAIM_NONE: "niemand", CLAIM_ME: "mir", CLAIM_OTHERS: "anderen"}
SHOW_ALL = "all"
MAX_VALUE = 200
_MAX_QUERY = 4000
_OBJECTS = ("server", "certificate", "endpoint")
"""Labels, aus denen die Spalte „Server“ ihren Wert nimmt."""


@dataclass(frozen=True)
class AlertFilter:
    q: str = ""
    severity: str = ""
    alertname: str = ""
    server: str = ""
    team: str = ""
    claim: str = ""
    show: str = ""
    """„all“: Folgealarme einzeln; ordnet die Liste nur an und schränkt sie nicht ein."""

    @classmethod
    def read(cls, values: Mapping[str, str]) -> AlertFilter:
        found = {
            f.name: " ".join(values.get(f.name, "").split())[:MAX_VALUE].strip()
            for f in fields(cls)
        }
        if found["claim"] not in CLAIMS:
            found["claim"] = ""
        if found["show"] != SHOW_ALL:
            found["show"] = ""
        return cls(**found)

    @classmethod
    def from_query(cls, text: str) -> AlertFilter:
        """Der Filter aus einem versteckten Feld; Unlesbares heißt „kein Filter“."""
        try:
            return cls.read(dict(parse_qsl(text[:_MAX_QUERY], max_num_fields=20)))
        except ValueError:
            return cls()

    @property
    def query(self) -> str:
        return urlencode({f.name: v for f in fields(self) if (v := getattr(self, f.name))})

    @property
    def active(self) -> bool:
        return replace(self, show="") != AlertFilter()

    def path(self, page: str, **changed: str) -> str:
        """Die Seite mit diesem Filter, etwa ``/?team=Basis``."""
        query = replace(self, **changed).query
        return f"{page}?{query}" if query else page

    def matches(self, alert: Alert, username: str) -> bool:
        def same(wanted: str, value: str) -> bool:
            return not wanted or wanted.casefold() == value.casefold()

        if not (
            same(self.severity, alert.severity)
            and same(self.alertname, alert.name)
            and same(self.server, alert.labels.get("server", ""))
            and same(self.team, alert.labels.get(TEAM_LABEL, ""))
        ):
            return False
        if self.claim == CLAIM_NONE and alert.claimed_by:
            return False
        if self.claim == CLAIM_ME and alert.claimed_by != username:
            return False
        if self.claim == CLAIM_OTHERS and alert.claimed_by in ("", username):
            return False
        if not self.q:
            return True
        texts = [alert.summary, alert.annotations.get("hint", ""), alert.name]
        texts += [alert.labels.get(name, "") for name in _OBJECTS]
        haystack = "\n".join(texts).casefold()
        return all(word in haystack for word in self.q.casefold().split())


@dataclass(frozen=True)
class Hit:
    """Eine Zeile der Liste: Alarm mit seinen Folgealarmen."""

    alert: Alert
    followers: Sequence[Alert] = ()
    direct: bool = True
    """Der Alarm selbst passt; sonst steht er nur als Ursache eines Treffers da."""
    found: frozenset[str] = frozenset()
    """Fingerabdrücke der Folgealarme, die zum Filter passen (nur mit aktivem Filter)."""


def apply(groups: Iterable[AlertGroup], wanted: AlertFilter, username: str) -> list[Hit]:
    if not wanted.active:
        return [Hit(g.alert, g.followers) for g in groups]
    hits: list[Hit] = []
    for g in groups:
        direct = wanted.matches(g.alert, username)
        found = frozenset(f.fingerprint for f in g.followers if wanted.matches(f, username))
        if direct or found:
            # Treffer zuerst, sonst in der Reihenfolge der Liste.
            followers = sorted(g.followers, key=lambda f: f.fingerprint not in found)
            hits.append(Hit(g.alert, followers, direct, found))
    return hits


@dataclass(frozen=True)
class Choices:
    """Einträge der Auswahllisten, nur aus Alarmen, die der Benutzer sieht."""

    severities: tuple[str, ...]
    alertnames: tuple[str, ...]
    servers: tuple[str, ...]
    teams: tuple[str, ...]


def choices(alerts: Iterable[Alert], wanted: AlertFilter) -> Choices:
    """``alerts`` sind die sichtbaren Alarme der Seite samt Folgealarmen. Die gerade gewählten
    Werte bleiben in der Liste, auch wenn ihr letzter Alarm eben geendet hat."""
    shown = [a for a in alerts if a.name != PARENT_DOWN]

    def collect(chosen: str, values: Iterable[str]) -> tuple[str, ...]:
        found: dict[str, str] = {}
        for value in (*values, chosen):
            if value:
                found.setdefault(value.casefold(), value)
        return tuple(found[key] for key in sorted(found))

    return Choices(
        severities=collect(wanted.severity, (a.severity for a in shown)),
        alertnames=collect(wanted.alertname, (a.name for a in shown)),
        servers=collect(wanted.server, (a.labels.get("server", "") for a in shown)),
        teams=collect(wanted.team, (a.labels.get(TEAM_LABEL, "") for a in shown)),
    )

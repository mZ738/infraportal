"""Geltungsbereich einer Wartung (seit 4.6.0): ein Server, alle Server oder ein Sachgebiet.

Eine Wartung ist im Alertmanager eine Stummschaltung. Wofür sie gilt, steht allein in ihren
Matchern; dieses Modul schreibt und liest sie, damit die einmalige Wartung, die Wartungsfenster
und der Verfügbarkeitsbericht dasselbe darunter verstehen:

* **ein Server**: ``server="<Name>"`` (wie seit 3.0.0),
* **alle Server**: ``server=~".+"``, also jeder Alarm, der einen Server nennt, auch der eines
  Servers, der erst später dazukommt,
* **ein Sachgebiet**: ``server=~".+"`` und ``sachgebiet=~"(?i:<Name>)"``.

Für das Sachgebiet zählt das Label ``sachgebiet``, das jeder Alarm eines Servers vom Portal
bekommt (Sachgebiet des Servers, seit 3.44.0). Der Alertmanager prüft die Matcher bei jedem
Alarm neu: Wechselt ein Server das Sachgebiet oder kommt einer dazu, gilt die schon angelegte
Stummschaltung für ihn, sobald seine Alarme das neue Label tragen (nächster Abgleich und
nächste Abfrage durch Prometheus). Eine Liste von Servernamen als regulärer Ausdruck bräuchte
dafür ein Nachziehen und wüchse mit der Zahl der Server. Ohne Groß-/Kleinschreibung, weil das
Portal Sachgebiete überall so vergleicht.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass

from ..team_term import TERM
from ..teams import MAX_TEAM_LENGTH

SCOPE_SERVER = "server"
SCOPE_ALL = "all"
SCOPE_TEAM = "team"

CHOICE_ALL = "@all"
"""Wert der Auswahl „Alle Server“ im Feld „Server“ der Formulare."""
CHOICE_TEAM = "@team:"
"""Vorsatz der Auswahl „Sachgebiet …“; ein Server gleichen Namens hat Vorrang."""

SERVER_LABEL = "server"
TEAM_LABEL = "sachgebiet"
ANY_SERVER = ".+"
_TEAM_OPEN, _TEAM_CLOSE = "(?i:", ")"
_SPECIAL = frozenset("\\.+*?()|[]{}^$")
"""Zeichen mit Bedeutung in einem regulären Ausdruck des Alertmanagers (RE2)."""

NOT_IN_LIST = "Bitte einen Server aus der Liste wählen."


def escape(text: str) -> str:
    """Text wörtlich in einem regulären Ausdruck des Alertmanagers."""
    return "".join(f"\\{char}" if char in _SPECIAL else char for char in text)


def _unescape(pattern: str) -> str | None:
    """Umkehrung von :func:`escape`; None, wenn das Muster mehr ist als wörtlicher Text."""
    found: list[str] = []
    chars = iter(pattern)
    for char in chars:
        if char == "\\":
            following = next(chars, None)
            if following is None or following not in _SPECIAL:
                return None
            found.append(following)
        elif char in _SPECIAL:
            return None
        else:
            found.append(char)
    return "".join(found)


@dataclass(frozen=True)
class Scope:
    """Wofür eine Wartung gilt."""

    kind: str
    server: str = ""
    team: str = ""

    @property
    def broad(self) -> bool:
        """Gilt für mehrere Server (alle oder ein Sachgebiet)."""
        return self.kind != SCOPE_SERVER

    @property
    def title(self) -> str:
        """Für Listen und das Änderungsprotokoll: Servername, „alle Server“, „Sachgebiet X“."""
        if self.kind == SCOPE_ALL:
            return "alle Server"
        if self.kind == SCOPE_TEAM:
            return f"{TERM.one} {self.team}"
        return self.server

    @property
    def choice(self) -> str:
        """Wert im Feld „Server“ der Formulare."""
        if self.kind == SCOPE_ALL:
            return CHOICE_ALL
        if self.kind == SCOPE_TEAM:
            return f"{CHOICE_TEAM}{self.team}"
        return self.server

    def matchers(self) -> tuple[dict[str, str], tuple[str, ...]]:
        """Matcher der Stummschaltung und die Namen derer, die reguläre Ausdrücke sind."""
        if self.kind == SCOPE_ALL:
            return {SERVER_LABEL: ANY_SERVER}, (SERVER_LABEL,)
        if self.kind == SCOPE_TEAM:
            if not self.team or len(self.team) > MAX_TEAM_LENGTH:
                raise ValueError(f"{TERM.one} fehlt oder ist zu lang.")
            pattern = f"{_TEAM_OPEN}{escape(self.team)}{_TEAM_CLOSE}"
            return {SERVER_LABEL: ANY_SERVER, TEAM_LABEL: pattern}, (SERVER_LABEL, TEAM_LABEL)
        return {SERVER_LABEL: self.server}, ()

    def covers(self, server: str, team: str) -> bool:
        """Gilt die Wartung für diesen Server mit diesem Sachgebiet?"""
        if self.kind == SCOPE_ALL:
            return True
        if self.kind == SCOPE_TEAM:
            return bool(team.strip()) and team.strip().casefold() == self.team.casefold()
        return server.casefold() == self.server.casefold()


def from_matchers(matchers: Sequence[tuple[str, str, bool]]) -> Scope | None:
    """Geltungsbereich einer Stummschaltung; None, wenn sie keine Wartung ist (Quittierung
    eines Alarms, von Hand im Alertmanager angelegt mit anderen Matchern)."""
    found = {name: (value, regex) for name, value, regex in matchers}
    if len(found) != len(matchers) or SERVER_LABEL not in found:
        return None
    server, server_regex = found[SERVER_LABEL]
    if len(found) == 1:
        if not server_regex:
            return Scope(SCOPE_SERVER, server=server) if server else None
        return Scope(SCOPE_ALL) if server == ANY_SERVER else None
    if len(found) != 2 or TEAM_LABEL not in found or not server_regex or server != ANY_SERVER:
        return None
    pattern, team_regex = found[TEAM_LABEL]
    if not (team_regex and pattern.startswith(_TEAM_OPEN) and pattern.endswith(_TEAM_CLOSE)):
        return None
    team = _unescape(pattern[len(_TEAM_OPEN) : -len(_TEAM_CLOSE)])
    return Scope(SCOPE_TEAM, team=team) if team else None


def concerns(
    matchers: Sequence[tuple[str, str, bool]],
    servers: Collection[str],
    allows: Callable[[str], bool],
) -> bool:
    """Seit 4.7.0: Betrifft die Stummschaltung jemanden, der nur ``servers`` sieht und für den
    ``allows`` die eigenen Sachgebiete erkennt?

    * Wartung für alle Server oder ein Sachgebiet: ja (sichtbar, aber nicht änderbar, wie seit
      4.6.0; auch die eines fremden Sachgebiets).
    * Sonst zählen die Matcher, die sie auf einen Server oder ein Sachgebiet festlegen:
      ``server="<Name>"`` und ``sachgebiet="<Name>"`` (oder ``sachgebiet=~"(?i:<Name>)"``).
      Jeder davon muss passen, mindestens einen muss es geben. Eine Quittierung trägt alle
      Labels ihres Alarms, also beide.
    * Alles andere (nur ``alertname``, ein regulärer Ausdruck über mehrere Server) hat keinen
      erkennbaren Bezug: nein.
    """
    scope = from_matchers(matchers)
    if scope is not None and scope.broad:
        return True
    known = {name.casefold() for name in servers}
    related = False
    for name, value, regex in matchers:
        if name == SERVER_LABEL and not regex:
            if value.casefold() not in known:
                return False
            related = True
        elif name == TEAM_LABEL:
            team: str | None = value
            if regex:
                wrapped = value.startswith(_TEAM_OPEN) and value.endswith(_TEAM_CLOSE)
                team = _unescape(value[len(_TEAM_OPEN) : -len(_TEAM_CLOSE)]) if wrapped else None
                if team is None:
                    continue
            if not allows(team):
                return False
            related = True
    return related


def distinct_teams(teams: Iterable[str]) -> list[str]:
    """Sachgebiete ohne Dopplung in der Groß-/Kleinschreibung, sortiert."""
    found: dict[str, str] = {}
    for team in sorted(t.strip() for t in teams if t.strip()):
        found.setdefault(team.casefold(), team)
    return sorted(found.values(), key=str.casefold)


def wants_broad(choice: str, servers: Collection[str]) -> bool:
    """Meint die Auswahl „alle Server“ oder ein Sachgebiet (und keinen Server dieses Namens)?"""
    value = choice.strip()
    return value not in servers and (value == CHOICE_ALL or value.startswith(CHOICE_TEAM))


def resolve(choice: str, servers: Collection[str], teams: Sequence[str]) -> Scope:
    """Auswahl im Feld „Server“ → Geltungsbereich; ``ValueError`` mit dem Text für das Feld.

    Ein Sachgebiet gilt nur, wenn es Server damit gibt (``teams``); geschrieben wird es so, wie
    es dort steht.
    """
    value = choice.strip()
    if value in servers:
        return Scope(SCOPE_SERVER, server=value)
    if value == CHOICE_ALL:
        return Scope(SCOPE_ALL)
    if value.startswith(CHOICE_TEAM):
        wanted = value[len(CHOICE_TEAM) :].strip().casefold()
        for team in teams:
            if team.casefold() == wanted:
                return Scope(SCOPE_TEAM, team=team)
    raise ValueError(NOT_IN_LIST)

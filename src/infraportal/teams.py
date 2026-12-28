"""Sachgebiet an den Einträgen: Pflichtmeldung und Zuordnungsregeln (seit 3.45.0).

Eingeschränkte Benutzer sehen nur
Einträge ihrer Sachgebiete; dafür braucht jeder Eintrag eines. Was von Hand angelegt wird, bekommt
es im Formular (Pflicht). Was automatisch hereinkommt (Automic-Jobs, SAP-Systeme, Push-Prüfungen),
bekommt es über Zuordnungsregeln „Muster = Sachgebiet“ je Anwendung: Platzhalter ``*``, kein
Regex, Groß-/Kleinschreibung egal, die erste passende Regel gewinnt.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .team_term import TERM

MAX_TEAM_LENGTH = 200
MAX_RULES = 200
NEWLINE = chr(10)


def team_param(query: Mapping[str, str]) -> str:
    """``?team=`` einer Adresse. Bis 4.x hieß die Angabe ``?sachgebiet=``; sie gilt weiter, denn
    sie steht in Lesezeichen und in verschickten Mails."""
    return query.get("team", query.get("sachgebiet", ""))


def team_required() -> str:
    """Meldung am leeren Pflichtfeld."""
    return f"Bitte das {TERM.one} angeben."


def check_team(raw: str, *, required: bool = True) -> str:
    """Sachgebiet aus einem Formular: eine Zeile, höchstens 200 Zeichen, Pflicht."""
    team = " ".join(raw.split())
    if len(team) > MAX_TEAM_LENGTH:
        raise ValueError(f"{TERM.one} darf höchstens {MAX_TEAM_LENGTH} Zeichen lang sein")
    if required and not team:
        raise ValueError(team_required())
    from . import teamscope  # hier, weil teamscope dieses Modul importiert

    teamscope.check_allowed(team)
    return team


class TeamRuleError(ValueError):
    """Eine Zeile der Zuordnungsregeln ist nicht lesbar; die Meldung nennt die Zeile."""


@dataclass(frozen=True)
class TeamRule:
    pattern: str
    team: str
    _regex: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        parts = (re.escape(part) for part in self.pattern.split("*"))
        object.__setattr__(self, "_regex", re.compile(".*".join(parts), re.IGNORECASE))

    def matches(self, name: str) -> bool:
        return self._regex.fullmatch(name.strip()) is not None

    @property
    def text(self) -> str:
        return f"{self.pattern} = {self.team}"


def parse_rules(lines: Iterable[str]) -> tuple[TeamRule, ...]:
    """Zeilen „Muster = Sachgebiet“; leere Zeilen zählen nicht."""
    rules: list[TeamRule] = []
    for number, raw in enumerate(lines, start=1):
        line = " ".join(raw.split())
        if not line:
            continue
        pattern, sep, team = line.partition("=")
        pattern, team = pattern.strip(), team.strip()
        if not sep or not pattern or not team:
            raise TeamRuleError(f"Zeile {number}: „Muster = {TERM.one}“ erwartet")
        if len(team) > MAX_TEAM_LENGTH or len(pattern) > MAX_TEAM_LENGTH:
            raise TeamRuleError(f"Zeile {number}: höchstens {MAX_TEAM_LENGTH} Zeichen je Seite")
        rules.append(TeamRule(pattern, team))
    if len(rules) > MAX_RULES:
        raise TeamRuleError(f"höchstens {MAX_RULES} Regeln")
    return tuple(rules)


def parse_rule_setting(raw: str | None) -> tuple[TeamRule, ...]:
    """Wert einer Listen-Einstellung: gespeichert mit Komma, im Formular eine Zeile je Regel."""
    return parse_rules((raw or "").replace(NEWLINE, ",").split(","))


def team_for(rules: Sequence[TeamRule], name: str) -> str:
    """Sachgebiet der ersten passenden Regel, sonst leer."""
    for rule in rules:
        if rule.matches(name):
            return rule.team
    return ""

"""Sachgebiet: Zuordnungsregeln und Pflichtmeldung (seit 3.45.0)."""

from __future__ import annotations

import pytest

from infraportal.teams import TeamRuleError, parse_rule_setting, parse_rules, team_for


def test_first_matching_rule_wins_without_regex_and_case() -> None:
    rules = parse_rules(["FI_* = Finanzen", "*_HR_* = Personal", "* = Betrieb"])
    assert team_for(rules, "fi_monatsabschluss") == "Finanzen"
    assert team_for(rules, "X_HR_LOHN") == "Personal"
    assert team_for(rules, "SONST") == "Betrieb"
    # Punkte und Klammern gelten wörtlich, nicht als Regex.
    dots = parse_rules(["H.1 = Team A"])
    assert team_for(dots, "H.1") == "Team A"
    assert team_for(dots, "HX1") == ""


def test_setting_is_stored_with_commas_and_entered_with_lines() -> None:
    newline = chr(10)
    assert parse_rule_setting(f"A* = X{newline}B* = Y") == parse_rule_setting("A* = X,B* = Y")
    assert parse_rule_setting("") == ()
    assert parse_rule_setting(None) == ()


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        (["ohne Gleichheitszeichen"], "Zeile 1"),
        (["= Leer"], "Zeile 1"),
        (["", "A* ="], "Zeile 2"),
        ([f"A = {'x' * 201}"], "höchstens 200 Zeichen"),
        ([f"A{n} = X" for n in range(201)], "höchstens 200 Regeln"),
    ],
)
def test_unreadable_rules_name_the_line(lines: list[str], message: str) -> None:
    with pytest.raises(TeamRuleError, match=message):
        parse_rules(lines)

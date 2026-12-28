"""Seit 3.33.0: Gegenstück als Freitext, wenn IP oder Netz unbekannt sind.

Netze können auch Freitext sein, weil die IPs nicht immer bekannt sind, mit einem Schalter am
Feld. Ohne Haken bleibt die strenge Prüfung, damit ein Tippfehler in einer
Adresse nicht still als Freitext gespeichert wird.
"""

from __future__ import annotations

import ipaddress

import pytest

from infraportal.firewall.repository import Repository
from infraportal.firewall.validation import MAX_PEER_TEXT, RuleInput, is_address

from .conftest import (
    PrefixedClient,
    add_rule,
    create_server,
    server_id_from,
    valid_rule,
    valid_server,
)

TEXT = "Netz Standort Nord"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10.0.20.7", True),
        ("10.0.20.0/24", True),
        ("2001:db8::/48", True),
        (TEXT, False),
        ("Netz A/B", False),
        ("10.0.20", False),
        ("", False),
    ],
)
def test_is_address(value: str, expected: bool) -> None:
    assert is_address(value) is expected


def test_free_text_needs_the_switch() -> None:
    """Ohne Haken wird Text wie bisher abgelehnt."""
    with pytest.raises(ValueError, match=r"keine gültige IP-Adresse.*Haken"):
        RuleInput(peer=TEXT, ports="443").validated("10.0.10.5")
    rule = RuleInput(peer=f"  {TEXT}  ", peer_unknown="1", ports="443").validated("10.0.10.5")
    assert rule.peer == TEXT


@pytest.mark.parametrize(
    ("peer", "message"),
    [
        ("", "bitte beschreiben"),
        ("10.0.20.0/24", "Haken"),
        ("10.0.10.5", "Haken"),
        ("x" * (MAX_PEER_TEXT + 1), "höchstens"),
    ],
)
def test_free_text_rejects(peer: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        RuleInput(peer=peer, peer_unknown="1", ports="443").validated("10.0.10.5")


def test_free_text_works_with_an_ipv6_server() -> None:
    rule = RuleInput(peer=TEXT, peer_unknown="1", ports="443").validated("2001:db8::6")
    assert rule.peer == TEXT


def test_repository_keeps_free_text_out_of_the_network_logic(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(), user)
    repository.add_rule(server_id, valid_rule(peer=TEXT, peer_unknown="1"), user)
    repository.add_rule(server_id, valid_rule(peer="Netz A/B", peer_unknown="1"), user)
    repository.add_rule(server_id, valid_rule(peer="10.0.20.0/24"), user)
    rules = {rule.peer: rule for rule in repository.list_rules(server_id)}
    assert rules[TEXT].peer_is_text
    assert rules[TEXT].as_input().peer_unknown == "1"
    assert not rules["10.0.20.0/24"].peer_is_text
    assert rules["10.0.20.0/24"].as_input().peer_unknown == ""

    # Die Suche nach einem Netz findet nur die Regel mit Adresse (der Server selbst liegt woanders).
    _, matches = repository.search_by_network(ipaddress.ip_network("10.0.20.0/24"))
    assert [match.rule.peer for match in matches] == ["10.0.20.0/24"]
    # Auch das Netz, das alles enthält, lässt den Freitext aus.
    _, matches = repository.search_by_network(ipaddress.ip_network("0.0.0.0/0"))
    assert len(matches) == 3  # über die Adresse des Servers, nicht über das Gegenstück

    # Ein anderer Server: „Regeln, die ihn betreffen“ stolpert nicht über „Netz A/B“.
    other_id = repository.create_server(
        valid_server(name="web02", ip_address="10.0.20.9", network="10.0.20.0/24"), user
    )
    other = repository.get_server(other_id)
    assert other is not None
    direct, via_network = repository.rules_referencing(other)
    assert direct == []
    assert [match.rule.peer for match in via_network] == ["10.0.20.0/24"]


def test_the_ip_version_may_change_with_only_free_text(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(), user)
    repository.add_rule(server_id, valid_rule(peer=TEXT, peer_unknown="1"), user)
    ipv6 = valid_server(ip_address="2001:db8::6", network="2001:db8::/64")
    assert repository.update_server(server_id, ipv6)
    assert [rule.peer for rule in repository.list_rules(server_id)] == [TEXT]


def test_the_editor_saves_and_shows_free_text(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    # Ohne Haken: Fehler am Feld, nichts gespeichert, die Eingabe bleibt.
    refused = add_rule(logged_in, server_id, peer=TEXT)
    assert refused.status_code == 400
    assert f'value="{TEXT}"' in refused.text
    assert "Noch keine Regeln" in logged_in.get(f"/servers/{server_id}").text

    saved = add_rule(logged_in, server_id, peer=TEXT, peer_unknown="1", description="Zugriff")
    assert saved.status_code == 303
    detail = logged_in.get(f"/servers/{server_id}").text
    assert f'<span class="peer-text">{TEXT}</span>' in detail
    assert ">IP unbekannt</span>" in detail

    editor = logged_in.get(f"/servers/{server_id}/rules/edit").text
    assert 'name="rule-0-peer_unknown" value="1" data-peer-unknown checked' in editor
    # Die leeren Zeilen für neue Regeln haben den Haken nicht.
    assert 'name="rule-1-peer_unknown" value="1" data-peer-unknown>' in editor

    # Die Textsuche findet den Server über den Namen im Gegenstück; der Export enthält ihn.
    assert "web01" in logged_in.get("/", params={"q": "Standort Nord"}).text
    assert "Keine Treffer" in logged_in.get("/", params={"q": "Standort Süd"}).text
    assert TEXT in logged_in.get("/export/rules.csv").text

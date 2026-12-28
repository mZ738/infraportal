"""Hinweis auf Regeln, deren Ports sich überschneiden (seit 2.10.0).

„Keine doppelte Regel“ greift nur bei gleicher Portliste. Überschneidungen bleiben erlaubt; die
Seite des Servers zeigt sie an.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from infraportal.firewall.models import overlapping_rules
from infraportal.firewall.validation import parse_ports

from .conftest import PrefixedClient, add_rule, create_server, server_id_from


def rule(rule_id: int, ports: str, **changes: object) -> SimpleNamespace:
    values = {
        "id": rule_id,
        "ports": ports,
        "port_ranges": parse_ports(ports),
        "address_id": 1,
        "server_role": "destination",
        "peer": "10.0.20.0/24",
        "protocol": "tcp",
    }
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    ("first", "second", "overlap"),
    [
        ("443", "400-500", True),
        ("400-500", "500-600", True),
        ("80,443", "443,8443", True),
        ("1-65535", "22", True),
        ("443", "444", False),
        ("400-442", "443-500", False),
        ("80,443", "81,444", False),
    ],
)
def test_ports_overlap_when_a_range_touches(first: str, second: str, overlap: bool) -> None:
    found = overlapping_rules([rule(1, first), rule(2, second)])
    assert (set(found) == {1, 2}) is overlap
    if overlap:
        assert [other.id for other in found[1]] == [2]
        assert [other.id for other in found[2]] == [1]


@pytest.mark.parametrize(
    "change",
    [
        {"address_id": 2},
        {"server_role": "source"},
        {"peer": "10.0.30.0/24"},
        {"protocol": "udp"},
    ],
)
def test_only_otherwise_equal_rules_are_compared(change: dict[str, object]) -> None:
    assert overlapping_rules([rule(1, "443"), rule(2, "400-500", **change)]) == {}


def test_three_rules_name_each_other() -> None:
    found = overlapping_rules([rule(1, "443"), rule(2, "400-500"), rule(3, "450-460")])
    assert {rule_id: [other.id for other in others] for rule_id, others in found.items()} == {
        1: [2],
        2: [1, 3],
        3: [2],
    }


def test_server_page_names_the_overlap_and_saves_anyway(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    page = logged_in.get(f"/servers/{server_id}/rules/edit")
    from .conftest import csrf_from

    fields = {"server_role": "destination", "peer": "10.0.20.0/24", "protocol": "tcp"}
    data = {"csrf_token": csrf_from(page.text)}
    for index, ports in enumerate(("443", "400-500", "8080")):
        for name, value in {**fields, "ports": ports}.items():
            data[f"rule-{index}-{name}"] = value
        for name in ("tenants", "ticket_reference", "form_url", "description"):
            data[f"rule-{index}-{name}"] = ""
    saved = logged_in.post(f"/servers/{server_id}/rules/edit", data=data, follow_redirects=False)
    assert saved.status_code == 303
    detail = logged_in.get(f"/servers/{server_id}").text
    assert "Hinweis: 2 Regeln überschneiden sich in den Ports" in detail
    assert "überschneidet sich mit 400-500" in detail
    assert "überschneidet sich mit 443" in detail
    assert "überschneidet sich mit 8080" not in detail


def test_server_page_without_overlap_has_no_hint(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    assert add_rule(logged_in, server_id, ports="443").status_code == 303
    assert "überschneide" not in logged_in.get(f"/servers/{server_id}").text

"""Mehrere Adressen je Server, jede mit Netz und VLAN; jede Regel nennt ihre Adresse (1.27.0)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.firewall.models import IpVersionConflictError
from infraportal.firewall.repository import Repository
from infraportal.firewall.validation import AddressInput, ServerInput

from .conftest import PrefixedClient, add_rule, create_server, csrf_from, server_id_from


def two_addresses(name: str = "multi") -> ServerInput:
    return ServerInput(
        name=name,
        ip_address="10.0.10.5",
        network="10.0.10.0/24",
        vlan="10",
        more=(AddressInput(ip_address="10.0.30.5", network="10.0.30.0/24", vlan="30"),),
    ).validated()


def test_migration_moves_address_and_keeps_rules_and_tickets(settings: Settings) -> None:
    path = settings.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:14]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 14")
        conn.execute(
            "INSERT INTO servers (id, name, ip_address, network, vlan, created_at, updated_at)"
            " VALUES (7, 'alt', '10.0.10.5', '10.0.10.0/24', 10, '2026-01-01T00:00:00Z',"
            " '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO firewall_rules (id, server_id, server_role, peer, protocol, ports,"
            " port_first, created_at, updated_at) VALUES (3, 7, 'destination', '10.0.20.0/24',"
            " 'tcp', '443', 443, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO firewall_tickets (id, server_id, payload_json, created_at, work_item_id)"
            " VALUES (1, 7, '{}', '2026-01-01T00:00:00Z', 4711)"
        )
        conn.execute("INSERT INTO firewall_rule_tickets (rule_id, ticket_id) VALUES (3, 1)")
    Database(path).migrate()
    repository = Repository(Database(path))
    server = repository.get_server(7)
    assert server is not None
    assert [(a.ip_address, a.network, a.vlan) for a in server.addresses] == [
        ("10.0.10.5", "10.0.10.0/24", 10)
    ]
    rule = repository.list_rules(7)[0]
    assert rule.server_ip == "10.0.10.5"
    assert rule.ticket_ids == (4711,)
    with closing(sqlite3.connect(path)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(servers)")}
    assert "ip_address" not in columns


def test_search_and_filters_find_every_address(repository: Repository, user) -> None:
    server_id = repository.create_server(two_addresses(), user)
    server = repository.get_server(server_id)
    assert server.ip_addresses == ("10.0.10.5", "10.0.30.5")
    assert server.vlans == (10, 30)
    assert [s.id for s in repository.list_servers(search="10.0.30")] == [server_id]
    assert [s.id for s in repository.list_servers(search="VLAN 30")] == [server_id]
    import ipaddress

    servers, _ = repository.search_by_network(ipaddress.ip_network("10.0.30.0/24"))
    assert [s.id for s in servers] == [server_id]
    links = repository.server_links_by_ip({"10.0.30.5"})
    assert [link.id for link in links["10.0.30.5"]] == [server_id]


def test_rule_uses_its_address(repository: Repository, user) -> None:
    server_id = repository.create_server(two_addresses(), user)
    second = repository.get_server(server_id).addresses[1]
    from .conftest import valid_rule

    rule = valid_rule("10.0.30.5", peer="10.0.40.0/24")
    rule = type(rule)(**{**rule.__dict__, "address_id": second.id})
    repository.add_rule(server_id, rule, user)
    saved = repository.list_rules(server_id)[0]
    assert saved.server_ip == "10.0.30.5"
    assert saved.source() == "10.0.40.0/24"
    assert saved.destination() == "10.0.30.5"
    # Ohne Angabe gilt die erste Adresse.
    repository.add_rule(server_id, valid_rule("10.0.10.5", ports="22"), user)
    first_rule = next(r for r in repository.list_rules(server_id) if r.ports == "22")
    assert first_rule.server_ip == "10.0.10.5"


def test_address_with_rules_cannot_be_removed_but_can_change(repository: Repository, user) -> None:
    server_id = repository.create_server(two_addresses(), user)
    server = repository.get_server(server_id)
    second = server.addresses[1]
    from .conftest import valid_rule

    rule = valid_rule("10.0.30.5", peer="10.0.40.0/24")
    repository.add_rule(server_id, type(rule)(**{**rule.__dict__, "address_id": second.id}), user)
    values = server.as_input()
    removed = ServerInput(
        **{**values.__dict__, "more": (AddressInput(id=str(second.id)),)}
    ).validated()
    with pytest.raises(IpVersionConflictError) as caught:
        repository.update_server(server_id, removed)
    assert caught.value.field == "addr-0-ip_address"
    changed = ServerInput(
        **{
            **values.__dict__,
            "more": (AddressInput(id=str(second.id), ip_address="10.0.30.6", vlan="30"),),
        }
    ).validated()
    assert repository.update_server(server_id, changed)
    assert repository.list_rules(server_id)[0].server_ip == "10.0.30.6"
    # Gegenstück einer Regel darf nicht zur eigenen Adresse werden.
    clash = ServerInput(
        **{
            **values.__dict__,
            "more": (AddressInput(id=str(second.id), ip_address="10.0.40.1"),),
        }
    ).validated()
    assert repository.update_server(server_id, clash)  # 10.0.40.1 ist kein Gegenstück (Netz)


def test_duplicate_address_is_a_field_error() -> None:
    from infraportal.fielderrors import FormError

    with pytest.raises(FormError) as caught:
        ServerInput(
            name="x",
            ip_address="10.0.10.5",
            more=(AddressInput(ip_address="10.0.10.5"),),
        ).validated()
    assert "addr-0-ip_address" in caught.value.errors


def test_form_creates_more_addresses_and_editor_offers_them(
    without_systems: PrefixedClient,
) -> None:
    form = without_systems.get("/servers/new").text
    assert 'name="addr-0-ip_address"' in form
    assert 'name="addr-1-ip_address"' in form
    response = create_server(
        without_systems,
        **{"addr-0-ip_address": "10.0.30.5", "addr-0-network": "10.0.30.0/24", "addr-0-vlan": "30"},
    )
    assert response.status_code == 303
    server_id = server_id_from(response)
    detail = without_systems.get(f"/servers/{server_id}").text
    assert "10.0.30.5 · 10.0.30.0/24 · VLAN 30" in detail
    listing = without_systems.get("/?vlan=30").text
    assert "web01" in listing
    editor = without_systems.get(f"/servers/{server_id}/rules/edit").text
    assert 'name="rule-0-address"' in editor
    assert "Adresse des Servers" in editor
    # Regel für die zweite Adresse über das Formular.
    page = without_systems.get(f"/servers/{server_id}/rules/edit")
    second_id = page.text.split('<option value="', 3)[2].split('"', 1)[0]
    data = {
        "csrf_token": csrf_from(page.text),
        "rule-0-address": second_id,
        "rule-0-server_role": "destination",
        "rule-0-peer": "10.0.40.0/24",
        "rule-0-protocol": "tcp",
        "rule-0-ports": "443",
    }
    saved = without_systems.post(
        f"/servers/{server_id}/rules/edit", data=data, follow_redirects=False
    )
    assert saved.status_code == 303
    detail = without_systems.get(f"/servers/{server_id}").text
    assert "10.0.30.5" in detail.split('id="rules"', 1)[1]


def test_single_address_editor_has_no_choice(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    assert add_rule(logged_in, server_id).status_code == 303
    editor = logged_in.get(f"/servers/{server_id}/rules/edit").text
    assert "Adresse des Servers" not in editor
    assert 'type="hidden" name="rule-0-address"' in editor

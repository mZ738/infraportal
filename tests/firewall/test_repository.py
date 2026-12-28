from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.firewall.models import (
    DuplicateRuleError,
    DuplicateServerError,
    IpVersionConflictError,
)
from infraportal.firewall.repository import Repository
from infraportal.firewall.validation import ServerRole
from infraportal.repository import Repository as UserRepository

from .conftest import TEST_PASSWORD, valid_rule, valid_server


@pytest.fixture
def user(settings: Settings):
    return UserRepository(Database(settings.database_path)).create_user("ops", TEST_PASSWORD)


def test_server_crud(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(description="Postgres"), user)
    server = repository.get_server(server_id)
    assert server is not None
    assert (server.name, server.ip_address, server.network) == ("db01", "10.0.10.6", "10.0.10.0/24")
    assert server.created_by == "ops"
    assert server.rule_count == 0

    assert repository.update_server(server_id, valid_server(name="db02", ip_address="10.0.10.7"))
    updated = repository.get_server(server_id)
    assert updated is not None
    assert (updated.name, updated.ip_address) == ("db02", "10.0.10.7")

    assert repository.delete_server(server_id)
    assert repository.get_server(server_id) is None
    assert not repository.delete_server(server_id)
    assert not repository.update_server(server_id, valid_server())


def test_server_name_is_unique_case_insensitive(repository: Repository, user) -> None:
    first = repository.create_server(valid_server(name="db01"), user)
    with pytest.raises(DuplicateServerError, match="existiert bereits"):
        repository.create_server(valid_server(name="DB01"), user)
    other = repository.create_server(valid_server(name="db02"), user)
    with pytest.raises(DuplicateServerError):
        repository.update_server(other, valid_server(name="Db01"))
    assert repository.get_server(first) is not None


def test_rules_crud_and_order(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(), user)
    incoming = repository.add_rule(server_id, valid_rule(ports="5432"), user)
    outgoing = repository.add_rule(
        server_id, valid_rule(server_role="source", peer="10.0.30.1", ports="53"), user
    )
    rules = repository.list_rules(server_id)
    assert [rule.id for rule in rules] == [outgoing, incoming]
    assert rules[0].server_role is ServerRole.SOURCE
    assert rules[0].source("10.0.10.6") == "10.0.10.6"
    assert rules[0].destination("10.0.10.6") == "10.0.30.1"
    assert rules[1].source("10.0.10.6") == "10.0.20.0/24"
    assert rules[1].destination("10.0.10.6") == "10.0.10.6"
    assert repository.get_server(server_id).rule_count == 2

    assert repository.update_rule(server_id, incoming, valid_rule(ports="5432-5433"))
    assert repository.get_rule(server_id, incoming).ports == "5432-5433"

    assert repository.delete_rule(server_id, incoming)
    assert repository.get_rule(server_id, incoming) is None
    assert not repository.delete_rule(server_id, incoming)


def test_duplicate_rule_is_rejected(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(), user)
    repository.add_rule(server_id, valid_rule(), user)
    with pytest.raises(DuplicateRuleError):
        repository.add_rule(server_id, valid_rule(), user)
    # Gleiche Werte mit anderer Rolle oder anderem Protokoll sind eine andere Regel.
    repository.add_rule(server_id, valid_rule(server_role="source"), user)
    other = repository.add_rule(server_id, valid_rule(protocol="udp"), user)
    with pytest.raises(DuplicateRuleError):
        repository.update_rule(server_id, other, valid_rule())


def test_rules_are_scoped_to_their_server(repository: Repository, user) -> None:
    first = repository.create_server(valid_server(name="a"), user)
    second = repository.create_server(valid_server(name="b"), user)
    rule_id = repository.add_rule(first, valid_rule(), user)
    assert repository.get_rule(second, rule_id) is None
    assert not repository.update_rule(second, rule_id, valid_rule(ports="1"))
    assert not repository.delete_rule(second, rule_id)
    assert repository.get_rule(first, rule_id).ports == "5432"


def test_deleting_server_deletes_rules(repository: Repository, user, settings) -> None:
    server_id = repository.create_server(valid_server(), user)
    repository.add_rule(server_id, valid_rule(), user)
    repository.delete_server(server_id)
    with closing(sqlite3.connect(settings.database_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM firewall_rules").fetchone()[0] == 0


def test_ip_version_change_is_blocked_by_existing_rules(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(), user)
    ipv6 = valid_server(ip_address="2001:db8::6", network="2001:db8::/64")
    assert repository.update_server(server_id, ipv6)
    assert repository.update_server(server_id, valid_server())

    repository.add_rule(server_id, valid_rule(peer="10.0.10.7"), user)
    with pytest.raises(IpVersionConflictError, match="IP-Version"):
        repository.update_server(server_id, ipv6)
    with pytest.raises(IpVersionConflictError, match="Gegenstück"):
        repository.update_server(server_id, valid_server(ip_address="10.0.10.7"))
    assert repository.get_server(server_id).ip_address == "10.0.10.6"


def test_search(repository: Repository, user) -> None:
    web = repository.create_server(
        valid_server(name="web01", ip_address="10.0.10.5", description="Nginx"), user
    )
    db = repository.create_server(valid_server(name="db01", ip_address="10.0.10.6"), user)
    repository.add_rule(db, valid_rule(peer="192.0.2.0/24", description="Backup_Job"), user)

    def names(term: str) -> list[str]:
        return [server.name for server in repository.list_servers(search=term)]

    assert names("") == ["db01", "web01"]
    assert names("WEB") == ["web01"]
    assert names("10.0.10.5") == ["web01"]
    assert names("nginx") == ["web01"]
    assert names("192.0.2") == ["db01"]
    assert names("backup_job") == ["db01"]
    # LIKE-Platzhalter werden wörtlich gesucht.
    assert names("%") == []
    assert names("Backup%Job") == []
    assert web != db


def test_schema_rejects_invalid_values(repository: Repository, user, settings) -> None:
    server_id = repository.create_server(valid_server(), user)
    with closing(sqlite3.connect(settings.database_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for role, protocol, ports, port_first in (
            ("both", "tcp", "1", 1),
            ("source", "icmp", "1", 1),
            ("source", "tcp", "0", 0),
            ("source", "tcp", "", 1),
            ("source", "tcp", "65536", 65536),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO firewall_rules (server_id, server_role, peer, protocol,"
                    " ports, port_first, created_at, updated_at)"
                    " VALUES (?, ?, '10.0.0.1', ?, ?, ?, 'x', 'x')",
                    (server_id, role, protocol, ports, port_first),
                )


def _network(value: str):
    import ipaddress

    return ipaddress.ip_network(value, strict=False)


@pytest.fixture
def network_setup(repository: Repository, user) -> dict[str, int]:
    """web (10.0.10.5) und db (10.0.10.6) mit Regeln zu verschiedenen Gegenstücken."""
    web = repository.create_server(valid_server(name="web01", ip_address="10.0.10.5"), user)
    db = repository.create_server(valid_server(name="db01", ip_address="10.0.10.6"), user)
    v6 = repository.create_server(
        valid_server(name="v6", ip_address="2001:db8::5", network="2001:db8::/64"), user
    )
    ids = {
        "web_net": repository.add_rule(
            web, valid_rule("10.0.10.5", peer="10.0.20.0/24", ports="443"), user
        ),
        "web_host": repository.add_rule(
            web, valid_rule("10.0.10.5", server_role="source", peer="10.0.20.70", ports="53"), user
        ),
        "db_host": repository.add_rule(db, valid_rule("10.0.10.6", peer="10.0.30.7"), user),
        "v6": repository.add_rule(v6, valid_rule("2001:db8::5", peer="2001:db8:1::/48"), user),
    }
    return {"web": web, "db": db, "v6": v6, **ids}


def test_search_by_network_single_address(repository: Repository, network_setup) -> None:
    servers, matches = repository.search_by_network(_network("10.0.20.7"))
    # 10.0.20.7 liegt in 10.0.20.0/24; 10.0.20.70 ist eine andere Adresse (kein Textvergleich).
    assert [m.rule.id for m in matches] == [network_setup["web_net"]]
    assert [s.name for s in servers] == ["web01"]


def test_search_by_network_overlapping_networks(repository: Repository, network_setup) -> None:
    _, matches = repository.search_by_network(_network("10.0.0.0/16"))
    assert {m.rule.id for m in matches} == {
        network_setup["web_net"],
        network_setup["web_host"],
        network_setup["db_host"],
    }
    # Kleineres Netz innerhalb des Regelnetzes überschneidet sich ebenfalls.
    _, matches = repository.search_by_network(_network("10.0.20.64/26"))
    assert {m.rule.id for m in matches} == {network_setup["web_net"], network_setup["web_host"]}


def test_search_by_network_server_ip(repository: Repository, network_setup) -> None:
    servers, matches = repository.search_by_network(_network("10.0.10.6"))
    assert [s.name for s in servers] == ["db01"]
    assert [m.rule.id for m in matches] == [network_setup["db_host"]]
    assert matches[0].server.name == "db01"


def test_search_by_network_server_without_rules(repository: Repository, user) -> None:
    repository.create_server(valid_server(name="leer", ip_address="10.0.10.9"), user)
    servers, matches = repository.search_by_network(_network("10.0.10.0/24"))
    assert [s.name for s in servers] == ["leer"]
    assert matches == []


def test_search_by_network_ipv6_does_not_mix_versions(
    repository: Repository, network_setup
) -> None:
    servers, matches = repository.search_by_network(_network("2001:db8:1::7"))
    assert [m.rule.id for m in matches] == [network_setup["v6"]]
    assert [s.name for s in servers] == ["v6"]
    assert repository.search_by_network(_network("0.0.0.0/0"))[1][0].server.name == "db01"


def test_rule_matches_order_and_filter(repository: Repository, network_setup) -> None:
    all_matches = repository.rule_matches()
    assert [m.server.name for m in all_matches] == ["db01", "v6", "web01", "web01"]
    # Je Server: ausgehend zuerst.
    assert all_matches[2].rule.id == network_setup["web_host"]
    only_web = repository.rule_matches({network_setup["web"]})
    assert {m.rule.id for m in only_web} == {network_setup["web_net"], network_setup["web_host"]}
    assert repository.rule_matches(set()) == []


def test_server_links_by_ip(repository: Repository, user) -> None:
    first = repository.create_server(valid_server(name="b", ip_address="10.0.10.5"), user)
    second = repository.create_server(valid_server(name="a", ip_address="10.0.10.5"), user)
    links = repository.server_links_by_ip()
    assert [(link.id, link.name) for link in links["10.0.10.5"]] == [(second, "a"), (first, "b")]
    repository.create_server(valid_server(name="c", ip_address="10.0.10.6"), user)
    only = repository.server_links_by_ip(["10.0.10.5", "192.0.2.1"])
    assert set(only) == {"10.0.10.5"}
    assert len(only["10.0.10.5"]) == 2
    assert repository.server_links_by_ip([]) == {}
    assert set(repository.server_links_by_ip()) == {"10.0.10.5", "10.0.10.6"}


def test_rule_matches_with_many_ids(repository: Repository, network_setup) -> None:
    # Mehr IDs als SQLite-Variablen erlaubt (Übergabe als ein JSON-Parameter).
    ids = {network_setup["web"], *range(1_000_000, 1_040_000)}
    assert {m.rule.id for m in repository.rule_matches(ids)} == {
        network_setup["web_net"],
        network_setup["web_host"],
    }


def test_rules_referencing_a_server(repository: Repository, user) -> None:
    web = repository.create_server(valid_server(name="web01", ip_address="10.0.10.5"), user)
    app = repository.create_server(
        valid_server(name="app01", ip_address="10.0.20.7", network=""), user
    )
    other = repository.create_server(
        valid_server(name="mon01", ip_address="10.0.30.9", network=""), user
    )
    v6 = repository.create_server(valid_server(name="v6", ip_address="fd00::1", network=""), user)
    # app01 -> web01 (Gegenstück genau die IP von web01)
    direct = repository.add_rule(
        app, valid_rule("10.0.20.7", server_role="source", peer="10.0.10.5", ports="443"), user
    )
    # mon01 <- Netz von web01 bzw. alles
    in_net = repository.add_rule(other, valid_rule("10.0.30.9", peer="10.0.10.0/24"), user)
    anything = repository.add_rule(
        other, valid_rule("10.0.30.9", peer="0.0.0.0/0", ports="22"), user
    )
    # Nicht betroffen: anderes Netz, andere IP-Version, eigene Regel von web01
    repository.add_rule(other, valid_rule("10.0.30.9", peer="10.0.11.0/24", ports="80"), user)
    repository.add_rule(v6, valid_rule("fd00::1", peer="::/0"), user)
    repository.add_rule(web, valid_rule("10.0.10.5", peer="10.0.10.0/24"), user)

    server = repository.get_server(web)
    assert server is not None
    direct_matches, network_matches = repository.rules_referencing(server)
    assert [(m.server.name, m.rule.id) for m in direct_matches] == [("app01", direct)]
    assert {m.rule.id for m in network_matches} == {in_net, anything}
    assert all(m.server.name == "mon01" for m in network_matches)


def test_server_role_opposite() -> None:
    assert ServerRole.SOURCE.opposite is ServerRole.DESTINATION
    assert ServerRole.DESTINATION.opposite is ServerRole.SOURCE


def test_server_without_network_and_with_vlan(repository: Repository, user) -> None:
    server_id = repository.create_server(valid_server(network="", vlan="20"), user)
    server = repository.get_server(server_id)
    assert (server.network, server.vlan) == ("", 20)
    assert server.as_input().vlan == "20"
    assert repository.update_server(server_id, valid_server(network="10.0.10.0/24", vlan=""))
    updated = repository.get_server(server_id)
    assert (updated.network, updated.vlan) == ("10.0.10.0/24", None)


def test_search_by_vlan_is_exact(repository: Repository, user) -> None:
    repository.create_server(valid_server(name="a", ip_address="10.0.10.1", vlan="20"), user)
    repository.create_server(valid_server(name="b", ip_address="10.0.10.2", vlan="120"), user)
    repository.create_server(valid_server(name="c", ip_address="10.0.10.3"), user)

    def names(term: str) -> list[str]:
        return [server.name for server in repository.list_servers(search=term)]

    for term in ("20", "VLAN 20", "vlan20", " Vlan  20 "):
        assert names(term) == ["a"], term
    assert names("120") == ["b"]
    assert names("VLAN") == []


def test_metadata_fields_are_stored(repository: Repository, user) -> None:
    server_id = repository.create_server(
        valid_server(products="Jira, Confluence", team="Plattform"), user
    )
    rule_id = repository.add_rule(
        server_id,
        valid_rule(
            tenants="Partner A, Partner B",
            ticket_reference="4711",
            form_url="https://forms.example.test/4711",
        ),
        user,
    )
    server = repository.get_server(server_id)
    assert server.product_list == ("Jira", "Confluence")
    assert server.team == "Plattform"
    assert server.as_input().products == "Jira, Confluence"
    rule = repository.get_rule(server_id, rule_id)
    assert rule.tenant_list == ("Partner A", "Partner B")
    assert (rule.ticket_reference, rule.form_url) == ("4711", "https://forms.example.test/4711")
    assert rule.as_input().form_url == "https://forms.example.test/4711"

    assert repository.update_rule(server_id, rule_id, valid_rule(ticket_reference="4712"))
    updated = repository.get_rule(server_id, rule_id)
    assert (updated.ticket_reference, updated.tenants, updated.form_url) == ("4712", "", "")


def test_search_finds_metadata(repository: Repository, user) -> None:
    web = repository.create_server(
        valid_server(name="web01", ip_address="10.0.10.5", products="Jira", team="Plattform"),
        user,
    )
    db = repository.create_server(valid_server(name="db01", ip_address="10.0.10.6"), user)
    repository.add_rule(db, valid_rule(tenants="Musterpartner", ticket_reference="REF-4711"), user)

    def names(term: str) -> list[str]:
        return [server.name for server in repository.list_servers(search=term)]

    assert names("jira") == ["web01"]
    assert names("plattform") == ["web01"]
    assert names("muster") == ["db01"]
    assert names("4711") == ["db01"]
    assert web != db


def test_list_servers_limit_and_count(repository: Repository, user) -> None:
    for i in range(5):
        repository.create_server(
            valid_server(
                name=f"srv{i}", ip_address=f"10.0.10.{i + 10}", team="Netz" if i % 2 else ""
            ),
            user,
        )
    assert [s.name for s in repository.list_servers(limit=2)] == ["srv0", "srv1"]
    assert len(repository.list_servers()) == 5
    assert repository.count_servers() == 5
    assert repository.count_servers(search="Netz") == 2
    assert [s.name for s in repository.list_servers(search="Netz", limit=1)] == ["srv1"]


def test_rule_checked_against_current_server_ip(repository: Repository, user) -> None:
    from infraportal.firewall.models import IpVersionConflictError

    server_id = repository.create_server(valid_server(ip_address="10.0.10.6"), user)
    rule = valid_rule("10.0.10.6", peer="10.0.20.0/24")
    # Zwischen Lesen und Speichern wechselt der Server auf IPv6 (ohne Regeln erlaubt).
    repository.update_server(server_id, valid_server(ip_address="fd00::6", network=""))
    with pytest.raises(IpVersionConflictError, match="andere IP-Version"):
        repository.add_rule(server_id, rule, user)
    same = valid_rule("10.0.10.7", peer="10.0.10.6")
    repository.update_server(server_id, valid_server(ip_address="10.0.10.6"))
    with pytest.raises(IpVersionConflictError, match="Servers selbst"):
        repository.add_rule(server_id, same, user)


def test_migration_keeps_rules_and_ticket_history(tmp_path, monkeypatch) -> None:
    """Regeln und Verlauf aus Version 1.2 überstehen den Umbau auf die Port-Liste."""
    from infraportal import db as db_module

    path = tmp_path / "alt.sqlite3"
    database = db_module.Database(path)
    full = db_module._MIGRATIONS
    monkeypatch.setattr(db_module, "_MIGRATIONS", full[:4])
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO servers (id, name, ip_address, network, created_at, updated_at)"
            " VALUES (1, 'web01', '10.0.0.1', '10.0.0.0/24', 'x', 'x')"
        )
        for rule_id, port_from, port_to in ((1, 443, 443), (2, 8000, 8100)):
            conn.execute(
                "INSERT INTO firewall_rules (id, server_id, server_role, peer, protocol,"
                " port_from, port_to, created_at, updated_at)"
                " VALUES (?, 1, 'source', '10.0.1.1', 'tcp', ?, ?,"
                " '2026-11-06T10:00:00Z', '2026-11-06T10:00:00Z')",
                (rule_id, port_from, port_to),
            )
        conn.execute(
            "INSERT INTO firewall_tickets (id, server_id, work_item_id, payload_json, created_at)"
            " VALUES (1, 1, 4711, '{}', 'x')"
        )
        conn.execute("INSERT INTO firewall_rule_tickets (rule_id, ticket_id) VALUES (2, 1)")

    monkeypatch.setattr(db_module, "_MIGRATIONS", full)
    database.migrate()
    rules = {rule.id: rule for rule in Repository(database).list_rules(1)}
    assert rules[1].ports == "443"
    assert rules[1].ticket_ids == ()
    assert rules[2].ports == "8000-8100"
    assert rules[2].port_first == 8000
    assert rules[2].ticket_ids == (4711,)
    with database.connect() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert "firewall_rule_tickets_alt" not in names
    assert "firewall_rules_neu" not in names
    assert "idx_firewall_rules_peer" in names

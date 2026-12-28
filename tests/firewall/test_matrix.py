"""Kommunikationsmatrix und Netzgraph (seit 3.68.0): firewall/matrix.py und /firewall/matrix."""

from __future__ import annotations

from infraportal.firewall import matrix
from infraportal.firewall.repository import Repository

from .conftest import add_rule, create_server, server_id_from, valid_rule, valid_server


def _setup(repository: Repository, user) -> None:
    web = repository.create_server(
        valid_server(name="web01", ip_address="10.0.10.5", network="10.0.10.0/24", team="Web"),
        user,
    )
    db = repository.create_server(
        valid_server(name="db01", ip_address="10.0.30.9", network="10.0.30.0/24", team="DB"),
        user,
    )
    # web01 spricht mit db01 (bekannter Server), db01 nimmt von einem fremden Netz an.
    repository.add_rule(
        web, valid_rule("10.0.10.5", server_role="source", peer="10.0.30.9", ports="5432"), user
    )
    repository.add_rule(
        web, valid_rule("10.0.10.5", server_role="source", peer="10.0.30.9", ports="6432"), user
    )
    repository.add_rule(
        db, valid_rule("10.0.30.9", server_role="destination", peer="10.0.10.5", ports="9100"), user
    )
    repository.add_rule(
        db,
        valid_rule("10.0.30.9", server_role="destination", peer="192.0.2.0/24", ports="22"),
        user,
    )


def test_by_team(repository: Repository, user) -> None:
    _setup(repository, user)
    result = matrix.build(repository.rule_matches(), repository.list_servers(), matrix.BY_TEAM)
    assert [e.label for e in result.sources] == ["Web", matrix.UNKNOWN]
    assert [e.label for e in result.destinations] == ["DB"]
    # Zwei Regeln bei web01 und eine bei db01 (Gegenstück web01) laufen Web → DB.
    cell = result.cell("t:Web", "t:DB")
    assert cell is not None
    assert cell.count == 3
    assert result.rule_count == 4


def test_by_network_and_server(repository: Repository, user) -> None:
    _setup(repository, user)
    servers = repository.list_servers()
    by_net = matrix.build(repository.rule_matches(), servers, matrix.BY_NETWORK)
    assert {e.label for e in by_net.sources} == {"10.0.10.0/24", "192.0.2.0/24"}
    by_server = matrix.build(repository.rule_matches(), servers, matrix.BY_SERVER)
    assert {e.label for e in by_server.sources} == {"web01", "192.0.2.0/24"}
    assert by_server.sources[0].server_id is not None


def test_cell_status() -> None:
    assert matrix.Cell(statuses=["confirmed", "confirmed"]).status == "confirmed"
    assert matrix.Cell(statuses=["confirmed", "unchecked"]).status == "partial"
    assert matrix.Cell(statuses=["confirmed", "closed"]).status == "closed"
    assert matrix.Cell(statuses=["untestable"]).status == ""


def test_graph(repository: Repository, user) -> None:
    _setup(repository, user)
    result = matrix.build(repository.rule_matches(), repository.list_servers(), matrix.BY_TEAM)
    drawn = matrix.graph(result)
    assert drawn is not None
    assert {n.label for n in drawn.nodes} == {"Web", "DB", matrix.UNKNOWN}
    assert len(drawn.edges) == 2
    assert all(e.path.startswith("M") for e in drawn.edges)


def test_graph_too_many_nodes(repository: Repository, user) -> None:
    for number in range(matrix.MAX_GRAPH_NODES + 1):
        server_id = repository.create_server(
            valid_server(
                name=f"s{number}", ip_address=f"10.1.{number}.5", network=f"10.1.{number}.0/24"
            ),
            user,
        )
        repository.add_rule(server_id, valid_rule(f"10.1.{number}.5"), user)
    result = matrix.build(repository.rule_matches(), repository.list_servers(), matrix.BY_SERVER)
    assert matrix.graph(result) is None


def test_page(logged_in) -> None:
    web = server_id_from(create_server(logged_in, name="web01.example.org", ip_address="10.0.10.5"))
    server_id_from(
        create_server(
            logged_in, name="db01.example.org", ip_address="10.0.30.9", network="10.0.30.0/24"
        )
    )
    add_rule(logged_in, web, server_role="source", peer="10.0.30.9", ports="5432")
    page = logged_in.get("/matrix")
    assert page.status_code == 200
    assert "Kommunikationsmatrix" in page.text
    assert "<svg" in page.text
    page = logged_in.get("/matrix?by=server&von=s1&nach=s2")
    assert page.status_code == 200
    assert 'id="auswahl"' in page.text
    # Unbekannte Werte führen nicht zu einem Fehler.
    assert logged_in.get("/matrix?by=quatsch&von=x&nach=y").status_code == 200


def test_page_filters(logged_in) -> None:
    web = server_id_from(
        create_server(
            logged_in,
            name="web01.example.org",
            ip_address="10.0.10.5",
            products="Shop",
            environment="Produktion",
        )
    )
    test = server_id_from(
        create_server(
            logged_in,
            name="web02.example.org",
            ip_address="10.0.10.6",
            products="Shop",
            environment="Test",
        )
    )
    add_rule(logged_in, web, server_role="source", peer="10.0.30.9", ports="5432")
    add_rule(logged_in, test, server_role="source", peer="10.0.30.8", ports="5432")
    page = logged_in.get("/matrix?by=server&produkt=Shop")
    assert "web01.example.org" in page.text
    assert "web02.example.org" in page.text
    page = logged_in.get("/matrix?by=server&produkt=Shop&umgebung=Produktion")
    assert "(1 Regeln)" in page.text
    assert "10.0.30.8" not in page.text
    page = logged_in.get("/matrix?by=server&produkt=Anderes")
    assert "(0 Regeln)" in page.text

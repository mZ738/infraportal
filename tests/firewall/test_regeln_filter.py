"""Übersicht: Server mit Regeln und alle Client-Netze.

Ein Server ohne Regeln steht nur in Server / Systeme; verwaltet das Firewall-Management die Server
selbst, zeigt es alle.
"""

from __future__ import annotations

from infraportal.firewall.repository import Repository

from .conftest import PrefixedClient, valid_rule, valid_server
from .test_client_netze import new_net

ROW = '<td data-label="Server / System"><a href='


def names(client: PrefixedClient, query: str = "") -> list[str]:
    page = client.get("/" + query).text
    return [
        cell.split(">", 1)[1].split("<", 1)[0]
        for cell in page.split('<td data-label="Server / System">')[1:]
    ]


def fill(repository: Repository, user) -> None:
    with_rule = repository.create_server(
        valid_server(name="app01.example.org", ip_address="10.0.10.5"), user
    )
    repository.add_rule(with_rule, valid_rule("10.0.20.7"), user)
    repository.create_server(valid_server(name="app02.example.org", ip_address="10.0.10.6"), user)
    repository.create_server(valid_server(name="app03.example.org", ip_address="10.0.10.7"), user)


def test_server_ohne_regeln_fehlen(logged_in: PrefixedClient, repository: Repository, user) -> None:
    fill(repository, user)
    assert new_net(logged_in).status_code == 303
    page = logged_in.get("/").text
    assert names(logged_in) == ["app01.example.org", "Clients Standort Nord"]
    assert "ohne Regeln" not in page
    assert 'name="regeln"' not in page
    assert names(logged_in, "?regeln=alle") == names(logged_in)
    searched = logged_in.get("/?q=app02").text
    assert searched.count(ROW) == 0
    assert "Server ohne Regeln stehen nur in Server / Systeme." in searched
    # Zur Auswahl für neue Regeln steht er weiter.
    assert '<option value="app02.example.org">' in logged_in.get("/rules/new").text


def test_ohne_server_systeme_stehen_alle_da(
    without_systems: PrefixedClient, repository: Repository, user
) -> None:
    fill(repository, user)
    assert len(names(without_systems)) == 3


def test_ohne_jede_regel_fuehrt_die_seite_zum_anlegen(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    repository.create_server(valid_server(name="app02.example.org", ip_address="10.0.10.6"), user)
    page = logged_in.get("/").text
    assert "Noch keine Regeln erfasst." in page
    assert ">Erste Regeln anlegen</a>" in page

"""Übersicht: Vorgabe „mit Regeln“ (3.70.0).

Server/Systeme legt jeden Server auch im Firewall-Management an; die Übersicht zeigt deshalb
zuerst nur Einträge mit mindestens einer Regel und sagt, wie viele ohne Regeln ausgeblendet sind.
"""

from __future__ import annotations

from infraportal.firewall.repository import Repository

from .conftest import PrefixedClient, valid_rule, valid_server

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


def test_vorgabe_zeigt_nur_server_mit_regeln(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    fill(repository, user)
    page = logged_in.get("/").text
    assert page.count(ROW) == 1
    assert "1 mit Regeln, 2 ohne Regeln" in page
    assert "ohne Regeln ausgeblendet" in page
    assert f'href="{logged_in.url_prefix}/?regeln=alle"' in page
    assert names(logged_in) == ["app01.example.org"]
    assert names(logged_in, "?regeln=ohne") == ["app02.example.org", "app03.example.org"]
    assert names(logged_in, "?regeln=alle") == [
        "app01.example.org",
        "app02.example.org",
        "app03.example.org",
    ]
    # Unbekannter Wert: Vorgabe.
    assert names(logged_in, "?regeln=quatsch") == ["app01.example.org"]
    # Die Suche nach Namen hält sich an den Filter und sagt, was fehlt.
    searched = logged_in.get("/?q=app02").text
    assert searched.count(ROW) == 0
    assert "0 mit Regeln, 1 ohne Regeln" in searched


def test_ohne_jede_regel_heisst_es_nicht_noch_keine_server(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    repository.create_server(valid_server(name="app02.example.org", ip_address="10.0.10.6"), user)
    page = logged_in.get("/").text
    assert "Noch keine Server erfasst" not in page
    assert "Noch hat kein Server Regeln" in page
    assert "Alle 1 Server zeigen" in page


def test_querverweis_sucht_auch_server_ohne_regeln(
    logged_in: PrefixedClient, repository: Repository, user
) -> None:
    fill(repository, user)
    response = logged_in.get("/servers/lookup?name=app0", follow_redirects=False)
    page = logged_in.get(response.headers["location"]).text
    assert page.count(ROW) == 3

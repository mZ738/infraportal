"""Sammelbearbeitung im Firewall-Management: Client-Netze, Regeln und Stammdaten der Server.

Die Stammdaten ändert das Firewall-Management nur ohne Server / Systeme; so laufen diese Tests.
Mit Server / Systeme: test_server_nur_in_systeme.py.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infraportal.bulkedit import MODE_ADD, Change
from infraportal.fielderrors import FormError
from infraportal.firewall import bulk
from infraportal.firewall.repository import Repository

from .conftest import PrefixedClient, add_rule, create_server, csrf_from, server_id_from
from .test_client_netze import net_id, new_net


def test_parse_network_and_vlan() -> None:
    plain = bulk.parse_network("10.1.2.7/24")
    assert (plain.text, plain.vlan) == ("10.1.2.0/24", None)
    assert bulk.parse_network("10.1.2.0/24 VLAN 12").vlan == 12
    assert bulk.parse_network("10.1.2.0/24, 12").vlan == 12
    for wrong in ("10.1.2.0", "kein Netz/24", "10.1.2.0/24 VLAN 5000", "10.1.2.0/24 a b"):
        with pytest.raises(FormError):
            bulk.parse_network(wrong)


@pytest.fixture
def seeded(without_systems: PrefixedClient, repository: Repository):
    logged_in = without_systems
    web = server_id_from(create_server(logged_in, name="web01.example.org", ip_address="10.0.10.5"))
    db = server_id_from(
        create_server(
            logged_in, name="db01.example.org", ip_address="10.0.20.5", network="10.0.20.0/24"
        )
    )
    with repository.database.transaction() as conn:
        conn.execute(
            "INSERT INTO server_addresses (server_id, position, ip_address, network, vlan)"
            " VALUES (?, 1, '10.0.10.9', '', 7)",
            (db,),
        )
    net = net_id(new_net(logged_in, owner="Team Nord"))
    add_rule(logged_in, web, peer="10.0.30.0/24", tenants="A")
    return logged_in, repository, {"web": web, "db": db, "net": net}


def post(client: PrefixedClient, path: str, ids, **data: str):
    token = csrf_from(client.get("/").text)
    # Die Server hier haben keine Regeln; „alle“ statt der Vorgabe „mit Regeln“ (3.70.0).
    form: dict[str, object] = {"csrf_token": token, "f_regeln": "alle", **data}
    if ids:
        form["id"] = [str(number) for number in ids]
    return client.post(path, data=form, follow_redirects=False)


def confirm(client: PrefixedClient, path: str, ids, **data: str):
    preview = post(client, path, ids, **data)
    assert preview.status_code == 200, preview.text[:2000]
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    return post(client, path, ids, **data, step="apply", signature=signature)


def addresses(repository: Repository) -> list[tuple[str, str, int | None]]:
    with closing(sqlite3.connect(repository.database.path)) as conn:
        return conn.execute(
            "SELECT ip_address, network, vlan FROM server_addresses WHERE ip_address != ''"
            " ORDER BY ip_address"
        ).fetchall()


def column(repository: Repository, name: str) -> dict[str, str]:
    with closing(sqlite3.connect(repository.database.path)) as conn:
        return dict(conn.execute(f"SELECT name, {name} FROM servers").fetchall())  # noqa: S608


def test_list_has_bars_for_servers_and_rules(seeded) -> None:
    client, *_ = seeded
    page = client.get("/").text
    assert 'id="bulk"' in page
    assert 'id="bulk-rules"' not in page  # Regeln nur bei der Netzsuche
    search = client.get("/", params={"q": "10.0.30.0/24"}).text
    assert 'id="bulk-rules"' in search
    assert 'form="bulk-rules" data-select="rules"' in search


def test_team_skips_client_nets_and_writes_servers(seeded) -> None:
    client, repository, ids = seeded
    chosen = [ids["web"], ids["db"], ids["net"]]
    preview = post(client, "/servers/bulk", chosen, field="team", value="Netz")
    assert "Client-Netz ohne dieses Feld" in preview.text
    done = confirm(client, "/servers/bulk", chosen, field="team", value="Netz")
    assert done.headers["location"] == "/?regeln=alle&msg=bulk_saved"
    teams = column(repository, "team")
    assert (teams["web01.example.org"], teams["db01.example.org"]) == ("Netz", "Netz")


def test_network_and_vlan_only_where_the_address_fits(seeded) -> None:
    client, repository, ids = seeded
    chosen = [ids["web"], ids["db"]]
    preview = post(client, "/servers/bulk", chosen, field="network", value="10.0.10.0/24 VLAN 12")
    assert "<strong>2</strong> ändern sich" in preview.text
    confirm(client, "/servers/bulk", chosen, field="network", value="10.0.10.0/24 VLAN 12")
    assert addresses(repository) == [
        ("10.0.10.5", "10.0.10.0/24", 12),
        ("10.0.10.9", "10.0.10.0/24", 12),
        ("10.0.20.5", "10.0.20.0/24", None),
    ]
    skipped = post(client, "/servers/bulk", [ids["web"]], field="network", value="10.9.0.0/16")
    assert "keine Adresse in 10.9.0.0/16" in skipped.text
    wrong = post(client, "/servers/bulk", [ids["web"]], field="network", value="10.0.10.0")
    assert wrong.status_code == 400


def test_owner_only_for_client_nets_and_tenants_add(seeded) -> None:
    client, repository, ids = seeded
    chosen = [ids["web"], ids["net"]]
    preview = post(client, "/servers/bulk", chosen, field="owner", value="Team Süd")
    assert "nur für Client-Netze" in preview.text
    confirm(client, "/servers/bulk", chosen, field="owner", value="Team Süd")
    assert column(repository, "owner")["Clients Standort Nord"] == "Team Süd"
    confirm(client, "/servers/bulk", chosen, field="tenants", mode=MODE_ADD, value="B")
    tenants = column(repository, "tenants")
    assert (tenants["web01.example.org"], tenants["Clients Standort Nord"]) == ("B", "B")


def test_all_hits_with_filter(seeded) -> None:
    client, repository, _ids = seeded
    form = {"all": "1", "f_q": "db01", "field": "environment", "value": "Test"}
    done = confirm(client, "/servers/bulk", [], **form)
    assert done.headers["location"] == "/?q=db01&regeln=alle&msg=bulk_saved"
    environment = column(repository, "environment")
    assert (environment["db01.example.org"], environment["web01.example.org"]) == ("Test", "")


def test_rule_tenants_from_network_search(seeded) -> None:
    client, repository, _ids = seeded
    rule_id = repository.rule_matches()[0].rule.id
    form = {"f_q": "10.0.30.0/24", "field": "tenants", "mode": "add", "value": "C"}
    done = confirm(client, "/rules/bulk", [rule_id], **form)
    assert done.headers["location"] == "/?q=10.0.30.0%2F24&regeln=alle&msg=bulk_saved"
    assert repository.rule_matches()[0].rule.tenants == "A, C"


def test_change_label() -> None:
    field = bulk.server_fields(lambda key: [])[2]
    assert Change(field, MODE_ADD, "X").label == "Mandant hinzufügen: X"

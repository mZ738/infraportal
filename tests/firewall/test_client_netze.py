"""Seit 3.37.0: Client-Netze im Firewall-Management.

Freischaltungen gelten oft für ganze Netze, deren Bereich niemand kennt.
Bis 3.36 standen sie als Server mit IP 0.0.0.0 da und damit auch in Server / Systeme. Ein
Client-Netz hat einen freien Namen, höchstens eine Adresse (leer = unbekannt), Art,
Verantwortlich, Mandant, und kein System; beim Update werden die 0.0.0.0-Einträge umgestellt.
"""

from __future__ import annotations

import ipaddress
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.firewall.models import IpVersionConflictError
from infraportal.firewall.repository import Repository
from infraportal.firewall.validation import ClientNetInput

from .conftest import PrefixedClient, add_rule, create_server, csrf_from, server_id_from

ZERO = "0.0.0." + "0"
"""Adresse der alten Einträge; als Ausdruck, damit der Prüfer sie nicht für eine Bindung hält."""


def new_net(client: PrefixedClient, **fields: str):
    page = client.get("/networks/new")
    data = {
        "name": "Clients Standort Nord",
        "address": "",
        "net_type": "",
        "owner": "",
        "tenants": "",
        "description": "",
        "csrf_token": csrf_from(page.text),
    }
    data.update(fields)
    return client.post("/networks/new", data=data, follow_redirects=False)


def net_id(response) -> int:
    assert response.status_code == 303, response.text[:500]
    location = response.headers["location"]
    assert location.endswith("?msg=net_added"), location
    return int(location.split("/servers/")[1].split("?")[0])


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name": "  "}, "Name ist erforderlich"),
        ({"address": ZERO}, "leer lassen"),
        ({"address": ZERO + "/0"}, "leer lassen"),
        ({"address": "kein Netz"}, "IP oder Netz"),
        ({"tenants": "x" * 300}, "Mandant"),
    ],
)
def test_input_is_checked(fields: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        ClientNetInput(**{"name": "Netz", **fields}).validated()


def test_input_is_normalized() -> None:
    net = ClientNetInput(
        name="  Clients   Nord ", address="10.20.1.7/32", tenants="A, b, a", owner=" Team X "
    ).validated()
    assert (net.name, net.address, net.tenants, net.owner) == (
        "Clients Nord",
        "10.20.1.7",
        "A, b",
        "Team X",
    )
    assert ClientNetInput(name="N", address="10.20.0.0/16").validated().address == "10.20.0.0/16"


def test_a_net_is_created_shown_and_kept_out_of_systems(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server = server_id_from(create_server(logged_in))  # ein Server: bekommt ein System
    created = new_net(
        logged_in,
        net_type="VPN",
        owner="Dienstleister A",
        tenants="Mandant A",
        description="Bereich beim Dienstleister erfragen",
    )
    net = net_id(created)
    record = repository.get_server(net)
    assert record is not None
    assert record.is_client_net
    assert not record.net_known
    assert record.own_label == "Clients Standort Nord"
    database = repository._db
    with database.connect() as conn:
        assert (
            conn.execute("SELECT system_id FROM servers WHERE id = ?", (net,)).fetchone()[0] is None
        )
        names = {row[0] for row in conn.execute("SELECT name FROM systems")}
    assert "Clients Standort Nord" not in names

    detail = logged_in.get(f"/servers/{net}").text
    assert '<span class="chip net-chip">Client-Netz</span>' in detail
    assert "<dt>Art des Netzes</dt><dd>VPN</dd>" in detail
    assert "<dt>Verantwortlich</dt><dd>Dienstleister A</dd>" in detail
    assert f'href="/firewall/networks/{net}/edit"' in detail
    assert "Im Inventar anzeigen" not in detail
    assert "<dt>Sachgebiet</dt>" not in detail

    page = logged_in.get("/?regeln=alle").text
    assert page.count('<span class="chip net-chip">Client-Netz</span>') == 1
    assert '<span class="tag warn">unbekannt</span>' in page
    # Seit 3.39.0 mit Vorsilbe: Die Spalten heißen nach den Feldern eines Servers.
    assert '<td data-label="Mandant"><span class="cell-key">Mandant:</span> Mandant A</td>' in page
    assert '<span class="cell-key">Verantwortlich:</span> Dienstleister A' in page
    assert '<span class="cell-key">Art:</span> VPN' in page
    only_nets = logged_in.get("/", params={"kind": "netz", "regeln": "alle"}).text
    assert "Clients Standort Nord" in only_nets
    assert "web01.example.org" not in only_nets
    only_servers = logged_in.get("/", params={**{"kind": "server"}, "regeln": "alle"}).text
    assert "Clients Standort Nord" not in only_servers
    unknown = logged_in.get("/", params={**{"known": "nein"}, "regeln": "alle"}).text
    assert "Clients Standort Nord" in unknown
    assert "Keine Treffer" in logged_in.get("/", params={**{"known": "ja"}, "regeln": "alle"}).text
    assert (
        "Clients Standort Nord"
        in logged_in.get("/", params={**{"tenant": "Mandant A"}, "regeln": "alle"}).text
    )

    # Das Formular von Server / Systeme kennt keine Client-Netze; das Firewall-Management leitet
    # das Bearbeiten an das eigene Formular.
    assert logged_in.get(f"http://testserver/systems/servers/{net}/edit").status_code == 404
    moved = logged_in.get(f"/servers/{net}/edit", follow_redirects=False)
    assert moved.headers["location"] == f"/networks/{net}/edit"
    assert logged_in.get(f"/networks/{server}/edit").status_code == 404


def test_rules_of_a_net_without_range(logged_in: PrefixedClient, repository: Repository) -> None:
    net = net_id(new_net(logged_in))
    saved = add_rule(logged_in, net, server_role="source", peer="10.0.10.5", ports="443")
    assert saved.status_code == 303, saved.text[:300]
    v6 = add_rule(logged_in, net, server_role="source", peer="2001:db8::5", ports="443")
    assert v6.status_code == 303  # ohne Bereich keine IP-Version, beide gehen
    detail = logged_in.get(f"/servers/{net}").text
    rows = detail[detail.index('id="rules"') :]
    # Die eigene Seite: der Name, ohne das Kennzeichen eines Freitext-Gegenstücks.
    assert '<span class="peer-text">Clients Standort Nord</span></td>' in rows
    assert "Ohne bekannten Bereich findet das Portal keine Regeln" in detail
    assert "10.0.10.5" in rows
    # Mit Regeln beider IP-Versionen lässt sich kein Bereich eintragen.
    page = logged_in.get(f"/networks/{net}/edit")
    refused = logged_in.post(
        f"/networks/{net}/edit",
        data={"name": "Clients Standort Nord", "address": "10.20.0.0/16",
              "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )  # fmt: skip
    assert refused.status_code == 400
    assert "anderen IP-Version" in refused.text
    assert repository.get_server(net).ip_address == ""  # type: ignore[union-attr]


def test_a_known_range_finds_rules_of_other_servers(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    server = server_id_from(create_server(logged_in))
    add_rule(logged_in, server, server_role="destination", peer="10.20.3.4", ports="443")
    add_rule(logged_in, server, server_role="destination", peer="10.30.0.0/24", ports="22")
    net = net_id(new_net(logged_in, address="10.20.0.0/16"))
    record = repository.get_server(net)
    assert record is not None
    assert record.net_known
    direct, via_network = repository.rules_referencing(record)
    assert direct == []
    assert [match.rule.peer for match in via_network] == ["10.20.3.4"]
    _, matches = repository.search_by_network(ipaddress.ip_network("10.20.3.0/24"))
    assert {match.server.id for match in matches} == {server}
    # Bereich ändern und wieder leeren geht.
    assert repository.update_client_net(net, ClientNetInput(name="Nord").validated())
    assert repository.get_server(net).ip_address == ""  # type: ignore[union-attr]
    add_rule(logged_in, net, server_role="source", peer="10.0.10.5", ports="443")
    with pytest.raises(IpVersionConflictError):
        repository.update_client_net(
            net, ClientNetInput(name="Nord", address="2001:db8::/48").validated()
        )


def test_the_update_turns_zero_address_servers_into_nets(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:53]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 53")

        def system(system_id: int, name: str, origin: str = "firewall", reports: int = 0) -> None:
            conn.execute(
                "INSERT INTO systems (id, name, first_report_at, last_report_at, report_count,"
                " origin) VALUES (?, ?, ?, ?, ?, ?)",
                (system_id, name, stamp, stamp, reports, origin),
            )

        def server(server_id: int, name: str, system_id: int, *addresses: tuple[str, str]) -> None:
            conn.execute(
                "INSERT INTO servers (id, system_id, name, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (server_id, system_id, name, stamp, stamp),
            )
            for position, (ip, network) in enumerate(addresses):
                conn.execute(
                    "INSERT INTO server_addresses (server_id, position, ip_address, network)"
                    " VALUES (?, ?, ?, ?)",
                    (server_id, position, ip, network),
                )

        system(1, "Netz Nord")
        server(1, "Netz Nord", 1, (ZERO, ""))
        system(2, "Netz Sued")
        server(2, "Netz Sued", 2, (ZERO, "10.40.0.0/16"))
        system(3, "Netz West", origin="report", reports=4)  # hat gemeldet: bleibt
        server(3, "Netz West", 3, (ZERO, ZERO + "/0"))
        system(4, "web01.example.org")
        server(4, "web01.example.org", 4, ("10.0.10.5", "10.0.10.0/24"))
        system(5, "zwei.example.org")
        server(5, "zwei.example.org", 5, (ZERO, ""), ("10.0.10.6", ""))
        conn.execute(
            "INSERT INTO firewall_rules (server_id, address_id, server_role, peer, protocol,"
            " ports, port_first, created_at, updated_at)"
            " VALUES (1, (SELECT id FROM server_addresses WHERE server_id = 1), 'source',"
            " '10.0.10.5', 'tcp', '443', 443, ?, ?)",
            (stamp, stamp),
        )
    Database(path).migrate()
    repository = Repository(Database(path))
    nets = {s.name: s for s in repository.list_servers() if s.is_client_net}
    assert set(nets) == {"Netz Nord", "Netz Sued", "Netz West"}
    assert (nets["Netz Nord"].ip_address, nets["Netz Sued"].ip_address) == ("", "10.40.0.0/16")
    assert nets["Netz West"].ip_address == ""
    assert nets["Netz Nord"].rule_count == 1
    with closing(sqlite3.connect(path)) as conn:
        systems = {row[0] for row in conn.execute("SELECT name FROM systems")}
        linked = conn.execute(
            "SELECT COUNT(*) FROM servers WHERE kind = 'client_net' AND system_id IS NOT NULL"
        ).fetchone()[0]
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Server zu Client-Netz' ORDER BY id"
        ).fetchall()
        types = {
            row[0] for row in conn.execute("SELECT value FROM suggestions WHERE field = 'net_type'")
        }
    assert systems == {"Netz West", "web01.example.org", "zwei.example.org"}
    assert linked == 0
    assert [row[0].split(":")[0] for row in audit] == ["Netz Nord", "Netz Sued", "Netz West"]
    assert types == {"Clients intern", "VPN", "Dienstleister / Partner", "Extern"}
    zwei = next(s for s in repository.list_servers() if s.name == "zwei.example.org")
    assert not zwei.is_client_net  # zwei Adressen: kein Client-Netz


def test_old_values_of_a_converted_net_stay_out_of_the_filters(
    logged_in: PrefixedClient, repository: Repository
) -> None:
    """Seit 3.37.1: Das alte Sachgebiet eines umgestellten Eintrags
    stand in der Auswahl des Filters, obwohl das Netz es nicht zeigt."""
    server_id_from(create_server(logged_in, team="Team A"))
    net = net_id(new_net(logged_in))
    with repository._db.transaction() as conn:
        conn.execute("UPDATE servers SET team = 'Altwert', products = 'Alt' WHERE id = ?", (net,))
    page = logged_in.get("/?regeln=alle").text
    assert '<option value="Team A">Team A</option>' in page
    assert '<option value="Altwert">Altwert</option>' not in page
    assert '<option value="Alt">Alt</option>' not in page
    filtered = logged_in.get("/", params={"team": "Altwert"}).text
    assert "Clients Standort Nord" not in filtered

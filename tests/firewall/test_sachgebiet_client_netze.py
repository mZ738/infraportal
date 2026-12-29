"""Seit 4.7.0: Client-Netze sind für auf Sachgebiete Eingeschränkte lesbar.

Ein Client-Netz gehört keinem Sachgebiet und sollte für alle sichtbar
sein; bis 4.6.0 filterte ``teamscope`` die Tabelle ``servers`` aber streng nach ``team`` und
verbarg es. Jetzt, nach dem Muster der Standard-Software: lesen ja, ändern nein. Von den Regeln
eines Client-Netzes sieht ein Eingeschränkter die, deren Gegenstück genau eine Adresse eines
eigenen Servers ist. Ein Server ohne Sachgebiet und die Regeln fremder Server bleiben verborgen.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infraportal import teamscope
from infraportal.firewall.repository import Repository
from infraportal.repository import ROLE_USER
from infraportal.repository import Repository as UserRepository

from ..conftest import undo_ticket_reference
from .conftest import (
    PrefixedClient,
    add_rule,
    create_server,
    csrf_from,
    login,
    server_id_from,
)
from .test_client_netze import net_id, new_net
from .test_sammelbearbeitung import post

PASSWORD = "Ein-anderes-Passwort-2026!"
NET = "Clients Standort Nord"
OWN, FOREIGN, NO_TEAM = "eigen01.example.org", "fremd01.example.org", "ohne01.example.org"
# Ports als Kennzeichen der Regeln: Sie stehen so nur in der jeweiligen Regel.
TO_OWN, TO_FOREIGN, TO_NO_TEAM = "5432", "8443", "9443"
FROM_OWN, FROM_FOREIGN = "3389", "2222"


@pytest.fixture
def seeded(logged_in: PrefixedClient, repository: Repository):
    """Als Admin angelegt: drei Server, ein Client-Netz, Regeln in beide Richtungen."""
    ids = {
        "own": server_id_from(
            create_server(logged_in, name=OWN, ip_address="10.0.10.5", team="Team A")
        ),
        "foreign": server_id_from(
            create_server(
                logged_in,
                name=FOREIGN,
                ip_address="10.0.20.5",
                network="10.0.20.0/24",
                team="Netz",
            )
        ),
        "none": server_id_from(
            create_server(
                logged_in,
                name=NO_TEAM,
                ip_address="10.0.30.5",
                network="10.0.30.0/24",
                team="Netz",
            )
        ),
        "net": net_id(new_net(logged_in, address="10.9.0.0/16", owner="Team Nord")),
    }
    with repository.database.transaction() as conn:  # Bestand ohne Sachgebiet
        conn.execute("UPDATE servers SET team = '' WHERE id = ?", (ids["none"],))
    for peer, ports in (
        ("10.0.10.5", TO_OWN),
        ("10.0.20.5", TO_FOREIGN),
        ("10.0.30.5", TO_NO_TEAM),
    ):
        answer = add_rule(logged_in, ids["net"], server_role="source", peer=peer, ports=ports)
        assert answer.status_code == 303, answer.text[:500]
    for key, ports in (("own", FROM_OWN), ("foreign", FROM_FOREIGN)):
        answer = add_rule(logged_in, ids[key], peer="10.9.0.0/16", ports=ports)
        assert answer.status_code == 303, answer.text[:500]
    # Mit einer Regel, sonst stünde der Server für niemanden in der Übersicht.
    assert add_rule(logged_in, ids["none"], peer="10.8.0.0/16", ports="22").status_code == 303
    users = UserRepository(repository.database)
    users.create_user("nutzer", PASSWORD, ROLE_USER, must_change_password=False)
    return logged_in, repository, ids


def as_user(client: PrefixedClient, repository: Repository, teams: tuple[str, ...] | None) -> str:
    UserRepository(repository.database).set_teams("nutzer", teams, restricted=True)
    client.cookies.clear()
    assert login(client, "nutzer", PASSWORD).status_code == 303
    return csrf_from(client.get("/").text)


def snapshot(repository: Repository) -> tuple[list[tuple], list[tuple], list[tuple]]:
    with closing(sqlite3.connect(repository.database.path)) as conn:
        return (
            conn.execute("SELECT * FROM servers ORDER BY id").fetchall(),
            conn.execute("SELECT * FROM server_addresses ORDER BY id").fetchall(),
            conn.execute("SELECT * FROM firewall_rules ORDER BY id").fetchall(),
        )


def test_restricted_user_reads_client_nets(seeded) -> None:
    client, repository, ids = seeded
    as_user(client, repository, ("Team A",))
    listing = client.get("/").text
    assert NET in listing
    assert OWN in listing
    assert FOREIGN not in listing
    assert NO_TEAM not in listing  # ein Server ohne Sachgebiet bleibt verborgen
    assert "Client-Netz anlegen" not in listing
    # Die Vorgabe „mit Regeln“ zeigt das Netz auch: Eine seiner Regeln nennt einen eigenen Server.
    assert NET in client.get("/").text

    detail = client.get(f"/servers/{ids['net']}")
    assert detail.status_code == 200
    assert "10.9.0.0/16" in detail.text  # die Adresse des Netzes hängt per Fremdschlüssel daran
    assert "Team Nord" in detail.text
    assert "ändern können es nur Benutzer ohne Einschränkung" in detail.text
    assert client.get(f"/servers/{ids['foreign']}").status_code == 404
    assert client.get(f"/servers/{ids['none']}").status_code == 404


def test_rules_of_foreign_servers_stay_hidden(seeded) -> None:
    client, repository, ids = seeded
    as_user(client, repository, ("Team A",))
    detail = client.get(f"/servers/{ids['net']}").text
    # Regeln des Netzes: nur die zum eigenen Server.
    assert TO_OWN in detail
    assert TO_FOREIGN not in detail
    assert TO_NO_TEAM not in detail
    assert "10.0.20.5" not in detail
    assert "10.0.30.5" not in detail
    # Regeln anderer Server mit dem Netz als Gegenstück: nur die des eigenen Servers.
    assert FROM_OWN in detail
    assert FROM_FOREIGN not in detail
    assert FOREIGN not in detail
    for path in (f"/servers/{ids['net']}/rules.csv", "/export/rules.csv"):
        export = client.get(path).text
        assert TO_OWN in export, path
        for hidden in (TO_FOREIGN, TO_NO_TEAM, FROM_FOREIGN, FOREIGN, NO_TEAM):
            assert hidden not in export, (path, hidden)
    # Am eigenen Server steht die Regel des Netzes als „Regel anderer Server“.
    own = client.get(f"/servers/{ids['own']}").text
    assert NET in own
    assert TO_OWN in own
    matrix = client.get("/matrix").text
    assert TO_FOREIGN not in matrix
    assert FROM_FOREIGN not in matrix


def test_restricted_user_cannot_change_client_nets(seeded) -> None:
    client, repository, ids = seeded
    token = as_user(client, repository, ("Team A",))
    before = snapshot(repository)
    net = ids["net"]
    (rule,) = [r for r in repository.list_rules(net) if r.ports == TO_OWN]
    detail = client.get(f"/servers/{net}").text
    for link in (
        f"/networks/{net}/edit",
        f"/servers/{net}/delete",
        "/rules/edit",
        f"/rules/{rule.id}",
    ):
        assert link not in detail, link
    form = {"csrf_token": token}
    net_form = {**form, "name": "Umbenannt", "address": "", "net_type": "", "owner": ""}
    net_form |= {"tenants": "", "description": ""}
    rule_form = {**form, "rule-0-server_role": "source", "rule-0-peer": "10.0.10.5"}
    rule_form |= {"rule-0-protocol": "tcp", "rule-0-ports": "1234"}
    for method, path, data in (
        ("GET", "/networks/new", None),
        ("POST", "/networks/new", net_form),
        ("GET", f"/networks/{net}/edit", None),
        ("POST", f"/networks/{net}/edit", net_form),
        ("GET", f"/servers/{net}/delete", None),
        ("POST", f"/servers/{net}/delete", form),
        ("GET", f"/servers/{net}/rules/edit", None),
        ("POST", f"/servers/{net}/rules/edit", rule_form),
        ("GET", f"/servers/{net}/rules/{rule.id}/delete", None),
        ("POST", f"/servers/{net}/rules/{rule.id}/delete", form),
    ):
        answer = client.request(method, path, data=data, follow_redirects=False)
        assert answer.status_code == 403, (method, path, answer.status_code)
    for path, chosen, field in (
        ("/servers/bulk", [net], "owner"),
        ("/rules/bulk", [rule.id], "tenants"),
    ):
        data = {"field": field, "value": "X"}
        if field == "tenants":
            data |= {"f_q": "10.0.10.5", "mode": "add"}
        preview = post(client, path, chosen, **data)
        assert "Client-Netz, ändern nur Benutzer ohne Einschränkung" in preview.text, path
    assert snapshot(repository) == before
    # Den eigenen Server ändert er weiter.
    assert client.get(f"/servers/{ids['own']}/rules/edit").status_code == 200


def test_unrestricted_user_and_admin_are_unchanged(seeded) -> None:
    client, repository, ids = seeded
    as_user(client, repository, None)
    listing = client.get("/").text
    for name in (NET, OWN, FOREIGN, NO_TEAM):
        assert name in listing
    assert "Client-Netz anlegen" in listing
    detail = client.get(f"/servers/{ids['net']}").text
    for ports in (TO_OWN, TO_FOREIGN, TO_NO_TEAM, FROM_OWN, FROM_FOREIGN):
        assert ports in detail
    assert f"/networks/{ids['net']}/edit" in detail
    assert "ändern können es nur" not in detail
    assert client.get(f"/networks/{ids['net']}/edit").status_code == 200
    assert client.get("/networks/new").status_code == 200
    # Zugehörigkeit ohne Einschränkung und Admins: wie bisher alles.
    UserRepository(repository.database).set_teams("nutzer", ("Team A",), restricted=False)
    assert FOREIGN in client.get("/").text
    UserRepository(repository.database).set_teams("admin", ("Team A",), restricted=True)
    client.cookies.clear()
    assert login(client).status_code == 303
    assert FOREIGN in client.get("/").text
    assert client.get(f"/networks/{ids['net']}/edit").status_code == 200


def test_scope_in_the_database(seeded) -> None:
    """Dasselbe ohne Oberfläche: Views zum Lesen, Trigger zum Schreiben."""
    _client, repository, ids = seeded
    database = repository.database
    net = ids["net"]
    with teamscope.restricted(("team a",)):
        with database.connect() as conn:
            names = {row["name"] for row in conn.execute("SELECT name FROM servers")}
            ports = {row["ports"] for row in conn.execute("SELECT ports FROM firewall_rules")}
            addresses = {
                row["ip_address"] for row in conn.execute("SELECT ip_address FROM server_addresses")
            }
            systems = {row["name"] for row in conn.execute("SELECT name FROM systems")}
        assert names == {OWN, NET}
        assert ports == {TO_OWN, FROM_OWN}
        assert addresses == {"10.0.10.5", "10.9.0.0/16"}
        assert systems == {OWN}
        writes = (
            ("UPDATE servers SET owner = 'x' WHERE id = ?", (net,)),
            ("UPDATE servers SET team = 'Team A' WHERE id = ?", (net,)),
            ("DELETE FROM servers WHERE id = ?", (net,)),
            (
                "INSERT INTO servers (kind, name, created_by, created_at, updated_at)"
                " SELECT 'client_net', 'Neues Netz', created_by, created_at, updated_at"
                " FROM servers WHERE id = ?",
                (net,),
            ),
            ("UPDATE server_addresses SET ip_address = '10.8.0.0/16' WHERE server_id = ?", (net,)),
            ("UPDATE firewall_rules SET ports = '1' WHERE server_id = ?", (net,)),
            ("DELETE FROM firewall_rules WHERE server_id = ?", (net,)),
            (
                "INSERT INTO firewall_rules (server_id, address_id, server_role, peer, protocol,"
                " ports, port_first, created_by, created_at, updated_at)"
                " SELECT server_id, address_id, server_role, '10.0.10.5', protocol, '7', 7,"
                " created_by, created_at, updated_at FROM firewall_rules WHERE server_id = ?"
                " LIMIT 1",
                (net,),
            ),
        )
        for sql, parameters in writes:
            with pytest.raises(teamscope.TeamDenied), database.transaction() as conn:
                conn.execute(sql, parameters)
        with database.transaction() as conn:  # der eigene Server bleibt änderbar
            conn.execute("UPDATE servers SET description = 'x' WHERE id = ?", (ids["own"],))
    with teamscope.restricted(("Andere",)), database.connect() as conn:
        # Ohne eigenen Server: das Netz ja, keine einzige Regel.
        assert {row["name"] for row in conn.execute("SELECT name FROM servers")} == {NET}
        assert conn.execute("SELECT COUNT(*) FROM firewall_rules").fetchone()[0] == 0
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM firewall_rules").fetchone()[0] == 6
    # Ein beim Update auf 3.37.0 umgestelltes Netz kann noch ein Sachgebiet tragen: Es zählt
    # nicht, die Regeln des Netzes zu fremden Servern bleiben verborgen.
    with database.transaction() as conn:
        conn.execute("UPDATE servers SET team = 'Team A' WHERE id = ?", (net,))
    with teamscope.restricted(("Team A",)), database.connect() as conn:
        ports = {row["ports"] for row in conn.execute("SELECT ports FROM firewall_rules")}
    assert ports == {TO_OWN, FROM_OWN}


def test_migration_123_removes_the_team_of_a_client_net(seeded) -> None:
    """Seit 4.7.1: Ein umgestelltes Client-Netz konnte sein altes Sachgebiet behalten und war
    damit für Eingeschränkte dieses Sachgebiets auf der Ebene der Datenbank schreibbar."""
    _client, repository, ids = seeded
    database = repository.database
    net = ids["net"]
    with database.transaction() as conn:
        conn.execute("UPDATE servers SET team = 'Team A' WHERE id = ?", (net,))
    with teamscope.restricted(("Team A",)), database.transaction() as conn:
        # Die Lücke bis 4.7.0: Mit dem alten Sachgebiet ließ die Datenbank das Schreiben zu.
        conn.execute("UPDATE servers SET owner = 'vorher' WHERE id = ?", (net,))
    with closing(sqlite3.connect(database.path)) as conn, conn:
        servers = conn.execute(
            "SELECT id, team FROM servers WHERE kind = 'server' ORDER BY id"
        ).fetchall()
        conn.execute("DROP TABLE task_user_options")  # 125, 126
        conn.execute("ALTER TABLE task_notify_prefs DROP COLUMN tickets")  # 127
        for column in ("home_style", "accent", "motion"):  # 131
            conn.execute(f"ALTER TABLE users DROP COLUMN {column}")
        undo_ticket_reference(conn)  # 138
        conn.execute("PRAGMA user_version = 122")
    database.migrate()
    with closing(sqlite3.connect(database.path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 123
        assert conn.execute("SELECT team FROM servers WHERE id = ?", (net,)).fetchone()[0] == ""
        after = conn.execute(
            "SELECT id, team FROM servers WHERE kind = 'server' ORDER BY id"
        ).fetchall()
        assert after == servers
    with teamscope.restricted(("Team A",)):
        with pytest.raises(teamscope.TeamDenied), database.transaction() as conn:
            conn.execute("UPDATE servers SET owner = 'x' WHERE id = ?", (net,))
        with database.connect() as conn:  # lesen kann er es weiter
            assert conn.execute("SELECT owner FROM servers WHERE id = ?", (net,)).fetchone()[0] == (
                "vorher"
            )

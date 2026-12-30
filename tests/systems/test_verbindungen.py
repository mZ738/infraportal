"""Verbindungen der Server: Quellen, Abgleich mit den Regeln, Rechte, Pflege, Graph."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.connection_check import (
    CHECK_MISSING,
    CHECK_OK,
    CHECK_UNKNOWN,
    RuleBook,
)
from infraportal.systems.connection_graph import (
    MAX_NODES,
    SCOPE_DIRECT,
    SCOPE_ONLY,
    SCOPE_TWO,
    in_scope,
    layout,
)
from infraportal.systems.connections import (
    SOURCE_RULE,
    Connection,
    Evidence,
    Party,
    check_addresses,
    match_names,
)

from ..conftest import base_env, csrf_from, load_settings_api, login, make_client, only_apps

STAMP = "2026-12-01T00:00:00Z"
PASSWORD = "Anderes-Passwort-123!"
PAGE = "/systems/connections"


@dataclass
class Stock:
    """Legt den Bestand direkt in den Tabellen an."""

    database: Database

    def server(self, name: str, *addresses: tuple[str, str], team: str = "", **more: str) -> int:
        """Ein Server mit Stammdaten; liefert die Nummer des Systems."""
        with self.database.transaction() as conn:
            system = conn.execute(
                "INSERT INTO systems (name, first_report_at, last_report_at) VALUES (?, ?, ?)",
                (name, STAMP, STAMP),
            ).lastrowid
            server = conn.execute(
                "INSERT INTO servers (system_id, name, team, products, environment, tenants,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    system,
                    name,
                    team,
                    more.get("products", ""),
                    more.get("environment", ""),
                    more.get("tenants", ""),
                    STAMP,
                    STAMP,
                ),
            ).lastrowid
            for position, (ip, network) in enumerate(addresses):
                conn.execute(
                    "INSERT INTO server_addresses (server_id, position, ip_address, network)"
                    " VALUES (?, ?, ?, ?)",
                    (server, position, ip, network),
                )
        assert system is not None
        return system

    def net(self, name: str, value: str) -> int:
        with self.database.transaction() as conn:
            server = conn.execute(
                "INSERT INTO servers (name, kind, created_at, updated_at)"
                " VALUES (?, 'client_net', ?, ?)",
                (name, STAMP, STAMP),
            ).lastrowid
            conn.execute(
                "INSERT INTO server_addresses (server_id, position, ip_address) VALUES (?, 0, ?)",
                (server, value),
            )
        assert server is not None
        return server

    def rule(
        self,
        system: int,
        role: str,
        peer: str,
        ports: str = "443",
        protocol: str = "tcp",
        text: str = "",
    ) -> int:
        with self.database.transaction() as conn:
            server, address = conn.execute(
                "SELECT s.id, a.id FROM servers s JOIN server_addresses a ON a.server_id = s.id"
                " WHERE s.system_id = ? ORDER BY a.position",
                (system,),
            ).fetchone()
            rule = conn.execute(
                "INSERT INTO firewall_rules (server_id, address_id, server_role, peer, protocol,"
                " ports, port_first, description, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                (server, address, role, peer, protocol, ports, text, STAMP, STAMP),
            ).lastrowid
        assert rule is not None
        return rule

    def needs(self, system: int, name: str, other: int, needed: str) -> None:
        with self.database.transaction() as conn:
            conn.execute(
                "INSERT INTO service_requirements VALUES (?, ?, ?, ?)",
                (system, name, other, needed),
            )

    def parent(self, system: int, parent: int) -> None:
        with self.database.transaction() as conn:
            conn.execute("UPDATE systems SET parent_id = ? WHERE id = ?", (parent, system))

    def sap(self, sid: str, host: str) -> None:
        with self.database.transaction() as conn:
            sap = conn.execute(
                "INSERT INTO sap_systems (sid, team, created_at) VALUES (?, '', ?)", (sid, STAMP)
            ).lastrowid
            conn.execute(
                "INSERT INTO sap_databases (system_id, kind, label, collector, reported_at,"
                " reachable, host) VALUES (?, 'system', ?, 'c', ?, 1, ?)",
                (sap, f"{sid}-System", STAMP, host),
            )

    def manual(self) -> list[tuple]:
        with self.database.connect() as conn:
            return [
                tuple(row)
                for row in conn.execute(
                    "SELECT system_id, inbound, peer_system_id, peer_net_id, peer_name, protocol,"
                    " ports, purpose FROM system_connections ORDER BY id"
                )
            ]

    def audit(self) -> list[tuple[str, str]]:
        with self.database.connect() as conn:
            return [
                (row[0], row[1])
                for row in conn.execute(
                    "SELECT action, target FROM audit_log WHERE action LIKE '%erbindung%'"
                    " ORDER BY id"
                )
            ]


@dataclass
class World:
    client: TestClient
    settings: Settings
    stock: Stock
    app: int
    db: int
    admin: int
    lone: int
    net: int

    def add(self, source: str, target: str, **more: str):
        return post(self.client, f"{PAGE}/new", source=source, target=target, **more)

    def user(self, name: str, *apps: str, role: str = ROLE_USER, team: str = "") -> None:
        users = Repository(self.stock.database)
        users.create_user(name, PASSWORD, role, apps=list(apps))
        if team:
            users.set_teams(name, [team], restricted=True)
        self.client.cookies.clear()
        assert login(self.client, name, PASSWORD).status_code == 303


APP, DB, ADMIN, LONE = (
    "app01.example.org",
    "db01.example.org",
    "verwaltung01.example.org",
    "still01.example.org",
)
NET = "Clients Nord"


def post(client: TestClient, url: str, **fields: str):
    token = csrf_from(client.get("/account").text)
    values = {"purpose": "Datenabgleich", **fields, "csrf_token": token}
    return client.post(url, data=values, follow_redirects=False)


def fill(client: TestClient, settings: Settings) -> World:
    stock = Stock(Database(settings.database_path))
    app = stock.server(
        APP, ("10.0.10.5", "10.0.10.0/24"), team="Team A", products="Shop", environment="Produktion"
    )
    db = stock.server(
        DB, ("10.0.20.5", "10.0.20.0/24"), team="Team A", products="Shop", environment="Test"
    )
    admin = stock.server(ADMIN, ("10.0.30.5", "10.0.30.0/24"), team="Team B")
    lone = stock.server(LONE, ("10.0.40.5", "10.0.40.0/24"), team="Team B", products="Archiv")
    return World(client, settings, stock, app, db, admin, lone, stock.net(NET, "10.9.0.0/16"))


@pytest.fixture
def world(tmp_path: Path):
    settings = load_settings_api(base_env(tmp_path))
    with make_client(settings) as client:
        assert login(client).status_code == 303
        yield fill(client, settings)


def rows(page: str) -> list[str]:
    """Die Zeilen der Liste ohne Auszeichnung."""
    body = page[page.index('id="liste"') :]
    found = re.findall(r"<tr>\s*<td.*?</tr>", body, re.DOTALL)
    return [" ".join(re.sub(r"<[^>]+>", " ", item).split()) for item in found]


def nodes(page: str) -> dict[str, str]:
    """Beschriftung → Klassen der Knoten im Graphen."""
    found = re.findall(r'<a class="(conn-node [^"]+)".*?<text[^>]*>([^<]+)</text>', page)
    return {label: classes for classes, label in found}


def tab(world: World, system: int) -> str:
    page = world.client.get(f"/systems/systems/{system}").text
    start = page.index('id="verbindungen" data-tab-panel')
    return page[start : page.index("data-tab-panel", start + 40)]


# --- Quellen --------------------------------------------------------------------------------


def test_sources_between_two_servers_are_one_connection(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.20.5", "5432", text="Datenbank")
    world.stock.needs(world.app, "shop", world.db, "sqldienst")
    world.stock.parent(world.app, world.db)
    assert world.add(APP, DB, protocol="tcp", ports="5432").status_code == 303
    [line] = rows(world.client.get(PAGE).text)
    assert line.startswith(f"{APP} {DB} Firewall-Regel (erlaubt) TCP 5432 Datenbank Regel")
    assert "Dienst-Abhängigkeit shop braucht sqldienst" in line
    assert "Hängt ab von" in line
    assert "von Hand TCP 5432 Datenabgleich" in line
    assert line.endswith("Regel dokumentiert")


def test_rule_at_the_other_server_points_in_the_same_direction(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.20.5", "5432")
    world.stock.rule(world.db, "destination", "10.0.10.5", "1433")
    [line] = rows(world.client.get(PAGE).text)
    assert "TCP 5432" in line
    assert "TCP 1433" in line
    # Die Gegenrichtung ist eine eigene Verbindung.
    world.stock.rule(world.db, "source", "10.0.10.5", "8443")
    assert len(rows(world.client.get(PAGE).text)) == 2


def test_a_net_stays_one_end_and_names_the_servers_in_it(world: World) -> None:
    world.stock.rule(world.app, "destination", "10.9.0.0/16")
    world.stock.rule(world.db, "destination", "10.0.0.0/18")
    inside = world.stock.server("client-tool.example.org", ("10.9.1.7", ""), products="Tool")
    page = world.client.get(PAGE).text
    assert len(rows(page)) == 2
    assert f'<a href="/firewall/servers/{world.net}">{NET}</a>' in page
    page = world.client.get(PAGE, params={"produkt": "Shop", "knoten": f"n{world.net}"}).text
    panel = page[page.index('id="auswahl"') : page.index('id="conn-status"')]
    assert f'<li><a href="/systems/systems/{inside}#verbindungen">client-tool' in panel
    page = world.client.get(PAGE, params={"produkt": "Shop", "knoten": "p:10.0.0.0/18"}).text
    panel = page[page.index('id="auswahl"') : page.index('id="conn-status"')]
    assert 'Bekannte Server darin <span class="muted">(4)</span>' in panel


def test_sap_database_and_free_text_peer(world: World) -> None:
    world.stock.sap("H01", DB)
    world.stock.rule(world.app, "source", "Lieferant Nord", "22")
    assert world.add("Lieferant nord", APP, foreign="1").status_code == 303
    found = rows(world.client.get(PAGE).text)
    assert any(line.startswith(f"SAP-System H01 SAP-System {DB} HANA") for line in found)
    assert any(line.startswith(f"{APP} Lieferant Nord Fremdsystem") for line in found)
    # Derselbe Name in anderer Schreibweise ist dasselbe Fremdsystem.
    graph = nodes(world.client.get(PAGE, params={"produkt": "Shop"}).text)
    assert sorted(graph) == ["Lieferant Nord", "SAP-System H01", "app01", "db01"]


# --- Abgleich -------------------------------------------------------------------------------

A, B = ("10.0.10.5", "10.0.10.0/24"), ("10.0.20.5", "10.0.20.0/24")


@pytest.mark.parametrize(
    ("rules", "protocol", "ports", "expected"),
    [
        ([], "", "", CHECK_MISSING),
        ([(True, "10.0.10.5", "10.0.20.5", "tcp", "443")], "", "", CHECK_OK),
        # Eingetragen am Ziel, über Netze auf beiden Seiten.
        ([(False, "10.0.20.0/24", "10.0.0.0/19", "tcp", "443")], "tcp", "443", CHECK_OK),
        # Falsche Richtung, falsches Protokoll, falscher Port.
        ([(False, "10.0.10.5", "10.0.20.5", "tcp", "443")], "", "", CHECK_MISSING),
        ([(True, "10.0.10.5", "10.0.20.5", "udp", "443")], "tcp", "443", CHECK_MISSING),
        ([(True, "10.0.10.5", "10.0.20.5", "tcp", "443")], "tcp", "443, 8443", CHECK_MISSING),
        # Zwei Regeln decken den Bereich zusammen ab, auch direkt aneinander.
        (
            [
                (True, "10.0.10.5", "10.0.20.5", "tcp", "8000-8010"),
                (True, "10.0.10.5", "10.0.20.0/24", "tcp", "8011-8020"),
            ],
            "tcp",
            "8005-8015",
            CHECK_OK,
        ),
    ],
)
def test_check_against_the_rules(rules, protocol: str, ports: str, expected: str) -> None:
    assert RuleBook(rules).check([A], [B], protocol, ports) == expected


def test_check_without_network_or_in_the_same_one() -> None:
    book = RuleBook([])
    assert book.check([A], [("10.0.10.9", "10.0.10.0/24")], "", "") == ""
    assert book.check([A], [("10.0.10.9", "")], "", "") == ""
    assert book.check([A], [("10.0.20.9", "")], "", "") == CHECK_UNKNOWN
    assert book.check([A], [], "", "") == CHECK_UNKNOWN
    assert book.check([A], [("2001:db8::1", "2001:db8::/64")], "", "") == CHECK_UNKNOWN
    # Viele Regeln: mehr Ports, als ein einzelnes Feld fasst.
    many = [(True, A[0], B[0], "tcp", str(port)) for port in range(1000, 1200, 2)]
    assert RuleBook(many).check([A], [B], "tcp", "1198") == CHECK_OK


def test_reported_addresses_only_fill_gaps() -> None:
    reported = [("169.254.1.1", ""), ("10.0.10.5", "10.0.10.0/24"), ("10.0.50.1", "10.0.50.0/24")]
    assert check_addresses([("10.0.10.5", "")], reported) == (("10.0.10.5", "10.0.10.0/24"),)
    assert check_addresses([], reported) == tuple(reported[1:])


def test_hint_with_link_to_the_new_rule(world: World) -> None:
    world.stock.needs(world.app, "shop", world.db, "sqldienst")
    page = world.client.get(PAGE).text
    assert rows(page)[0].count("Keine Regel dokumentiert") == 1
    assert f'href="/firewall/rules/new?name={APP}">Regel anlegen' in page
    assert len(rows(world.client.get(PAGE, params={"nur": "ohne-regel"}).text)) == 1
    world.stock.rule(world.app, "source", "10.0.20.0/24")
    assert "Keine Regel dokumentiert" not in rows(world.client.get(PAGE).text)[0]
    assert rows(world.client.get(PAGE, params={"nur": "ohne-regel"}).text + 'id="liste"') == []


def test_parent_alone_gives_no_hint(world: World) -> None:
    world.stock.parent(world.app, world.admin)
    [line] = rows(world.client.get(PAGE).text)
    assert line.endswith("Hängt ab von —")


# --- Rechte ---------------------------------------------------------------------------------


def test_without_the_firewall_app_neither_rules_nor_check(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.30.5", text="Verwaltung")
    world.stock.needs(world.app, "shop", world.db, "sqldienst")
    assert world.add(NET, APP).status_code == 303
    world.user("ohne", "systems")
    page = world.client.get(PAGE).text
    assert len(rows(page)) == 2
    for hidden in ("Verwaltung</span>", "<th>Abgleich</th>", "Keine Regel", "10.9.0.0/16"):
        assert hidden not in page
    assert f'<option value="{NET}">' not in world.client.get(f"{PAGE}/new").text
    assert "Keine Regel" not in tab(world, world.app)


def test_reader_of_the_firewall_gets_the_hint_without_the_link(world: World) -> None:
    world.stock.needs(world.app, "shop", world.db, "sqldienst")
    world.user("leser", "systems", "firewall", role=ROLE_VIEWER)
    page = world.client.get(PAGE).text
    assert "Keine Regel dokumentiert" in rows(page)[0]
    assert "Regel anlegen" not in page
    assert "/connections/new" not in page
    assert world.client.get(f"{PAGE}/new").status_code == 403
    assert world.add(APP, DB).status_code == 403


def test_restricted_user_sees_foreign_ends_by_name_only(world: World) -> None:
    world.stock.needs(world.app, "shop", world.admin, "geheimdienst")
    world.stock.needs(world.lone, "archivdienst", world.app, "shop")
    world.stock.needs(world.lone, "archivdienst", world.admin, "geheimdienst")
    world.stock.rule(world.app, "source", "10.0.30.5", "8443")
    world.stock.rule(world.admin, "destination", "10.0.10.5", "9443", text="Fremde Regel")
    assert world.add(APP, ADMIN, purpose="Sicherung").status_code == 303
    world.user("eng", "systems", "firewall", team="Team A")
    page = world.client.get(PAGE).text
    found = rows(page)
    # Die Verbindung zwischen zwei fremden Servern fehlt, die beiden anderen stehen da.
    assert len(found) == 2
    assert f"{ADMIN}</span>" in page
    assert f"/systems/systems/{world.admin}" not in page
    assert "shop braucht einen Dienst dort" in page
    assert "ein Dienst dort braucht shop" in page
    for hidden in ("geheimdienst", "archivdienst", "Fremde Regel", "9443", "Team B"):
        assert hidden not in page
    # Der Eintrag berührt einen fremden Server: lesen ja, ändern nein.
    assert "Sicherung" in page
    assert "/edit" not in page
    assert world.client.get(f"{PAGE}/1/edit").status_code == 404
    assert post(world.client, f"{PAGE}/1/delete", confirm="1").status_code == 404
    # Ausgangspunkt sind nur eigene Server.
    assert nodes(world.client.get(PAGE, params={"server": ADMIN}).text) == {}
    graph = nodes(world.client.get(PAGE, params={"server": APP}).text)
    assert "outer" in graph["verwaltung01"]
    panel = world.client.get(PAGE, params={"server": APP, "knoten": f"s{world.admin}"}).text
    assert f"/systems/systems/{world.admin}" not in panel
    # Im Formular stehen nur eigene Server.
    form = world.client.get(f"{PAGE}/new").text
    assert f'<option value="{DB}">' in form
    assert f'<option value="{ADMIN}">' not in form
    assert world.add(APP, ADMIN).status_code == 400


def test_the_check_counts_rules_the_user_does_not_see(world: World) -> None:
    world.stock.needs(world.app, "shop", world.admin, "dienst")
    world.stock.rule(world.admin, "destination", "10.0.10.5")
    world.user("eng", "systems", "firewall", team="Team A")
    [line] = rows(world.client.get(PAGE).text)
    assert "Firewall-Regel" not in line
    assert line.endswith("Regel dokumentiert")


# --- Seite, Graph, Export -------------------------------------------------------------------


def test_start_shows_products_and_the_list_but_no_graph(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.30.5")
    page = world.client.get(PAGE).text
    assert "conn-graph-title" not in page
    assert '<strong>Shop</strong><span class="muted">2 Server · 1 Verbindung</span>' in page
    assert '<strong>Archiv</strong><span class="muted">1 Server · 0 Verbindungen</span>' in page
    assert len(rows(page)) == 1
    assert 'aria-current="page">Verbindungen</a>' in page


def test_scope_and_filters(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.20.5")
    world.stock.rule(world.app, "destination", "10.9.0.0/16")
    world.stock.rule(world.app, "source", "10.0.30.5")
    world.stock.rule(world.admin, "source", "10.0.40.5")

    def graph(**params: str) -> dict[str, str]:
        return nodes(world.client.get(PAGE, params=params).text)

    direct = graph(produkt="Shop")
    assert set(direct) == {"app01", "db01", "verwaltung01", NET}
    assert "core" in direct["app01"]
    assert "outer" in direct[NET]
    assert set(graph(produkt="shop", umfang="nur")) == {"app01", "db01"}
    assert set(graph(produkt="Shop", umfang="zwei")) == {*direct, "still01"}
    assert set(graph(produkt="Shop", umgebung="Test")) == {"app01", "db01"}
    assert set(graph(team="Team B", umfang="nur")) == {"verwaltung01", "still01"}
    assert set(graph(server="db01")) == {"app01", "db01"}
    assert "Kein Server passt" in world.client.get(PAGE, params={"produkt": "Nichts"}).text


def test_tenant_filter(world: World) -> None:
    """Ein Server mit mehreren Mandanten passt zu jedem; ohne Mandanten keine Auswahl."""
    assert 'name="mandant"' not in world.client.get(PAGE).text
    both = world.stock.server("mandant01", ("10.0.50.5", "10.0.50.0/24"), tenants="Nord, Süd")
    world.stock.server("mandant02", ("10.0.60.5", "10.0.60.0/24"), tenants="Süd", products="Shop")
    world.stock.rule(both, "source", "10.0.60.5")
    world.stock.rule(both, "source", "10.0.10.5")

    def page(**params: str) -> str:
        return world.client.get(PAGE, params=params).text

    north = nodes(page(mandant="nord"))
    assert "core" in north["mandant01"]
    assert "outer" in north["mandant02"]
    assert "outer" in north["app01"]
    south = page(mandant="Süd", umfang="nur")
    assert set(nodes(south)) == {"mandant01", "mandant02"}
    assert '<option value="Süd" selected>Süd</option>' in south
    assert "nur die gewählten Server" in south
    assert set(nodes(page(mandant="Süd", produkt="Shop", umfang="nur"))) == {"mandant02"}
    # Der Filter bleibt beim Wechsel des Umfangs und im Export erhalten.
    assert "/systems/connections?mandant=S%C3%BCd&amp;umfang=zwei#netzgraph" in south
    export = world.client.get(f"{PAGE}.csv", params={"mandant": "Süd", "umfang": "nur"}).text
    assert "mandant02" in export
    assert "app01" not in export


def test_tenant_choices_only_from_own_servers(world: World) -> None:
    world.stock.server("eigen01", ("10.0.50.5", "10.0.50.0/24"), team="Team A", tenants="Nord")
    world.stock.server("fremd01", ("10.0.60.5", "10.0.60.0/24"), team="Team B", tenants="Süd")
    world.user("eng", "systems", "firewall", team="Team A")
    page = world.client.get(PAGE).text
    assert '<option value="Nord">Nord</option>' in page
    assert "Süd" not in page
    assert nodes(world.client.get(PAGE, params={"mandant": "Süd"}).text) == {}


def test_selection_works_without_a_script(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.20.5", "5432")
    page = world.client.get(PAGE, params={"produkt": "Shop", "knoten": f"s{world.db}"}).text
    graph = nodes(page)
    assert "chosen" in graph["db01"]
    assert "near" in graph["app01"]
    panel = page[page.index('id="auswahl"') : page.index('id="conn-status"')]
    assert "TCP 5432" in panel
    assert world.client.get(PAGE, params={"produkt": "Shop", "knoten": "x9"}).status_code == 200


def test_csv_names_every_source(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.20.5", "5432", text="Datenbank")
    world.stock.needs(world.app, "shop", world.db, "sqldienst")
    world.stock.rule(world.admin, "source", "10.0.40.5")
    answer = world.client.get(f"{PAGE}.csv", params={"produkt": "Shop"})
    lines = list(csv.reader(io.StringIO(answer.text.lstrip(chr(0xFEFF))), delimiter=";"))
    ends, ok = [APP, "Server", DB, "Server"], "Regel dokumentiert"
    assert lines[1:] == [
        [*ends, "Firewall-Regel (erlaubt)", "TCP", "5432", "Datenbank", ok],
        [*ends, "Dienst-Abhängigkeit", "", "", "shop braucht sqldienst", ok],
    ]


def _star(count: int) -> tuple[list[Party], list[Connection]]:
    net = Party("n1", "net", NET)
    admin = Party("s0", "server", ADMIN, system_id=0)
    servers = [
        Party(f"s{n}", "server", f"app{n:03d}.example.org", system_id=n)
        for n in range(1, count + 1)
    ]
    rule = [Evidence(SOURCE_RULE)]
    links = [Connection(net, item, rule) for item in servers]
    links += [Connection(item, admin, rule) for item in servers]
    return servers, links


def test_layout_puts_sources_left_and_targets_right() -> None:
    servers, links = _star(60)
    graph = layout(servers, links)
    assert graph is not None
    place = {node.party.key: node for node in graph.nodes}
    assert place["n1"].x < place["s1"].x < place["s0"].x
    assert len({(node.x, node.y) for node in graph.nodes}) == 62
    assert {node.x for key, node in place.items() if key not in ("n1", "s0")} == {place["s1"].x}
    # Die einzelnen Knoten außen stehen oben im sichtbaren Teil, nicht weit unten.
    assert place["n1"].y < 400
    assert place["n1"].label == NET
    assert place["s1"].label == "app001"


def test_layout_gives_up_when_unreadable(world: World) -> None:
    assert layout(*_star(MAX_NODES - 2)) is not None
    assert layout(*_star(MAX_NODES - 1)) is None
    for number in range(MAX_NODES + 1):
        world.stock.server(f"viele{number:03d}.example.org", products="Groß")
    page = world.client.get(PAGE, params={"produkt": "Groß"}).text
    assert "conn-graph-title" not in page
    assert "sind als Graph nicht lesbar" in page


def test_scopes_of_a_chain() -> None:
    a, b, c, d = (Party(key, "server", key) for key in "abcd")
    chain = [Connection(a, b), Connection(b, c), Connection(c, d)]
    assert in_scope(chain, {"a", "b"}, SCOPE_ONLY) == chain[:1]
    assert in_scope(chain, {"a"}, SCOPE_DIRECT) == chain[:1]
    assert in_scope(chain, {"a"}, SCOPE_TWO) == chain[:2]


def test_names_match_exactly_before_partly() -> None:
    names = {"1": "web1.example.org", "2": "web10.example.org", "3": "db1.example.org"}
    assert match_names(names, "WEB1") == {"1"}
    assert match_names(names, "web1.example.org") == {"1"}
    assert match_names(names, "web") == {"1", "2"}
    assert match_names(names, "") == {"1", "2", "3"}


# --- Reiter ---------------------------------------------------------------------------------


def test_tab_of_a_server_shows_both_directions(world: World) -> None:
    world.stock.rule(world.app, "source", "10.0.20.5", "5432")
    world.stock.rule(world.app, "destination", "10.9.0.0/16", "8443")
    world.stock.rule(world.admin, "source", "10.0.40.5", "2222")
    panel = tab(world, world.app)
    out, incoming = panel.index("Ausgehend"), panel.index("Eingehend")
    assert out < panel.index("TCP 5432") < incoming < panel.index("TCP 8443")
    assert "2222" not in panel
    assert f'href="/systems/connections?server={APP}#netzgraph"' in panel
    assert f'href="/systems/connections/new?system={world.app}"' in panel


def test_tab_without_content_only_for_writers(world: World) -> None:
    assert panel_text(tab(world, world.lone)).count("Keine bekannt.") == 2
    world.user("leser", "systems", "firewall", role=ROLE_VIEWER)
    assert 'id="tab-verbindungen"' not in world.client.get(f"/systems/systems/{world.lone}").text


def panel_text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


# --- Pflege ---------------------------------------------------------------------------------


def test_add_change_delete(world: World) -> None:
    answer = post(
        world.client,
        f"{PAGE}/new?system={world.app}",
        source="app01",
        target=DB,
        protocol="tcp",
        ports="443, 80",
    )
    assert answer.headers["location"] == (
        f"/systems/systems/{world.app}?msg=connection_added#verbindungen"
    )
    assert world.stock.manual() == [
        (world.app, 0, world.db, None, "", "tcp", "80, 443", "Datenabgleich")
    ]
    form = world.client.get(f"{PAGE}/1/edit").text
    assert f'value="{DB}" maxlength' in form
    assert 'value="80, 443"' in form
    # Gegenrichtung: Netz nach Server.
    assert post(world.client, f"{PAGE}/1/edit", source=NET, target=APP).status_code == 303
    assert world.stock.manual() == [(world.app, 1, None, world.net, "", "", "", "Datenabgleich")]
    assert post(world.client, f"{PAGE}/1/delete").status_code == 400
    assert post(world.client, f"{PAGE}/1/delete", confirm="1").status_code == 303
    assert world.stock.manual() == []
    assert world.stock.audit() == [
        ("Verbindung eintragen", f"{APP} → {DB}: Datenabgleich (TCP 80, 443)"),
        (
            "Eingetragene Verbindung bearbeiten",
            f"{APP} → {DB}: Datenabgleich (TCP 80, 443) → jetzt {NET} → {APP}: Datenabgleich",
        ),
        ("Eingetragene Verbindung löschen", f"{NET} → {APP}: Datenabgleich"),
    ]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"source": APP, "target": APP}, "Quelle und Ziel sind derselbe Server"),
        ({"source": APP, "target": "unbekannt"}, "steht nicht zur Auswahl"),
        ({"source": NET, "target": "x", "foreign": "1"}, "Mindestens ein Ende muss ein Server"),
        ({"source": "", "target": DB}, "Bitte einen Server, ein Client-Netz"),
        ({"source": APP, "target": DB, "purpose": " "}, "wofür die Verbindung da ist"),
        ({"source": APP, "target": DB, "ports": "443"}, "gehört das Protokoll"),
        ({"source": APP, "target": DB, "protocol": "tcp", "ports": "70000"}, "1 und 65535"),
        ({"source": APP, "target": DB, "protocol": "icmp"}, "TCP, UDP oder keine Angabe"),
        ({"source": APP, "target": "f" * 101, "foreign": "1"}, "Höchstens 100 Zeichen"),
    ],
)
def test_wrong_input_stays_in_the_form(world: World, fields: dict[str, str], message: str) -> None:
    answer = post(world.client, f"{PAGE}/new", **fields)
    assert answer.status_code == 400
    assert message in answer.text
    assert world.stock.manual() == []
    assert world.stock.audit() == []


def test_the_same_connection_twice_is_refused(world: World) -> None:
    assert world.add(APP, DB).status_code == 303
    again = world.add(APP, DB, purpose="Anderer Zweck")
    assert again.status_code == 400
    assert "Diese Verbindung ist schon eingetragen" in again.text
    assert world.add(DB, APP).status_code == 303
    assert world.add(APP, DB, protocol="tcp", ports="22").status_code == 303


def test_a_missing_csrf_token_changes_nothing(world: World) -> None:
    fields = {"source": APP, "target": DB, "purpose": "x"}
    assert world.client.post(f"{PAGE}/new", data=fields).status_code == 403
    assert world.stock.manual() == []


def test_deleting_a_server_or_net_removes_its_connections(world: World) -> None:
    assert world.add(APP, DB).status_code == 303
    assert world.add(NET, ADMIN).status_code == 303
    assert world.add(ADMIN, "Lieferant", foreign="1").status_code == 303
    assert "von Hand gepflegten Verbindungen" in (
        world.client.get(f"/systems/systems/{world.db}/delete").text
    )
    assert post(world.client, f"/systems/systems/{world.db}/delete").status_code == 303
    assert len(world.stock.manual()) == 2
    with world.stock.database.transaction() as conn:
        conn.execute("DELETE FROM servers WHERE id = ?", (world.net,))
    assert [row[4] for row in world.stock.manual()] == ["Lieferant"]


def test_merging_two_systems_keeps_their_connections(world: World) -> None:
    from infraportal.systems.repositories.systems import _merge_into

    with world.stock.database.transaction() as conn:
        other = conn.execute(
            "INSERT INTO systems (name, first_report_at, last_report_at) VALUES ('alt', ?, ?)",
            (STAMP, STAMP),
        ).lastrowid
        assert other is not None
        for own, peer in ((other, world.db), (world.admin, other), (other, world.app)):
            conn.execute(
                "INSERT INTO system_connections (system_id, peer_system_id, purpose, created_at,"
                " updated_at) VALUES (?, ?, 'x', '', '')",
                (own, peer),
            )
        _merge_into(conn, world.app, other)
    assert [(row[0], row[2]) for row in world.stock.manual()] == [
        (world.app, world.db),
        (world.admin, world.app),
    ]


def test_works_without_the_firewall_application(tmp_path: Path) -> None:
    settings = load_settings_api({**base_env(tmp_path), **only_apps("systems")})
    with make_client(settings) as client:
        assert login(client).status_code == 303
        world = fill(client, settings)
        world.stock.rule(world.app, "source", "10.0.20.5")
        assert world.add(APP, DB).status_code == 303
        page = client.get(PAGE, params={"produkt": "Shop"}).text
        assert set(nodes(page)) == {"app01", "db01"}
        assert "Firewall-Regel" not in page
        assert "Keine Regel" not in page

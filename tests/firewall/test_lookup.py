"""Adresse nachschlagen, DNS-Hinweis beim Speichern, Überwachungsziele am Server (seit 1.28.0)."""

from __future__ import annotations

import socket

import pytest

from infraportal import dnslookup
from infraportal.config import Settings
from infraportal.db import Database, to_db_timestamp, utc_now

from .conftest import PrefixedClient, create_server, csrf_from, server_id_from


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, ...]]:
    """Tabelle Name zu Adressen; alles andere ist nicht auflösbar."""
    table: dict[str, tuple[str, ...]] = {}

    def resolve(name: str) -> tuple[str, ...]:
        if name not in table:
            raise socket.gaierror("unbekannt")
        return table[name]

    monkeypatch.setattr(dnslookup, "_resolve", resolve)
    return table


def lookup(client: PrefixedClient, path: str = "/servers/new", **fields: str):
    page = client.get(path)
    data = {
        "name": "web01",
        "ip_address": "",
        "network": "",
        "vlan": "",
        "products": "",
        "team": "",
        "description": "",
        "lookup": "1",
        "csrf_token": csrf_from(page.text),
    }
    data.update(fields)
    return client.post(path, data=data, follow_redirects=False)


def test_lookup_fills_address_and_saves_nothing(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    dns["web01"] = ("10.0.10.5", "10.0.10.6")
    response = lookup(logged_in)
    assert response.status_code == 200
    assert 'name="ip_address" value="10.0.10.5"' in response.text
    assert "10.0.10.5, 10.0.10.6" in response.text
    assert "Die erste steht jetzt im Feld IP-Adresse" in response.text
    assert "web01" not in logged_in.get("/").text


def test_lookup_takes_network_and_vlan_from_server_in_same_network(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    create_server(logged_in, name="db01.example.org", ip_address="10.0.10.9", vlan="110")
    dns["web01"] = ("10.0.10.5",)
    response = lookup(logged_in)
    assert 'name="network" value="10.0.10.0/24"' in response.text
    assert 'name="vlan" value="110"' in response.text
    assert "von <strong>db01.example.org</strong> übernommen" in response.text


def test_lookup_keeps_an_address_that_is_already_entered(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    dns["web01"] = ("10.0.10.5",)
    response = lookup(logged_in, ip_address="10.0.99.1")
    assert 'name="ip_address" value="10.0.99.1"' in response.text
    assert "war schon ausgefüllt" in response.text


def test_lookup_without_answer_says_so(logged_in: PrefixedClient) -> None:
    response = lookup(logged_in, name="gibtsnicht")
    assert response.status_code == 200
    assert "keine Adresse gefunden: nicht auflösbar" in response.text
    assert 'name="ip_address" value=""' in response.text


def test_lookup_works_on_the_edit_form_without_saving(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    server_id = server_id_from(create_server(logged_in))
    dns["web01"] = ("10.0.10.77",)
    response = lookup(logged_in, f"/servers/{server_id}/edit", ip_address="10.0.10.5")
    assert response.status_code == 200
    assert "10.0.10.77" in response.text
    assert "10.0.10.77" not in logged_in.get(f"/servers/{server_id}").text


def test_lookup_needs_the_csrf_token(logged_in: PrefixedClient) -> None:
    response = logged_in.post(
        "/servers/new", data={"name": "web01", "lookup": "1", "csrf_token": "x"}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("addresses", "hint", "text"),
    [
        (("10.0.10.5",), "", ""),
        (("10.0.99.9",), "mismatch", "zeigt der Name auf eine andere Adresse"),
        (None, "unknown", "ließ sich per DNS nicht auflösen"),
    ],
)
def test_saving_reports_what_dns_says(
    logged_in: PrefixedClient,
    dns: dict[str, tuple[str, ...]],
    addresses: tuple[str, ...] | None,
    hint: str,
    text: str,
) -> None:
    if addresses is not None:
        dns["web01.example.org"] = addresses
    response = create_server(logged_in)
    assert response.status_code == 303
    location = response.headers["location"]
    assert ("dns=" + hint in location) if hint else ("dns=" not in location)
    page = logged_in.get(location).text
    assert "Server wurde angelegt." in page
    if text:
        assert text in page
    else:
        assert "per DNS" not in page
        assert "Laut DNS" not in page


def add_target(settings: Settings, host: str, address: str, result: str = "ok") -> None:
    now = to_db_timestamp(utc_now())
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "INSERT INTO monitor_targets (host, port, origin, created_at, result, address,"
            " last_check_at) VALUES (?, 443, 'manual', ?, ?, ?, ?)",
            (host, now, result, address, now),
        )


def test_server_page_lists_its_monitor_targets(
    logged_in: PrefixedClient, settings: Settings
) -> None:
    server_id = server_id_from(create_server(logged_in))
    add_target(settings, "web01.firma.example", "10.0.10.5")
    add_target(settings, "alias.firma.example", "10.0.10.5")
    add_target(settings, "fremd.firma.example", "10.0.77.1")
    page = logged_in.get(f"/servers/{server_id}").text
    # Seit dem einheitlichen Seitenaufbau ein Reiter hinter den Regeln.
    section = page[page.index('id="monitoring" data-tab-panel') :]
    assert "Überwachung <span" in section
    assert "(2)" in section
    assert "web01.firma.example:443" in section
    assert "Adresse und Name" in section
    assert "alias.firma.example:443" in section
    assert "fremd.firma.example" not in section


def test_server_page_without_targets_says_so(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in))
    page = logged_in.get(f"/servers/{server_id}").text
    assert "Kein Überwachungsziel mit einer Adresse oder dem Namen dieses Servers." in page


def test_monitoring_page_links_the_server(logged_in: PrefixedClient, settings: Settings) -> None:
    server_id = server_id_from(create_server(logged_in))
    add_target(settings, "web01.firma.example", "10.0.10.5")
    add_target(settings, "fremd.firma.example", "10.0.77.1")
    page = logged_in.get("http://testserver/certmanager/monitoring").text
    assert "<th>Server</th>" in page
    assert f'href="/firewall/servers/{server_id}" title="Zuordnung über Adresse und Name"' in page
    assert page.count('href="/firewall/servers/') == 1


def test_button_takes_all_addresses_without_saving(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    create_server(
        logged_in,
        name="db01.example.org",
        ip_address="10.0.11.9",
        network="10.0.11.0/24",
        vlan="111",
    )
    dns["web01"] = ("10.0.10.5", "10.0.11.6", "10.0.12.7")
    first = lookup(logged_in)
    assert 'name="lookup_all"' in first.text
    assert "trägt 10.0.11.6, 10.0.12.7 unter" in first.text
    response = lookup(logged_in, lookup_all="1", ip_address="10.0.10.5")
    assert response.status_code == 200
    assert 'name="ip_address" value="10.0.10.5"' in response.text
    assert 'name="addr-0-ip_address" value="10.0.11.6"' in response.text
    assert 'name="addr-0-network" value="10.0.11.0/24"' in response.text
    assert 'name="addr-0-vlan" value="111"' in response.text
    assert 'name="addr-1-ip_address" value="10.0.12.7"' in response.text
    assert "2 Adressen stehen jetzt unter" in response.text
    assert 'name="lookup_all"' not in response.text
    assert "web01" not in logged_in.get("/").text


def test_take_all_keeps_addresses_that_are_already_there(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    dns["web01"] = ("10.0.10.5", "10.0.11.6")
    fields = {"addr-0-ip_address": "10.0.11.6", "addr-0-network": "", "addr-0-vlan": "7"}
    response = lookup(logged_in, lookup_all="1", ip_address="10.0.10.5", **fields)
    assert response.text.count('value="10.0.11.6"') == 1
    assert 'name="addr-0-vlan" value="7"' in response.text
    assert "stehen jetzt unter" not in response.text


def test_single_address_offers_no_take_all_button(
    logged_in: PrefixedClient, dns: dict[str, tuple[str, ...]]
) -> None:
    dns["web01"] = ("10.0.10.5",)
    assert 'name="lookup_all"' not in lookup(logged_in).text


def visible_rows(html: str) -> tuple[int, int]:
    """(sichtbare, ausgeblendete) Zeilen für weitere Adressen."""
    hidden = html.count("data-address-row hidden")
    return html.count("data-address-row") - hidden, hidden


def test_new_server_shows_exactly_one_empty_address_row(logged_in: PrefixedClient) -> None:
    page = logged_in.get("/servers/new").text
    assert visible_rows(page) == (1, 14)
    assert "/-/static/address-rows.js" in page


def test_one_more_empty_row_follows_the_filled_ones(logged_in: PrefixedClient) -> None:
    fields = {
        "addr-0-ip_address": "10.0.11.6",
        "addr-0-network": "",
        "addr-0-vlan": "",
        "addr-1-ip_address": "10.0.12.7",
        "addr-1-network": "",
        "addr-1-vlan": "",
    }
    server_id = server_id_from(create_server(logged_in, **fields))
    page = logged_in.get(f"/servers/{server_id}/edit").text
    assert visible_rows(page) == (3, 12)

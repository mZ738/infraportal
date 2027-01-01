"""Gleichzeitiges Bearbeiten von Servern und Client-Netzen."""

from __future__ import annotations

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import Repository as UserRepository
from infraportal.systems.models import INVENTORY_EXTERN, INVENTORY_TITLES

from ..formulare import conflicting_saves, page_form
from .conftest import TEST_PASSWORD, PrefixedClient, create_server, login
from .test_client_netze import net_id, new_net

ROOT = "http://testserver"
SERVER = f"{ROOT}/systems/servers/1/edit"


def server_form(client: PrefixedClient) -> dict[str, str]:
    return page_form(client.get(SERVER).text, "ip_address")


def save(client: PrefixedClient, url: str, data: dict[str, str]) -> None:
    answer = client.post(url, data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text[:2000]


def with_owner(client: PrefixedClient, settings: Settings) -> dict[str, str]:
    """Ein Server mit Verantwortlicher; ohne sie nimmt das Formular nichts an.

    Liefert die Nummern der Personen."""
    users = UserRepository(Database(settings.database_path))
    numbers = {
        name: str(users.create_user(name, TEST_PASSWORD, "user", apps=["systems"]).id)
        for name in ("anna", "ben")
    }
    assert login(client).status_code == 303
    create_server(client, resp_owner=numbers["anna"])
    save(client, SERVER, {**server_form(client), "resp_owner": numbers["anna"]})
    return numbers


def test_server_fields_of_all_three_parts_are_compared(
    client: PrefixedClient, settings: Settings
) -> None:
    people = with_owner(client, settings)
    opened = server_form(client)
    save(
        client,
        SERVER,
        {
            **opened,
            "team": "Netze",
            "external": "1",
            "inventory": INVENTORY_EXTERN,
            "resp_deputy": people["ben"],
        },
    )
    theirs = server_form(client)
    refused = client.post(SERVER, data={**opened, "description": "von mir"})
    assert refused.status_code == 409
    for text in ("Netze", "ja", "ben", INVENTORY_TITLES[INVENTORY_EXTERN]):
        assert f'<span class="stored-value">{text}</span>' in refused.text
    assert server_form(client) == theirs
    again = page_form(refused.text, "ip_address")
    save(client, SERVER, again)
    now = server_form(client)
    assert {**theirs, "description": "von mir", "form_seen": ""} == {**now, "form_seen": ""}


def test_further_addresses_are_taken_over_with_their_numbers(
    client: PrefixedClient, settings: Settings
) -> None:
    with_owner(client, settings)
    page = conflicting_saves(
        client, SERVER, ("addr-0-ip_address", "10.0.20.5"), ("description", "von mir")
    )
    assert 'Weitere Adressen</a>: <span class="stored-value">10.0.20.5</span>' in page
    stored = server_form(client)
    again = page_form(page, "ip_address")
    assert again["addr-0-ip_address"] == "10.0.20.5"
    assert again["addr-0-id"] == stored["addr-0-id"]
    save(client, SERVER, again)
    now = server_form(client)
    assert (now["addr-0-id"], now["description"]) == (stored["addr-0-id"], "von mir")


def test_further_addresses_changed_by_both_stay_as_entered(
    client: PrefixedClient, settings: Settings
) -> None:
    with_owner(client, settings)
    page = conflicting_saves(
        client, SERVER, ("addr-0-ip_address", "10.0.20.5"), ("addr-0-ip_address", "10.0.30.5")
    )
    assert 'gespeichert ist: <span class="stored-value">10.0.20.5</span>' in page
    again = page_form(page, "ip_address")
    assert again["addr-0-ip_address"] == "10.0.30.5"
    save(client, SERVER, again)
    assert server_form(client)["addr-0-ip_address"] == "10.0.30.5"


def test_address_lookup_keeps_the_guard(client: PrefixedClient, settings: Settings) -> None:
    with_owner(client, settings)
    opened = server_form(client)
    save(client, SERVER, {**opened, "products": "Shop"})
    looked_up = client.post(SERVER, data={**opened, "description": "von mir", "lookup": "1"})
    assert looked_up.status_code == 200
    again = page_form(looked_up.text, "ip_address")
    assert again["form_seen"] == opened["form_seen"]
    assert client.post(SERVER, data=again).status_code == 409
    assert server_form(client)["products"] == "Shop"


def test_server_form_without_systems(without_systems: PrefixedClient) -> None:
    create_server(without_systems)
    url = "/servers/1/edit"
    page = conflicting_saves(without_systems, url, ("products", "Shop"), ("vlan", "12"))
    save(without_systems, url, page_form(page, "vlan"))
    now = page_form(without_systems.get(url).text, "vlan")
    assert (now["products"], now["vlan"]) == ("Shop", "12")


def test_client_net(logged_in: PrefixedClient) -> None:
    url = f"/networks/{net_id(new_net(logged_in))}/edit"
    page = conflicting_saves(logged_in, url, ("address", "10.20.0.0/16"), ("owner", "Netzteam"))
    assert "IP oder Netz</a>" in page
    save(logged_in, url, page_form(page, "owner"))
    now = page_form(logged_in.get(url).text, "owner")
    assert (now["address"], now["owner"]) == ("10.20.0.0/16", "Netzteam")

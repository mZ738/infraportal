"""Seit 3.71.0: benannte Lese-Abfragen des Firewall-Managements für andere Anwendungen."""

from __future__ import annotations

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.firewall import queries
from infraportal.firewall.repository import Repository

from .conftest import valid_server


def test_products_by_team_lists_servers_with_both_values(
    repository: Repository, user, settings: Settings
) -> None:
    database = Database(settings.database_path)
    assert queries.products_by_team(database) == []
    repository.create_server(
        valid_server(name="db01", team="Betrieb", products="Datenbank, Webserver"), user
    )
    repository.create_server(
        valid_server(name="db02", ip_address="10.0.10.7", team="betrieb", products="datenbank"),
        user,
    )
    # Ohne Sachgebiet oder ohne Produkte zählt ein Server nicht.
    repository.create_server(
        valid_server(name="db03", ip_address="10.0.10.8", products="Proxy"), user
    )
    repository.create_server(valid_server(name="db04", ip_address="10.0.10.9", team="Netz"), user)

    assert sorted(queries.products_by_team(database)) == [
        ("Betrieb", "Datenbank, Webserver"),
        ("betrieb", "datenbank"),
    ]

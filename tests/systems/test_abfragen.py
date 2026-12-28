"""Seit 3.71.0: benannte Lese-Abfragen der Anwendung Systeme für andere Anwendungen."""

from __future__ import annotations

from infraportal.config import Settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.firewall.repository import Repository as FirewallRepository
from infraportal.firewall.validation import ServerInput
from infraportal.repository import Repository
from infraportal.systems import queries
from infraportal.systems.models import ORIGIN_FIREWALL
from infraportal.systems.repositories.systems import ensure_system

from .conftest import OTHER


def test_server_defaults_reads_the_system_and_its_server(settings: Settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    user = Repository(database).create_user("ops", OTHER)
    server = ServerInput(
        name="db01.firma.example",
        ip_address="192.0.2.10",
        team="Betrieb",
        products="Datenbank, Webserver",
        applications="Lager",
    ).validated()
    FirewallRepository(database).create_server(server, user)
    with database.transaction() as conn:
        bare = ensure_system(
            conn, "web01.firma.example", ORIGIN_FIREWALL, to_db_timestamp(utc_now())
        )
    with database.connect() as conn:
        with_server = conn.execute(
            "SELECT system_id FROM servers WHERE name = ?", (server.name,)
        ).fetchone()["system_id"]

    assert queries.server_defaults(database, with_server) == queries.ServerDefaults(
        name="db01.firma.example",
        team="Betrieb",
        products="Datenbank, Webserver",
        applications="Lager",
    )
    # Ein System ohne Eintrag als Server liefert nur den Namen.
    assert queries.server_defaults(database, bare) == queries.ServerDefaults(
        name="web01.firma.example", team="", products="", applications=""
    )
    assert queries.server_defaults(database, bare + with_server + 1) is None

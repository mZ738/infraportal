"""Feld Anwendung am Server (seit 1.29.0): Migration, Formular, Liste, Filter, Export."""

from __future__ import annotations

import csv
import io
import sqlite3
from contextlib import closing

from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, latest_schema_version
from infraportal.firewall.repository import Repository

from .conftest import PrefixedClient, add_rule, create_server, csrf_from, server_id_from


def test_migration_adds_empty_field_and_keeps_servers_and_certificates(settings: Settings) -> None:
    path = settings.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = "2026-01-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:15]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 15")
        conn.execute(
            "INSERT INTO servers (id, name, products, team, created_at, updated_at)"
            " VALUES (7, 'alt', 'Produkt A', 'Netz', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO server_addresses (id, server_id, position, ip_address, network)"
            " VALUES (7, 7, 0, '10.0.10.5', '10.0.10.0/24')"
        )
        before = conn.execute("SELECT COUNT(*) FROM certificates").fetchone()[0]
    Database(path).migrate()
    assert Database(path).schema_version() == latest_schema_version() >= 16
    server = Repository(Database(path)).get_server(7)
    assert server is not None
    assert (server.name, server.products, server.team, server.applications) == (
        "alt",
        "Produkt A",
        "Netz",
        "",
    )
    with closing(sqlite3.connect(path)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(certificates)")}
        assert "applications" in columns
        assert conn.execute("SELECT COUNT(*) FROM certificates").fetchone()[0] == before


def test_field_is_saved_normalized_and_shown(logged_in: PrefixedClient) -> None:
    response = create_server(logged_in, applications=" P01 ,Q01,, p01 ")
    server_id = server_id_from(response)
    page = logged_in.get(f"/servers/{server_id}").text
    assert "<dt>Anwendung</dt>" in page
    assert "P01" in page
    assert "Q01" in page
    form = logged_in.get(f"/servers/{server_id}/edit").text
    assert 'name="applications" value="P01, Q01"' in form


def test_field_can_be_changed_and_emptied(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in, applications="P01"))
    form = logged_in.get(f"/servers/{server_id}/edit")
    data = {
        "name": "web01.example.org",
        "ip_address": "10.0.10.5",
        "network": "10.0.10.0/24",
        "vlan": "",
        "products": "",
        "applications": "",
        "team": "Betrieb",
        "description": "",
        "csrf_token": csrf_from(form.text),
    }
    assert logged_in.post(f"/servers/{server_id}/edit", data=data).status_code in (200, 303)
    assert 'name="applications" value=""' in logged_in.get(f"/servers/{server_id}/edit").text


def test_list_has_column_filter_and_search(without_systems: PrefixedClient) -> None:
    create_server(
        without_systems, name="alpha.example.org", ip_address="10.0.10.1", applications="P01, Q01"
    )
    create_server(
        without_systems, name="beta.example.org", ip_address="10.0.10.2", applications="Q01"
    )
    create_server(without_systems, name="gamma.example.org", ip_address="10.0.10.3")
    page = without_systems.get("/").text
    assert ">Anwendung</" in page or "Anwendung" in page
    assert '<option value="P01"' in page
    assert '<option value="Q01"' in page

    def names(url: str) -> list[str]:
        text = without_systems.get(url).text
        return [name for name in ("alpha", "beta", "gamma") if f">{name}.example.org</a>" in text]

    assert names("/?application=P01") == ["alpha"]
    assert names("/?application=Q01") == ["alpha", "beta"]
    assert names("/?q=P01") == ["alpha"]


def test_too_long_value_is_an_error_at_the_field(logged_in: PrefixedClient) -> None:
    response = create_server(logged_in, applications="x" * 5000)
    assert response.status_code == 400
    assert 'id="field-applications"' in response.text
    assert "Anwendung" in response.text


def test_csv_export_has_the_column(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in, applications="P01"))
    add_rule(logged_in, server_id)
    rows = list(csv.DictReader(io.StringIO(logged_in.get("/export/rules.csv").text), delimiter=";"))
    assert rows
    assert rows[0]["Anwendung"] == "P01"
    assert list(rows[0]).index("Anwendung") == list(rows[0]).index("Produkte") + 1


def test_suggestion_list_offers_used_values(logged_in: PrefixedClient) -> None:
    create_server(logged_in, applications="P01")
    form = logged_in.get("/servers/new").text
    assert 'id="field-applications"' in form
    assert "P01" in form
    lists = logged_in.get("http://testserver/suggestions").text
    assert "Anwendungen" in lists

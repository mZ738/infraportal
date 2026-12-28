from __future__ import annotations

import csv
import io

import pytest

from infraportal.csvexport import neutralize_cell
from infraportal.firewall.export import CSV_COLUMNS
from infraportal.firewall.repository import Repository

from .conftest import (
    PrefixedClient,
    add_rule,
    create_server,
    server_id_from,
    valid_server,
)


def _records(response) -> list[dict[str, str]]:
    """Datenzeilen als Dict nach Spaltenname (robust gegen neue Spalten)."""
    header, *data = _rows(response)
    assert header == list(CSV_COLUMNS)
    return [dict(zip(header, row, strict=True)) for row in data]


def _rows(response) -> list[list[str]]:
    assert response.content.startswith("﻿".encode())
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=HYPERLINK(1)", "'=HYPERLINK(1)"),
        ("+1", "'+1"),
        ("-1", "'-1"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("\tx", "'\tx"),
        ("HTTPS", "HTTPS"),
        ("8000-8100", "8000-8100"),
        ("::1", "::1"),
        ("", ""),
    ],
)
def test_neutralize_cell(raw: str, expected: str) -> None:
    assert neutralize_cell(raw) == expected


def test_export_all_rules(logged_in: PrefixedClient) -> None:
    web = server_id_from(create_server(logged_in))
    db = server_id_from(create_server(logged_in, name="db01.example.org", ip_address="10.0.10.6"))
    add_rule(logged_in, web, description="=cmd|' /C calc'!A0")
    add_rule(logged_in, db, server_role="source", peer="10.0.10.5", protocol="udp", ports="53")

    response = logged_in.get("/export/rules.csv")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert 'filename="firewall-regeln-alle.csv"' in response.headers["content-disposition"]
    db_row, web_row = _records(response)
    assert db_row == {
        "Server / System": "db01.example.org",
        "Server-IP": "10.0.10.6",
        "Server-Netz": "10.0.10.0/24",
        "Server-VLAN": "",
        "Sachgebiet": "Betrieb",
        "Produkte": "",
        "Anwendung": "",
        "Server ist": "Quelle",
        "Quelle": "10.0.10.6",
        "Ziel": "10.0.10.5",
        "Protokoll": "UDP",
        "Port": "53",
        "Mandant": "",
        "Ticket-Nr.": "",
        "Formular-Link": "",
        "Zweck": "",
        "Gegenstück-Server": "web01.example.org",
    }
    assert (web_row["Server / System"], web_row["Server ist"], web_row["Quelle"]) == (
        "web01.example.org",
        "Ziel",
        "10.0.20.0/24",
    )
    assert (web_row["Ziel"], web_row["Protokoll"], web_row["Port"]) == ("10.0.10.5", "TCP", "443")
    assert web_row["Zweck"] == "'=cmd|' /C calc'!A0"


def test_export_follows_search(logged_in: PrefixedClient) -> None:
    web = server_id_from(create_server(logged_in))
    db = server_id_from(create_server(logged_in, name="db01.example.org", ip_address="10.0.10.6"))
    add_rule(logged_in, web, peer="10.0.20.0/24")
    add_rule(logged_in, db, peer="10.0.30.0/24")

    by_network = _rows(logged_in.get("/export/rules.csv?q=10.0.30.7"))
    assert [row[0] for row in by_network[1:]] == ["db01.example.org"]
    by_text = _rows(logged_in.get("/export/rules.csv?q=web"))
    assert [row[0] for row in by_text[1:]] == ["web01.example.org"]
    response = logged_in.get("/export/rules.csv?q=nichts")
    assert 'filename="firewall-regeln-suche.csv"' in response.headers["content-disposition"]
    assert _rows(response) == [list(CSV_COLUMNS)]


def test_export_single_server(logged_in: PrefixedClient, repository: Repository, user) -> None:
    # Ein solcher Name ist kein FQDN und geht seit 1.33.0 nicht mehr über das Formular;
    # der Dateiname muss für ältere Namen dieser Art weiter bereinigt werden.
    web = repository.create_server(valid_server(name="Web Proxy/Ü", ip_address="10.0.10.5"), user)
    other = server_id_from(
        create_server(logged_in, name="db01.example.org", ip_address="10.0.10.6")
    )
    add_rule(logged_in, web)
    add_rule(logged_in, other)
    detail = logged_in.get(f"/servers/{web}")
    assert f"/servers/{web}/rules.csv" in detail.text

    response = logged_in.get(f"/servers/{web}/rules.csv")
    assert 'filename="firewall-regeln-Web_Proxy.csv"' in response.headers["content-disposition"]
    assert [row[0] for row in _rows(response)[1:]] == ["Web Proxy/Ü"]
    assert logged_in.get("/servers/999/rules.csv").status_code == 404


def test_export_contains_vlan(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in, network="", vlan="42"))
    add_rule(logged_in, server_id)
    (row,) = _records(logged_in.get(f"/servers/{server_id}/rules.csv"))
    assert (row["Server-Netz"], row["Server-VLAN"]) == ("", "42")


def test_export_contains_metadata(logged_in: PrefixedClient) -> None:
    server_id = server_id_from(create_server(logged_in, products="Jira, Wiki", team="Plattform"))
    add_rule(
        logged_in,
        server_id,
        tenants="Partner A, Partner B",
        ticket_reference="4711",
        form_url="https://forms.example.test/4711",
    )
    (row,) = _records(logged_in.get("/export/rules.csv"))
    assert (row["Sachgebiet"], row["Produkte"]) == ("Plattform", "Jira, Wiki")
    assert row["Mandant"] == "Partner A, Partner B"
    assert (row["Ticket-Nr."], row["Formular-Link"]) == ("4711", "https://forms.example.test/4711")


def test_export_keeps_its_bytes_with_the_shared_module(logged_in: PrefixedClient) -> None:
    """Seit dem Umbau auf ``csvexport.response`` (nach 4.11.0): dieselben Bytes wie zuvor.

    Vorher schrieb ``firewall/export.py`` selbst: BOM, Semikolon, CRLF, Anführungszeichen nur wo
    nötig, und die Kopfzeile des Downloads kam aus ``firewall/web/listing.py``."""
    web = server_id_from(create_server(logged_in))
    add_rule(logged_in, web, description='Zweck; mit "Anführung" und Ümlaut')
    add_rule(logged_in, web, peer="10.0.30.0/24", description="=1+1")

    response = logged_in.get("/export/rules.csv?q=web")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerows(_rows(response))
    assert len(_rows(response)) == 3
    assert response.content == (chr(0xFEFF) + buffer.getvalue()).encode("utf-8")
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == (
        "attachment; filename=\"firewall-regeln-suche.csv\"; filename*=UTF-8''"
        "firewall-regeln-suche.csv"
    )

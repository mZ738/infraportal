"""Seit 3.51.0: Die Seite eines Servers zeigt Inventarisierung und „Extern erreichbar“ nur noch
als Stand; geändert werden beide im Dialog „Bearbeiten“ wie alle anderen Angaben.

Reihenfolge im Kopf: Inventarisierung, letzte Abfrage, angelegt durch; mit Abstand darunter die
Verweise in die anderen Anwendungen. „Extern erreichbar“ steht bei den Angaben zum Server.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.systems.models import INVENTORY_EXTERN, INVENTORY_NONE
from infraportal.systems.repositories import SystemRepository

from ..conftest import login
from .conftest import AUTH, REPORT, report
from .test_server_formular import post_form


def audit(settings: Settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action IN"
            " ('Inventarisierung ändern', 'Extern erreichbar ändern') ORDER BY id"
        ).fetchall()


def test_the_page_shows_the_state_in_the_new_order(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    page = client.get("/systems/systems/1").text
    head, details = page.split('<h2 id="angaben">')
    order = [
        "<dt>Inventarisierung</dt>",
        "<dt>Letzte Abfrage durch das Portal</dt>",
        "<dt>Angelegt durch</dt>",
        'class="details details-group"',
        "<dt>Firewall-Management</dt>",
        "<dt>Zertifikate</dt>",
        "<dt>Lizenzen und Zugänge</dt>",
    ]
    positions = [head.index(marker) for marker in order]
    assert positions == sorted(positions)
    # Nur noch der Stand, kein Formular mehr auf der Seite.
    assert 'name="inventory"' not in page
    assert 'name="external"' not in page
    assert "Ändern unter „Bearbeiten“." in head
    assert "<dt>Extern erreichbar</dt>" not in head
    assert "<dt>Extern erreichbar</dt><dd>nein</dd>" in details.split('<h2 id="gemeldet">')[0]


def test_both_are_changed_in_the_edit_dialog(client: TestClient, settings: Settings) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    systems = SystemRepository(Database(settings.database_path))
    assert (systems.get_system(1).inventory, systems.get_system(1).external) == (
        INVENTORY_EXTERN,
        False,
    )

    # Ein System ohne Server: „Bearbeiten“ legt ihn an und zeigt die beiden Felder schon.
    form = client.get("/systems/servers/new?system=1").text
    assert '<option value="extern" selected>' in form
    assert '<option value="0" selected>nein</option>' in form
    created = post_form(
        client, "/systems/servers/new?system=1", system="1", inventory="none", external="1"
    )
    assert created.status_code == 303
    record = systems.get_system(1)
    assert (record.inventory, record.external) == (INVENTORY_NONE, True)
    assert audit(settings) == [
        ("Inventarisierung ändern", "web01.firma.example: none"),
        ("Extern erreichbar ändern", "web01.firma.example: ja"),
    ]
    page = client.get("/systems/systems/1").text
    assert "<dt>Extern erreichbar</dt><dd>ja " in page

    # Beim Bearbeiten stehen die gespeicherten Werte im Formular. Unverändert gespeichert,
    # entsteht kein Eintrag im Protokoll.
    form = client.get("/systems/servers/1/edit").text
    assert '<option value="none" selected>' in form
    assert '<option value="1" selected>ja</option>' in form
    post_form(client, "/systems/servers/1/edit", inventory="none", external="1")
    assert len(audit(settings)) == 2
    post_form(client, "/systems/servers/1/edit", inventory="none", external="0")
    assert audit(settings)[2:] == [("Extern erreichbar ändern", "web01.firma.example: nein")]
    assert systems.get_system(1).external is False


def test_unknown_values_change_nothing_and_a_failed_form_keeps_the_choice(
    client: TestClient, settings: Settings
) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    post_form(client, "/systems/servers/new?system=1", system="1")
    systems = SystemRepository(Database(settings.database_path))
    post_form(client, "/systems/servers/1/edit", inventory="alles", external="vielleicht")
    record = systems.get_system(1)
    assert (record.inventory, record.external) == (INVENTORY_EXTERN, False)
    assert audit(settings) == []
    # Scheitert das Formular an einem anderen Feld, bleibt die Auswahl stehen und nichts ist
    # gespeichert.
    failed = post_form(
        client, "/systems/servers/1/edit", ip_address="", inventory="none", external="1"
    )
    assert failed.status_code == 400
    assert '<option value="none" selected>' in failed.text
    assert '<option value="1" selected>ja</option>' in failed.text
    assert systems.get_system(1).inventory == INVENTORY_EXTERN

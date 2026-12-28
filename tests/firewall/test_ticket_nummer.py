"""Seit 5.0.0: Das Feld „Ticket-Nr.“ heißt auch in der Datenbank so (Migration 138)."""

from __future__ import annotations

import csv
import io

import pytest

from infraportal import db as db_module
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.firewall.repository import Repository
from infraportal.web import create_app

from .conftest import PrefixedClient, csrf_from, login

STAMP = "2026-12-01T10:00:00Z"
BEFORE = 137
OLD_COLUMN = "tfs_number"
NUMBERS = {1: "4711", 2: "OPS 1/2", 3: ""}


@pytest.fixture
def migrated(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Database:
    """Datenbank mit Regeln auf dem Stand vor der Umbenennung, danach aktualisiert."""
    database = Database(settings.database_path)
    full = db_module._MIGRATIONS
    monkeypatch.setattr(db_module, "_MIGRATIONS", full[:BEFORE])
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO servers (id, name, team, created_at, updated_at)"
            " VALUES (1, 'web01.example.org', 'Betrieb', ?, ?)",
            (STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO server_addresses (id, server_id, position, ip_address, network)"
            " VALUES (1, 1, 0, '192.0.2.10', '192.0.2.0/24')"
        )
        for rule_id, number in NUMBERS.items():
            conn.execute(
                "INSERT INTO firewall_rules (id, server_id, address_id, server_role, peer,"  # noqa: S608
                f" protocol, ports, port_first, {OLD_COLUMN}, form_url, created_at, updated_at)"
                " VALUES (?, 1, 1, 'destination', '198.51.100.0/24', 'tcp', ?, ?, ?, ?, ?, ?)",
                (rule_id, str(440 + rule_id), 440 + rule_id, number, "", STAMP, STAMP),
            )
        # Ein Ticket aus dem Portal an Regel 3 bleibt daran hängen.
        conn.execute(
            "INSERT INTO firewall_tickets (id, server_id, work_item_id, payload_json, created_at)"
            " VALUES (1, 1, 4712, '{}', ?)",
            (STAMP,),
        )
        conn.execute("INSERT INTO firewall_rule_tickets (rule_id, ticket_id) VALUES (3, 1)")
    monkeypatch.setattr(db_module, "_MIGRATIONS", full)
    database.migrate()
    return database


def test_migration_keeps_rules_and_numbers(migrated: Database) -> None:
    assert migrated.schema_version() == db_module.latest_schema_version() > BEFORE
    rules = {rule.id: rule for rule in Repository(migrated).list_rules(1)}
    assert {rule_id: rule.ticket_reference for rule_id, rule in rules.items()} == NUMBERS
    assert {rule.stamp for rule in rules.values()} == {STAMP}
    # Tickets aus dem Portal bleiben davon getrennt.
    assert [rules[n].ticket_ids for n in (1, 2, 3)] == [(), (), (4712,)]
    with migrated.connect() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        left = conn.execute(
            "SELECT name FROM sqlite_master WHERE instr(name || coalesce(sql, ''), ?)",
            (OLD_COLUMN,),
        ).fetchall()
        assert left == []
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM firewall_rules WHERE ticket_reference = '4711'"
        ).fetchone()
        assert "idx_firewall_rules_ticket_reference" in plan["detail"]


def test_old_rules_in_page_search_export_and_editor(settings: Settings, migrated: Database) -> None:
    app = create_app(settings, start_scheduler=False)
    with PrefixedClient(app, "/firewall") as client:
        assert login(client).status_code == 303
        detail = client.get("/servers/1").text
        assert '<th class="hide-lt-1050">Ticket-Nr. / Formular</th>' in detail
        assert '<span class="mono">OPS 1/2</span>' in detail
        assert "web01.example.org" in client.get("/?q=OPS+1").text

        text = client.get("/export/rules.csv").content.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text), delimiter=";"))
        assert {row["Port"]: row["Ticket-Nr."] for row in rows} == {
            "441": "4711",
            "442": "OPS 1/2",
            "443": "4712",
        }

        # Bearbeiten: Das Formular bringt die alte Nummer mit, eine neue wird gespeichert.
        page = client.get("/servers/1/rules/edit").text
        assert 'name="rule-0-ticket_reference" value="4711"' in page
        data = {
            "csrf_token": csrf_from(page),
            "rule-0-id": "1",
            "rule-0-stamp": STAMP,
            "rule-0-address": "1",
            "rule-0-server_role": "destination",
            "rule-0-peer": "198.51.100.0/24",
            "rule-0-protocol": "tcp",
            "rule-0-ports": "441",
            "rule-0-tenants": "",
            "rule-0-ticket_reference": "4713",
            "rule-0-form_url": "",
            "rule-0-description": "",
        }
        saved = client.post("/servers/1/rules/edit", data=data, follow_redirects=False)
        assert saved.status_code == 303
        # Zu lang: Der Fehler nennt das Feld und steht an ihm.
        data |= {"rule-0-id": "", "rule-0-stamp": "", "rule-0-ticket_reference": "1" * 51}
        refused = client.post("/servers/1/rules/edit", data=data | {"rule-0-ports": "8443"})
        assert refused.status_code == 400
        assert "Ticket-Nr. darf höchstens 50" in refused.text
    rules = {rule.id: rule.ticket_reference for rule in Repository(migrated).list_rules(1)}
    assert rules == {**NUMBERS, 1: "4713"}

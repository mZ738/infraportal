"""SAP-Systeme hängen von den Servern ihrer HANA ab (3.69.0, ``saphosts.py``).

SAP-System/HANA mit Servern im Abhängigkeitsgraph verknüpfen.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.correlation import sap_chains, sap_inhibit_rules
from infraportal.saphosts import links, servers_by_sid
from infraportal.web import create_app

from ..conftest import base_env, login

STAMP = "2026-12-01T00:00:00Z"


def fill(db: Database) -> None:
    """hana01.firma.example eindeutig, „hana02“ als Kurzname eindeutig, „xx“ unbekannt."""
    with db.transaction() as conn:
        for name in ("hana01.firma.example", "hana02.firma.example", "gw01.firma.example"):
            conn.execute(
                "INSERT INTO systems (name, inventory, first_report_at, last_report_at)"
                " VALUES (?, 'auto', ?, ?)",
                (name, STAMP, STAMP),
            )
        conn.execute("UPDATE systems SET parent_id = 3 WHERE id = 1")
        for sid in ("H01", "H02"):
            conn.execute("INSERT INTO sap_systems (sid, created_at) VALUES (?, ?)", (sid, STAMP))
        rows = (
            (1, "system", "H01-System", "HANA01.firma.example"),
            (1, "tenant", "H01-Tenant", "hana01.firma.example"),
            (2, "system", "H02-System", "hana02"),
            (2, "tenant", "H02-Tenant", "xx"),
        )
        for system_id, kind, label, host in rows:
            conn.execute(
                "INSERT INTO sap_databases (system_id, kind, label, collector, reported_at,"
                " reachable, host) VALUES (?, ?, ?, 'c', ?, 1, ?)",
                (system_id, kind, label, STAMP, host),
            )


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(load_settings(base_env(tmp_path)).database_path)
    db.migrate()
    fill(db)
    return db


def test_hosts_match_full_or_unique_short_names(database: Database) -> None:
    found = [(item.sid, item.database, item.system) for item in links(database)]
    assert found == [
        ("H01", "H01-System", "hana01.firma.example"),
        ("H01", "H01-Tenant", "hana01.firma.example"),
        ("H02", "H02-System", "hana02.firma.example"),
        ("H02", "H02-Tenant", ""),
    ]
    assert servers_by_sid(links(database)) == {
        "H01": ("hana01.firma.example",),
        "H02": ("hana02.firma.example",),
    }


def test_sap_alarms_are_silenced_by_their_servers_and_their_ancestors() -> None:
    chains = sap_chains(
        {"H01": ("hana01.firma.example",)},
        [("hana01.firma.example", ("gw01.firma.example",))],
    )
    assert chains == [("H01", ("hana01.firma.example", "gw01.firma.example"))]
    (rule,) = sap_inhibit_rules(chains)
    assert rule["target_matchers"] == ['source="portal"', 'sid="H01"']
    assert rule["source_matchers"] == [
        'alertname="ServerNichtErreichbar"',
        'server=~"hana01\\\\.firma\\\\.example|gw01\\\\.firma\\\\.example"',
    ]


@pytest.fixture
def client(tmp_path: Path, database: Database) -> Iterator[TestClient]:
    app = create_app(load_settings(base_env(tmp_path)), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        yield test_client


def test_dependency_page_lists_sap_systems_per_server(client: TestClient) -> None:
    page = client.get("/systems/dependencies").text
    assert "SAP-Systeme und ihre Server" in page
    assert '<a class="cross-link" href="/sap/systems/H01">H01</a>' in page
    assert "kein eindeutiger Server" in page
    only = client.get("/systems/dependencies", params={"system": "2"}).text
    assert "H02-System" in only
    assert "H01-System" not in only

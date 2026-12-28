"""Software Soll/Ist (3.69.0): Pflicht je Produkt aus Sachgebiet und Produkten des Servers."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.software import required
from infraportal.software.repository import SoftwareRepository
from infraportal.software.scanner import Scanner

from ..conftest import csrf_from, login
from .test_software import (  # noqa: F401 - Fixtures
    NOW,
    client,
    database,
    fake_installers,
    inventory,
    settings,
    share,
)

PUTTY = {
    "name": "PuTTY release 0.83 (64-bit)",
    "version": "0.83.0.0",
    "publisher": "Simon Tatham",
    "key": "{ED41CD4E-33BB-400C-AB20-B09388DC83EF}",
    "upgrade_code": "C9EAA8612B724FAF9FEEEEB1AD5FD15E",
}


def servers(db: Database) -> None:
    """app01 (Web, hat PuTTY), app02 (Web, ohne), app03 (DB, Produkt Archiv, ohne)."""
    inventory(db, "app01.firma.example", [PUTTY])
    inventory(db, "app02.firma.example", [])
    inventory(db, "app03.firma.example", [])
    stamp = "2026-01-01T00:00:00Z"
    rows = (("app01", 1, "Web", ""), ("app02", 2, "Web", ""), ("app03", 3, "DB", "Archiv, Shop"))
    with closing(sqlite3.connect(db.path)) as conn, conn:
        for name, system_id, team, products in rows:
            conn.execute(
                "INSERT INTO servers (name, created_at, updated_at, system_id, team, products)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (name, stamp, stamp, system_id, team, products),
            )


def putty(db: Database, cfg: Settings, share: Path) -> int:  # noqa: F811
    repository = SoftwareRepository(db)
    product_id = repository.add_product("PuTTY", str(share / "putty"), now=NOW)
    Scanner(db, cfg.software).run_one(product_id)
    return product_id


def test_reason_names_all_team_or_product() -> None:
    facts = required.ServerFacts("Web", ("Archiv", "Shop"))
    product = _product(required_teams=("web",))
    assert required.reason(product, facts) == "Sachgebiet Web"
    assert required.reason(_product(required_products=("shop",)), facts) == "Produkt Shop"
    assert required.reason(_product(required_all=True), None) == required.REASON_ALL
    assert required.reason(_product(required_teams=("DB",)), facts) is None
    assert required.reason(_product(required_teams=("Web",)), None) is None
    assert required.reason(_product(required_teams=("x",)), required.ServerFacts("", ())) is None


def _product(**changes):
    from datetime import UTC, datetime

    from infraportal.software.repository import Product

    values = {
        "id": 1,
        "name": "PuTTY",
        "folder": "putty",
        "origin": "manual",
        "match_key": "",
        "match_name": "",
        "match_publisher": "",
        "rule_confirmed": False,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "scanned_at": None,
        "scan_error": "",
    }
    values.update(changes)
    return Product(**values)


def test_page_lists_missing_servers_and_preselects_them_for_installation(
    client: TestClient,  # noqa: F811
    database: Database,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    servers(database)
    product_id = putty(database, settings, share)
    SoftwareRepository(database).set_requirement(
        product_id, every=False, teams="web", products="Archiv"
    )
    login(client)
    page = client.get("/software/soll").text
    assert "3 Server" in page
    # app01 hat PuTTY; app02 fehlt über das Sachgebiet, app03 über sein Produkt.
    assert f"/software/products/{product_id}/install?system=2&amp;system=3" in page
    assert "Sachgebiet Web" in page
    assert "Produkt Archiv" in page
    assert "app01" not in page.split('id="server"')[1]

    detail = client.get(f"/software/products/{product_id}").text
    assert "Fehlt auf 2 Servern" in detail
    form = client.get(f"/software/products/{product_id}/install", params={"system": ["2", "3"]})
    assert 'value="2" checked' in form.text
    assert 'value="3" checked' in form.text


def test_without_assignment_the_product_is_not_checkable(
    client: TestClient,  # noqa: F811
    database: Database,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    servers(database)
    repository = SoftwareRepository(database)
    product_id = repository.add_product("Notepad++", str(share / "notepad++"), now=NOW)
    Scanner(database, settings.software).run_one(product_id)
    repository.set_requirement(product_id, every=True, teams="", products="")
    login(client)
    page = client.get("/software/soll").text
    assert "nicht prüfbar" in page
    assert "Nachinstallieren" not in page


def test_form_saves_the_requirement_and_rejects_overlong_entries(
    client: TestClient,  # noqa: F811
    database: Database,  # noqa: F811
    settings: Settings,  # noqa: F811
    share: Path,  # noqa: F811
) -> None:
    product_id = putty(database, settings, share)
    login(client)
    url = f"/software/products/{product_id}"
    token = csrf_from(client.get(url).text)
    saved = client.post(
        f"{url}/required",
        data={"csrf_token": token, "every": "1", "teams": "Web; DB\nweb", "products": ""},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert saved.headers["location"].endswith("msg=required#soll")
    product = SoftwareRepository(database).get_product(product_id)
    assert product is not None
    assert product.required_all
    assert product.required_teams == ("Web", "DB")

    rejected = client.post(
        f"{url}/required",
        data={"csrf_token": token, "teams": "x" * 101},
        follow_redirects=False,
    )
    assert rejected.headers["location"].endswith("msg=required_invalid#soll")
    product = SoftwareRepository(database).get_product(product_id)
    assert product is not None
    assert product.required_teams == ("Web", "DB")

    with closing(sqlite3.connect(database.path)) as conn:
        actions = [r[0] for r in conn.execute("SELECT action FROM audit_log")]
    assert "Software-Soll ändern" in actions

"""Software: von einer Umgebung in die nächste (Filter, Hinweis, nächster Auftrag)."""

from __future__ import annotations

import html
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.software.rollout import Landscape, hints

from ..conftest import login
from .test_installation import FakeTarget, add_product, installer_of, start_many
from .test_patch_installation import FakeClient
from .test_patch_installation import servers as patch_servers
from .test_patch_installation import start as start_patch
from .test_software import (  # noqa: F401 - Fixtures
    OTHER,
    client,
    database,
    fake_installers,
    inventory,
    settings,
    share,
)
from .test_software import system_report as report

AT = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
NEXT = "Weiter mit den übrigen Umgebungen"


def enter(db: Database, rows: Mapping[int, tuple[str, str]], team: str = "") -> None:
    """Produkte und Umgebung am Server eintragen."""
    now = "2026-12-14 08:00:00"
    with closing(sqlite3.connect(db.path)) as conn, conn:
        for system_id, (products, environment) in rows.items():
            name = conn.execute("SELECT name FROM systems WHERE id = ?", (system_id,)).fetchone()[0]
            conn.execute(
                "INSERT INTO servers (name, created_at, updated_at, system_id, products,"
                " environment, team) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, now, now, system_id, products, environment, team),
            )


# --- Rechnung ----------------------------------------------------------------------------------


def test_hints_compare_environments_of_the_same_product() -> None:
    land = Landscape(
        {1: "t1", 2: "p1", 3: "p2", 4: "x1", 5: "frei"},
        {1: ["Shop"], 2: ["Shop"], 3: ["Shop", "Wiki"], 4: ["Wiki"], 5: ["Shop"]},
        {1: "Blau", 2: "Grün", 3: "Grün", 4: "Grün"},
    )
    (hint,) = hints([2, 3, 4, 5], land, {1: AT, 2: None})
    # „Wiki“ gibt es nur in einer Umgebung, Server 5 hat keine: kein Hinweis.
    assert (hint.product, hint.environment, hint.system_ids) == ("Shop", "Grün", (2, 3))
    (place,) = hint.places
    assert (place.environment, place.servers, place.at) == ("Blau", ("t1",), AT)
    # Dieselbe Umgebung zählt nicht als andere.
    assert hints([2], land, {3: AT})[0].places == ()


# --- Produkte ----------------------------------------------------------------------------------


@pytest.fixture
def product(client: TestClient, settings: Settings, share: Path) -> int:  # noqa: F811
    from infraportal.systems.report_parse import parse_report
    from infraportal.systems.repositories import SystemRepository

    db = Database(settings.database_path)
    for name in ("app01", "app02", "app03", "app04"):
        SystemRepository(db).store_report(parse_report(report(f"{name}.firma.example", [])))
    enter(
        db,
        {
            1: ("Webshop", "Blau"),
            2: ("Webshop", "Grün"),
            3: ("Webshop, Archiv", "Gelb"),
            4: ("Archiv", "Grün"),
        },
    )
    login(client)
    return add_product(db, settings, "PuTTY", share / "putty")


def page(client: TestClient, product_id: int, **params: object) -> str:  # noqa: F811
    return client.get(f"/software/products/{product_id}/install", params=params).text


def test_the_product_page_narrows_like_the_patch_page(
    client: TestClient,  # noqa: F811
    product: int,
) -> None:
    text = page(client, product)
    assert '<option value="Webshop">' in text
    assert '<option value="Blau">' in text
    assert text.count('name="system" value=') == 4
    assert "checked> app" not in text
    text = page(client, product, product="Webshop", environment="Grün")
    assert text.count('name="system" value=') == 1
    assert "1 von 4 Servern, Produkt „Webshop“, Umgebung „Grün“" in text
    assert f'action="/software/products/{product}/install?product=Webshop&amp;' in text
    # Ein gewählter Server bleibt sichtbar, auch wenn er nicht zum Filter passt.
    assert 'value="4" checked> app04' in page(client, product, product="Webshop", system="4")
    text = page(client, product, product="Archiv", environment="Blau")
    assert "Kein Server mit diesem Produkt und dieser Umgebung" in text


def test_hint_and_next_order_follow_a_successful_start(
    client: TestClient,  # noqa: F811
    product: int,
) -> None:
    text = page(client, product, system="2")
    assert "noch auf keinem sichtbaren Server einer anderen Umgebung installiert" in text
    installer = installer_of(client)
    installer.target_factory = FakeTarget().factory
    start_many(client, product, ["1"])
    installer.wait(1)

    text = page(client, product, system="2")
    assert "schon installiert in Blau (app01.firma.example, zuletzt " in text

    job = client.get("/software/jobs/1").text
    assert NEXT in job
    link = html.unescape(re.search(rf'href="([^"]+)">{NEXT}', job).group(1))
    # Webshop in den übrigen Umgebungen; app04 trägt ein anderes Produkt.
    assert link == f"/software/products/{product}/install?system=2&system=3"
    assert NEXT in client.get("/software/jobs?batch=1").text
    assert NEXT not in client.get("/software/jobs").text
    prepared = client.get(link).text
    assert 'value="2" checked> app02' in prepared
    assert 'value="3" checked> app03' in prepared
    assert 'value="1" checked' not in prepared
    # Konto und Passwort gibt der Benutzer wieder ein.
    assert re.search(r'name="password"[^>]*value=', prepared) is None

    # Alle Umgebungen von Webshop haben die Version: nichts mehr vorzuschlagen.
    start_many(client, product, ["2", "3"])
    installer.wait(2)
    assert NEXT not in client.get("/software/jobs/2").text


def test_no_next_order_after_a_failure_or_for_readers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    product: int,
) -> None:
    installer = installer_of(client)
    fake = FakeTarget()
    fake.exit_codes = {"app02.firma.example": 1603}
    installer.target_factory = fake.factory
    start_many(client, product, ["1", "2"])
    installer.wait(1)
    assert NEXT not in client.get("/software/jobs?batch=1").text
    start_many(client, product, ["1"])
    installer.wait(3)
    assert NEXT in client.get("/software/jobs/3").text
    Repository(Database(settings.database_path)).create_user(
        "leserin", OTHER, ROLE_VIEWER, apps=["software"]
    )
    client.cookies.clear()
    login(client, "leserin", OTHER)
    assert NEXT not in client.get("/software/jobs/3").text


def test_restricted_users_see_only_their_servers(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
    product: int,
) -> None:
    db = Database(settings.database_path)
    with db.transaction() as conn:
        conn.execute("UPDATE servers SET team = 'Team A' WHERE system_id IN (2, 3)")
        conn.execute("UPDATE servers SET team = 'Netz' WHERE system_id IN (1, 4)")
    installer = installer_of(client)
    installer.target_factory = FakeTarget().factory
    start_many(client, product, ["1"])
    installer.wait(1)
    repository = Repository(db)
    repository.create_user("eingeschraenkt", OTHER, ROLE_USER, apps=["software", "systems"])
    repository.set_teams("eingeschraenkt", ("Team A",), restricted=True)
    client.cookies.clear()
    login(client, "eingeschraenkt", OTHER)
    text = page(client, product, system="2")
    assert "app01" not in text
    assert "Blau" not in text


# --- Updates über den SCCM-Client --------------------------------------------------------------


def test_updates_get_the_same_hint_and_button(
    client: TestClient,  # noqa: F811
    settings: Settings,  # noqa: F811
) -> None:
    db = Database(settings.database_path)
    patch_servers(db)
    enter(db, {1: ("Webshop", "Blau"), 2: ("Webshop", "Grün")})
    login(client)
    installer = installer_of(client)
    installer.target_factory = FakeClient().factory
    start_patch(client, "1")
    installer.wait(1)
    job = client.get("/software/jobs/1").text
    assert 'href="/software/patches/5143580/install?system=2">' in job
    text = client.get("/software/patches/5143580/install?system=2").text
    assert "schon installiert in Blau (web01.firma.example, zuletzt " in text

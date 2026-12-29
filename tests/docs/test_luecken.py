"""Pflegeliste der Dokumentation: Server und Produkte ohne Dokument."""

from __future__ import annotations

import html
import re

import pytest
from fastapi.testclient import TestClient

from infraportal.db import to_db_timestamp, utc_now
from infraportal.docs.gaps import Inventory, ServerFact, find_gaps
from infraportal.docs.repository import DocRepository
from infraportal.docs.web import app as docs_app
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository

from .test_dokumente import OTHER, World, as_user
from .test_dokumente import world as world


@pytest.fixture(autouse=True)
def always_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docs_app, "SYNC_SECONDS", 0.0)


FACTS = Inventory(
    (
        ServerFact("db01", 1, 11, "Produktion", "Betrieb", "Datenbank, Webserver"),
        ServerFact("db02", 2, 12, "Test", "Betrieb", "datenbank"),
        ServerFact("fw01", None, 13, "Produktion", "Netz", "Proxy"),
        ServerFact("nur-inventar", 4),
    ),
    {7: "PROXY"},
)


def names(gaps) -> tuple[list[str], list[str]]:
    return [s.name for s in gaps.servers], [p.name for p in gaps.products]


def test_everything_without_a_document() -> None:
    gaps = find_gaps(FACTS, frozenset(), frozenset())
    assert names(gaps) == (
        ["db01", "db02", "fw01", "nur-inventar"],
        ["Datenbank", "Proxy", "Webserver"],
    )
    assert gaps.count == 7
    assert gaps.products[0].servers == 2
    assert gaps.environments == ("Produktion", "Test")


def test_what_closes_a_gap() -> None:
    # Beide Arten von Verweis zählen; ein Server mit Dokument deckt seine Produkte ab.
    gaps = find_gaps(FACTS, frozenset({("systems", 2), ("firewall/servers", 13)}), frozenset())
    assert names(gaps) == (["db01", "nur-inventar"], ["Webserver"])
    # Seite des Produkts, und Verweis auf das gleichnamige Software-Produkt.
    gaps = find_gaps(FACTS, frozenset({("software/products", 7)}), frozenset({"datenbank"}))
    assert names(gaps)[1] == ["Webserver"]


def test_filters() -> None:
    nothing: frozenset = frozenset()
    assert names(find_gaps(FACTS, nothing, nothing, team="netz")) == (["fw01"], ["Proxy"])
    gaps = find_gaps(FACTS, nothing, nothing, environment="PRODUKTION", product="webserver")
    assert names(gaps) == (["db01"], ["Webserver"])
    # Die Auswahl der Filter schrumpft nicht mit dem Filter.
    assert gaps.product_names == ("Datenbank", "Proxy", "Webserver")


@pytest.fixture
def inventory(world: tuple[TestClient, World]) -> tuple[TestClient, World]:
    client, w = world
    stamp = to_db_timestamp(utc_now())
    with w.database.transaction() as conn:
        for number, name, team, products, kind in (
            (1, "srv1", "Betrieb", "Datenbank", "server"),
            (2, "srv2", "Netz", "Proxy", "server"),
            (3, "buero", "Netz", "", "client_net"),
        ):
            system = number + 100 if kind == "server" else None
            if system is not None:
                conn.execute(
                    "INSERT INTO systems (id, name, first_report_at, last_report_at)"
                    " VALUES (?, ?, ?, ?)",
                    (system, name, stamp, stamp),
                )
            conn.execute(
                "INSERT INTO servers (id, name, system_id, team, products, environment, kind,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'Produktion', ?, ?, ?)",
                (number, name, system, team, products, kind, stamp, stamp),
            )
    users = Repository(w.database)
    for name, role in (("sven", ROLE_USER), ("vera", ROLE_VIEWER)):
        users.create_user(name, OTHER, role, apps=["docs", "systems"])
        users.set_teams(name, ("Betrieb", "Netz"), restricted=False)
    users.create_user("nina", OTHER, ROLE_USER, apps=["docs", "systems"])
    users.set_teams("nina", ("Netz",), restricted=True)
    return client, w


def panel(page: str) -> str:
    return page.split('id="server-ohne-dokument"')[1].split("</section>")[0]


def test_care_list_shows_the_gaps(inventory) -> None:
    client, _ = inventory
    as_user(client, "vera")
    gaps = panel(client.get("/docs/care").text)
    assert "srv1" in gaps
    assert "srv2" in gaps
    assert "buero" not in gaps
    assert "Proxy" in gaps
    assert "Dokument anlegen" not in gaps
    filtered = panel(client.get("/docs/care?team=Netz&produkt=Proxy&umgebung=produktion").text)
    assert "srv2" in filtered
    assert "srv1" not in filtered
    # Ohne Zugang zu den Servern gibt es den Reiter nicht.
    as_user(client, "anna")
    assert "server-ohne-dokument" not in client.get("/docs/care").text


def test_new_document_starts_with_the_reference(inventory) -> None:
    client, w = inventory
    token = as_user(client, "sven")
    row = panel(client.get("/docs/care").text)
    link = html.unescape(re.search(r'href="(/docs/new\?[^"]*srv1[^"]*)"', row)[1])
    page = client.get(link).text
    assert 'name="ref" value="systems/101"' in page
    assert 'value="srv1"' in page
    assert '<option value="Betrieb" selected>' in page
    data = {"csrf_token": token, "folder": "Betrieb", "name": "srv1", "template": "-"}
    answer = client.post("/docs/new", data=data | {"ref": "systems/101"}, follow_redirects=False)
    assert answer.status_code == 303
    assert "#systems/101" in w.store.read(("Betrieb", "srv1.md")).text
    gaps = panel(client.get("/docs/care").text)
    assert ">srv1<" not in gaps
    assert "Datenbank" not in gaps
    # Ein archiviertes Dokument zählt nicht mehr.
    docs = DocRepository(w.database)
    assert ("systems", 101) in docs.referenced(("systems",))
    with w.database.connect() as conn:
        conn.execute("UPDATE docs SET archived_at = ? WHERE path = 'Betrieb/srv1.md'", ("2026",))
    assert docs.referenced(("systems",)) == frozenset()


def test_reference_is_checked(inventory) -> None:
    client, w = inventory
    token = as_user(client, "nina")
    bad = ("systems/101", "systems/999", "tasks/1", "systems/" + chr(0xB2), "x" * 300, "")
    for raw in bad:
        page = client.get("/docs/new", params={"in": "Netz", "name": "x", "verweis": raw})
        assert page.status_code == 200, raw
        assert 'name="ref"' not in page.text, raw
    data = {"csrf_token": token, "folder": "Netz", "name": "neu", "ref": "systems/101"}
    assert client.post("/docs/new", data=data, follow_redirects=False).status_code == 303
    assert "#systems" not in w.store.read(("Netz", "neu.md")).text


def test_documents_of_other_teams_count_without_being_named(inventory) -> None:
    client, w = inventory
    w.store.create(("Betrieb",), "Geheimplan.md", "anna", text="# Geheimplan\n\n#systems/102\n")
    as_user(client, "sven")
    client.get("/docs/care")
    as_user(client, "nina")
    page = client.get("/docs/care").text
    assert ">srv2<" not in panel(page)
    assert "srv1" not in panel(page)
    assert "Geheimplan" not in page

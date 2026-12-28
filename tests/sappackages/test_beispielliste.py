"""Seit 5.0.0: Neue Installationen beginnen mit einer neutralen Checkliste.

Dafür wurden die Migrationen 114 und 119 geändert. Diese Tests laufen von jedem Stand los, auf dem
eine Installation stehen kann, und prüfen, dass Bestehendes bleibt.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import db
from infraportal.config import Settings
from infraportal.db import _MIGRATIONS, Database, latest_schema_version
from infraportal.sappackages.models import NO_SYSTEM, ItemData
from infraportal.sappackages.repository import PackageRepository

from ..conftest import csrf_from

APP = "/sappackages"
NEUTRAL = {"sap": "SAP Support Packages"}
TWO = {"hr": "SAP HR Support Packages", "fi": "SAP FI Support Packages"}
LISTS_IN_114 = re.compile(
    r"CREATE TABLE IF NOT EXISTS sap_package_lists.*?"
    r"WHERE NOT EXISTS \(SELECT 1 FROM sap_package_lists\);",
    re.S,
)


@pytest.fixture(autouse=True)
def two_lists() -> None:
    """Überschreibt die Fixture des Ordners: Hier gilt der Stand einer neuen Installation."""


def migrate_to(path: Path, version: int, *, released: bool = False) -> None:
    """Migriert bis ``version``; ``released`` nimmt 114, wie es bis 4.14.x ausgeliefert war."""
    scripts = list(_MIGRATIONS)
    if released:
        scripts[113], changed = LISTS_IN_114.subn("", scripts[113])
        assert changed == 1
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", tuple(scripts[:version]))
        Database(path).migrate()


def schema(path: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE name LIKE '%sap_package%' ORDER BY name"
        ).fetchall()
    return [(name, " ".join((sql or "").split())) for name, sql in rows]


def healthy(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_schema_version()
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("start", [0, 113])
def test_new_and_older_than_114_get_one_neutral_list(tmp_path: Path, start: int) -> None:
    path = tmp_path / "neu.sqlite3"
    if start:
        migrate_to(path, start)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, role, created_at)"
                " VALUES ('anna', 'x', 'user', '2026-12-01T08:00:00Z')"
            )
    Database(path).migrate()
    healthy(path)
    store = PackageRepository(Database(path))
    assert store.lists() == NEUTRAL
    items = store.items("sap", NO_SYSTEM)
    assert len(items) == 6
    assert items[0].title == "Hinweise und Voraussetzungen prüfen"
    assert items[-1].title == "Kontrolle und Abnahme"
    for item in items:
        assert item.description
        assert (item.status, item.due_on, item.tenants) == ("offen", None, "")
        assert not re.search(r"\b(HR|FI)\b", f"{item.title} {item.description}")
    # Ein weiterer Start ändert nichts.
    Database(path).migrate()
    assert len(store.items("sap", NO_SYSTEM)) == 6
    if start:
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("SELECT username FROM users").fetchall() == [("anna",)]


@pytest.mark.parametrize("filled", [True, False])
@pytest.mark.parametrize("start", range(114, 119))
def test_between_114_and_119_nothing_changes(tmp_path: Path, start: int, filled: bool) -> None:
    """Wer 114 vor 5.0.0 durchlaufen hat, behält seine beiden Listen und alle Punkte."""
    path = tmp_path / "bestand.sqlite3"
    migrate_to(path, start, released=True)
    assert "sap_package_lists" not in {name for name, _ in schema(path)}
    if filled:
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                "INSERT INTO sap_package_items"
                " (id, checklist, title, tenants, due_on, status, created_at, updated_at) VALUES"
                " (3, 'hr', 'Eins', 'Mandant A', '2027-01-15', 'in_arbeit', 'a', 'b'),"
                " (7, 'fi', 'Zwei', '', NULL, 'erledigt', 'c', 'd')"
            )
            if start >= 118:
                conn.execute("INSERT INTO sap_package_systems (name, checklist) VALUES ('P1','hr')")
    Database(path).migrate()
    healthy(path)
    store = PackageRepository(Database(path))
    assert store.lists() == TWO
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT id, checklist, title, tenants, due_on, status, created_at, updated_at"
            " FROM sap_package_items ORDER BY id"
        ).fetchall()
    kept = [
        (3, "hr", "Eins", "Mandant A", "2027-01-15", "in_arbeit", "a", "b"),
        (7, "fi", "Zwei", "", None, "erledigt", "c", "d"),
    ]
    assert rows == (kept if filled else [])
    assert store.assignments() == ({"p1": "hr"} if filled and start >= 118 else {})
    store.create(ItemData("fi", "Drei", system="P2"))


def test_from_119_on_nothing_is_added(tmp_path: Path) -> None:
    """Ab 119 läuft keine der beiden Migrationen mehr: auch eine geleerte Anwendung bleibt leer."""
    path = tmp_path / "bestand.sqlite3"
    migrate_to(path, 119, released=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DELETE FROM sap_package_lists WHERE key = 'hr'")
        conn.execute("UPDATE sap_package_lists SET name = 'Eigene Liste'")
    Database(path).migrate()
    healthy(path)
    store = PackageRepository(Database(path))
    assert store.lists() == {"fi": "Eigene Liste"}
    assert store.list_counts() == {}


def test_every_way_ends_with_the_same_tables(tmp_path: Path) -> None:
    Database(tmp_path / "neu.sqlite3").migrate()
    expected = schema(tmp_path / "neu.sqlite3")
    for start in (113, 114, 118, 119):
        path = tmp_path / f"{start}.sqlite3"
        migrate_to(path, start, released=True)
        Database(path).migrate()
        assert schema(path) == expected, start


def test_example_points_can_be_given_a_system(logged_in: TestClient, settings: Settings) -> None:
    """Auf einer neuen Installation führt die Oberfläche zu den Beispielen; sie lassen sich
    bearbeiten."""
    store = PackageRepository(Database(settings.database_path))
    assert store.lists() == NEUTRAL
    start = logged_in.get(f"{APP}/").text
    assert "SAP Support Packages" in start
    assert "ohne System</option>" in start
    page = logged_in.get(f"{APP}/?list=sap&system={NO_SYSTEM}").text
    assert "0 von 6 erledigt" in page
    item = store.items("sap", NO_SYSTEM)[0]
    form = logged_in.get(f"{APP}/{item.id}").text
    data = {
        "csrf_token": csrf_from(form),
        "checklist": "sap",
        "title": item.title,
        "description": item.description,
        "status": "offen",
        "system": "P01",
    }
    done = logged_in.post(f"{APP}/{item.id}", data=data, follow_redirects=False)
    assert done.status_code == 303
    assert [found.title for found in store.items("sap", "P01")] == [item.title]
    assert len(store.items("sap", NO_SYSTEM)) == 5

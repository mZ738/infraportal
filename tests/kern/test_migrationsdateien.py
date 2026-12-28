"""Migrationen als Dateien src/infraportal/migrations/NNNN.sql."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from infraportal.db import _MIGRATIONS, _split_statements, latest_schema_version

FOLDER = Path(__file__).resolve().parents[2] / "src" / "infraportal" / "migrations"
HASHES = Path(__file__).with_name("migrationen.sha256")


def test_files_numbered_without_gaps() -> None:
    names = sorted(p.name for p in FOLDER.glob("*.sql"))
    assert names == [f"{n:04d}.sql" for n in range(1, len(names) + 1)]
    assert len(names) == latest_schema_version() == len(_MIGRATIONS)


def test_header_is_not_part_of_the_script() -> None:
    for number, script in enumerate(_MIGRATIONS, 1):
        assert not script.startswith("-- "), number


def test_header_with_semicolon_is_dropped() -> None:
    # Köpfe dürfen ein Semikolon enthalten, weil sie vor dem Trennen wegfallen.
    with_semicolon = 0
    for number, script in enumerate(_MIGRATIONS, 1):
        lines = (FOLDER / f"{number:04d}.sql").read_text(encoding="utf-8").splitlines()
        head = [line for line in lines if line.startswith("-- ")]
        if any(";" in line for line in head):
            with_semicolon += 1
        for line in head:
            assert line not in script, number
    assert with_semicolon > 0


# --- Teilen nach sqlite3.complete_statement -----------------------------------------------


def _old_split(script: str) -> list[str]:
    """Das frühere Verfahren: an jedem Semikolon."""
    return [part.strip() for part in script.split(";") if part.strip()]


def test_all_migrations_split_as_before() -> None:
    for number, script in enumerate(_MIGRATIONS, 1):
        new = [statement.removesuffix(";").strip() for statement in _split_statements(script)]
        assert new == _old_split(script), number


def test_semicolon_in_literal_comment_and_trigger_keeps_statements_whole() -> None:
    script = (
        "CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT, hits INTEGER DEFAULT 0);\n"
        "-- ein Kommentar; mit Semikolon\n"
        "INSERT INTO t (note) VALUES ('a;b');\n"
        "CREATE TRIGGER t_hit AFTER INSERT ON t BEGIN\n"
        "    UPDATE t SET hits = hits + 1 WHERE id = new.id;\n"
        "    UPDATE t SET note = note || ';' WHERE id = new.id;\n"
        "END;\n"
        "INSERT INTO t (note) VALUES ('c'); INSERT INTO t (note) VALUES ('d')\n"
    )
    statements = _split_statements(script)
    assert len(statements) == 5
    assert statements[1].endswith("VALUES ('a;b');")
    assert statements[2].startswith("CREATE TRIGGER")
    assert statements[2].endswith("END;")
    connection = sqlite3.connect(":memory:")
    for statement in statements:
        connection.execute(statement)
    rows = connection.execute("SELECT note, hits FROM t ORDER BY id").fetchall()
    assert rows == [("a;b", 0), ("c;", 1), ("d;", 1)]
    connection.close()


# --- Ausgelieferte Migrationen bleiben unverändert --------------------------------------------


def _digest(path: Path) -> str:
    """SHA-256 über den Inhalt mit LF als Zeilenende: CRLF im Arbeitsverzeichnis zählt nicht."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _recorded() -> dict[str, str]:
    recorded: dict[str, str] = {}
    for line in HASHES.read_text(encoding="ascii").splitlines():
        if line.strip():
            digest, name = line.split()
            recorded[name] = digest
    return recorded


def test_released_migrations_are_unchanged() -> None:
    """Eine angewandte Migration läuft nie wieder: Eine Änderung daran erreicht nur neue
    Installationen, und alte und neue Datenbanken liefen still auseinander.

    Neue Migration: deren Zeile in ``migrationen.sha256`` aufnehmen, spätestens wenn die nächste
    folgt (``sha256sum`` über die Datei mit LF-Zeilenenden). Nur die jeweils neueste darf fehlen.

    Ausnahme in 5.0.0: 0114 und 0119 legen für neue Installationen eine neutrale Checkliste an.
    ``tests/sappackages/test_beispielliste.py`` prüft, dass jeder ältere Stand trotzdem gleich
    ankommt wie bisher.
    """
    recorded = _recorded()
    names = sorted(p.name for p in FOLDER.glob("*.sql"))
    assert names[:-1] == [name for name in names[:-1] if name in recorded], (
        "Prüfsumme fehlt für eine ältere Migration"
    )
    assert set(recorded) <= set(names), "Prüfsumme für eine Migration, die es nicht gibt"
    changed = [name for name, digest in recorded.items() if _digest(FOLDER / name) != digest]
    assert changed == [], f"Ausgelieferte Migration geändert: {changed}"

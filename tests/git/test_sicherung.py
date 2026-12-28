"""Seit 3.53.0: Git: Das Backup des Portals nimmt die Repositories mit."""

from __future__ import annotations

import contextlib
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from infraportal.backup import create_backup
from infraportal.git.store import Store

ANNA = "Anna Beispiel <anna@portal.example.test>"
START = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)


def database(tmp_path: Path) -> Path:
    data = tmp_path / "daten"
    data.mkdir()
    path = data / "portal.sqlite3"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
    return path


def test_ohne_repository_kein_zip(tmp_path: Path) -> None:
    source = database(tmp_path)
    result = create_backup(source, tmp_path / "backup", keep=3, now=START)
    assert result.git_bytes == 0
    assert [path.name for path in (tmp_path / "backup").iterdir()] == [result.path.name]


def test_repositories_lassen_sich_aus_dem_zip_wiederherstellen(tmp_path: Path) -> None:
    source = database(tmp_path)
    store = Store(source.parent / "git")
    store.create(1)
    store.create(2)
    head = store.write(1, [(("a.ps1",), b"1\n")], author=ANNA, message="Erster", now=START)
    result = create_backup(source, tmp_path / "backup", keep=3, now=START)
    archive = tmp_path / "backup" / "portal-20261201-030000-git.zip"
    assert result.git_bytes == archive.stat().st_size > 0
    restored = tmp_path / "zurueck" / "git"
    with zipfile.ZipFile(archive) as packed:
        names = packed.namelist()
        packed.extractall(restored)
    assert all(name.startswith(("1.git/", "2.git/")) for name in names)
    # Je Repository stehen die Branches vor den Objekten.
    first_object = next(i for i, name in enumerate(names) if name.startswith("1.git/objects/"))
    assert any(name.startswith("1.git/refs/") for name in names[:first_object])
    again = Store(restored)
    assert again.head(1) == head
    assert again.read(1, ("a.ps1",)).data == b"1\n"
    assert again.exists(2)
    assert again.head(2) is None


def test_das_zip_geht_mit_seinem_backup(tmp_path: Path) -> None:
    source = database(tmp_path)
    Store(source.parent / "git").create(1)
    target = tmp_path / "backup"
    for day in range(4):
        create_backup(source, target, keep=2, now=START + timedelta(days=day))
    names = sorted(path.name for path in target.iterdir())
    assert names == [
        "portal-20261203-030000-git.zip",
        "portal-20261203-030000.sqlite3",
        "portal-20261204-030000-git.zip",
        "portal-20261204-030000.sqlite3",
    ]
    # Ein ZIP ohne sein Backup räumt der nächste Lauf weg.
    (target / "portal-20261101-030000-git.zip").write_bytes(b"x")
    last = create_backup(source, target, keep=2, now=START + timedelta(days=4))
    assert "portal-20261101-030000-git.zip" in last.removed
    assert len(list(target.glob("*-git.zip"))) == 2

"""Seit 3.53.0: Git: der Speicher (Bare-Repositories im Datenordner, ohne git-Programm)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal.git.store import (
    ConflictError,
    NotFoundError,
    Store,
    UnchangedError,
    check_part,
    clean,
)

ANNA = "Anna Beispiel <anna@portal.example.test>"
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    found = Store(tmp_path / "git")
    found.create(1)
    return found


def put(store: Store, files: dict[str, bytes | None], message: str, minutes: int = 0) -> str:
    return store.write(
        1,
        [(tuple(path.split("/")), data) for path, data in files.items()],
        author=ANNA,
        message=message,
        now=T0 + timedelta(minutes=minutes),
        zone_seconds=3600,
    )


def test_leeres_repository(store: Store) -> None:
    assert store.exists(1)
    assert not store.exists(2)
    assert store.head(1) is None
    assert store.commit(1) is None
    assert store.tree(1) == []
    assert store.log(1) == ([], False)
    assert store.branches(1) == []


def test_stand_anlegen_und_lesen(store: Store) -> None:
    first = put(
        store, {"Get-Info.ps1": b"Get-Date\r\n", "lib/Tools.psm1": b"# Werkzeuge\n"}, "Erster"
    )
    assert store.head(1) == first
    info = store.commit(1)
    assert info is not None
    assert (info.author, info.email, info.summary) == (
        "Anna Beispiel",
        "anna@portal.example.test",
        "Erster",
    )
    assert info.parents == ()
    names = [(entry.name, entry.is_dir) for entry in store.tree(1)]
    assert names == [("lib", True), ("Get-Info.ps1", False)]
    assert [entry.name for entry in store.tree(1, ("lib",))] == ["Tools.psm1"]
    content = store.read(1, ("Get-Info.ps1",))
    assert content.data == b"Get-Date\r\n"
    assert content.is_text
    assert store.is_dir(1, ("lib",))
    assert not store.is_dir(1, ("Get-Info.ps1",))
    with pytest.raises(NotFoundError):
        store.read(1, ("fehlt.ps1",))
    with pytest.raises(NotFoundError):
        store.tree(1, ("Get-Info.ps1", "x"))


def test_verlauf_je_datei_und_frueherer_stand(store: Store) -> None:
    first = put(store, {"a.ps1": b"1\n", "b.ps1": b"1\n"}, "Erster")
    second = put(store, {"a.ps1": b"2\n"}, "Zweiter", 1)
    commits, more = store.log(1)
    assert [commit.id for commit in commits] == [second, first]
    assert not more
    only_b, _ = store.log(1, parts=("b.ps1",))
    assert [commit.id for commit in only_b] == [first]
    page, more = store.log(1, limit=1)
    assert [commit.id for commit in page] == [second]
    assert more
    assert store.read(1, ("a.ps1",), first).data == b"1\n"
    assert store.read(1, ("a.ps1",)).data == b"2\n"
    assert store.is_ancestor(1, first, second)
    assert not store.is_ancestor(1, second, first)


def test_aenderungen_zwischen_zwei_staenden(store: Store) -> None:
    first = put(store, {"a.ps1": b"eins\nzwei\n", "weg.ps1": b"x\n"}, "Erster")
    second = put(
        store, {"a.ps1": b"eins\ndrei\n", "weg.ps1": None, "neu.ps1": b"n\n"}, "Zweiter", 1
    )
    changes = {change.path: change for change in store.changes(1, first, second)}
    assert set(changes) == {"a.ps1", "weg.ps1", "neu.ps1"}
    marks = [mark for mark, _ in changes["a.ps1"].lines]
    assert "+" in marks
    assert "-" in marks
    initial = store.changes(1, None, first)
    assert {change.path for change in initial} == {"a.ps1", "weg.ps1"}
    assert (changes["a.ps1"].added, changes["a.ps1"].removed) == (1, 1)
    assert (changes["neu.ps1"].added, changes["neu.ps1"].removed) == (1, 0)


def test_letzter_stand_je_eintrag(store: Store) -> None:
    """Seit 3.56.0: die Spalte „Letzte Änderung“ der Ordneransicht."""
    assert store.last_changes(1) == {}
    first = put(store, {"a.ps1": b"1\n", "lib/x.psm1": b"1\n", "b.ps1": b"1\n"}, "Erster")
    second = put(store, {"a.ps1": b"2\n"}, "Zweiter", 1)
    third = put(store, {"lib/y.psm1": b"1\n"}, "Dritter", 2)
    found = {name: info.id for name, info in store.last_changes(1).items()}
    assert found == {"a.ps1": second, "b.ps1": first, "lib": third}
    inner = {name: info.id for name, info in store.last_changes(1, ("lib",)).items()}
    assert inner == {"x.psm1": first, "y.psm1": third}
    earlier = {name: info.id for name, info in store.last_changes(1, at=second).items()}
    assert earlier == {"a.ps1": second, "b.ps1": first, "lib": first}


def test_binaerdatei_wird_nicht_als_text_gezeigt(store: Store) -> None:
    put(store, {"bild.png": b"\x89PNG\x00\x01\x02"}, "Bild")
    assert not store.read(1, ("bild.png",)).is_text


def test_nichts_geaendert_und_konflikt(store: Store) -> None:
    first = put(store, {"a.ps1": b"1\n"}, "Erster")
    with pytest.raises(UnchangedError):
        put(store, {"a.ps1": b"1\n"}, "Noch einmal", 1)
    with pytest.raises(NotFoundError):
        put(store, {"fehlt.ps1": None}, "Löschen", 1)
    second = put(store, {"a.ps1": b"2\n"}, "Zweiter", 2)
    with pytest.raises(ConflictError):
        store.write(1, [(("a.ps1",), b"3\n")], author=ANNA, message="Alt", now=T0, expected=first)
    third = store.write(
        1, [(("a.ps1",), b"3\n")], author=ANNA, message="Neu", now=T0, expected=second
    )
    assert store.head(1) == third


def test_konflikt_im_leeren_repository(store: Store) -> None:
    put(store, {"a.ps1": b"1\n"}, "Erster")
    with pytest.raises(ConflictError):
        store.write(1, [(("b.ps1",), b"1\n")], author=ANNA, message="x", now=T0, expected=None)


def test_zip_eines_ordners(store: Store) -> None:
    put(store, {"a.ps1": b"1\n", "lib/b.psm1": b"2\n", "lib/tief/c.txt": b"3\n"}, "Erster")
    target = io.BytesIO()
    store.write_zip(1, (), None, target)
    with zipfile.ZipFile(target) as archive:
        assert sorted(archive.namelist()) == ["a.ps1", "lib/b.psm1", "lib/tief/c.txt"]
        assert archive.read("lib/b.psm1") == b"2\n"
    part = io.BytesIO()
    store.write_zip(1, ("lib",), None, part)
    with zipfile.ZipFile(part) as archive:
        assert sorted(archive.namelist()) == ["b.psm1", "tief/c.txt"]


@pytest.mark.parametrize(
    "name",
    ["", " ", ".", "..", "a/b", "a\\b", "a:b", "x?.ps1", "CON", "nul.txt", "ende.", "x" * 256],
)
def test_unerlaubte_namen(name: str) -> None:
    with pytest.raises(ValueError, match="Name"):
        check_part(name)


def test_erlaubte_namen() -> None:
    assert check_part("Get-Info.ps1") == "Get-Info.ps1"
    assert check_part("Übersicht 2026.md") == "Übersicht 2026.md"


def test_pfad_aus_der_adresse() -> None:
    assert clean("") == ()
    assert clean("lib/Tools.psm1") == ("lib", "Tools.psm1")
    for raw in ("../x", "a/../b", "a//b/./c/.."):
        with pytest.raises(NotFoundError):
            clean(raw)


def _branch(store: Store, name: str, sha: str) -> None:
    from dulwich.objects import ObjectID
    from dulwich.refs import Ref

    with store.open(1) as repo:
        repo.refs[Ref(b"refs/heads/" + name.encode())] = ObjectID(sha.encode("ascii"))


def test_branch_als_stand_und_abstand(store: Store) -> None:
    """Seit 3.56.0: Seiten zeigen auch andere Branches als main."""
    first = put(store, {"a.ps1": b"1\n"}, "Erster")
    _branch(store, "feature/neu", first)
    second = put(store, {"a.ps1": b"2\n"}, "Zweiter auf main", 1)
    assert store.read(1, ("a.ps1",), "feature/neu").data == b"1\n"
    assert store.read(1, ("a.ps1",), "main").data == b"2\n"
    with pytest.raises(NotFoundError):
        store.read(1, ("a.ps1",), "fehlt")
    with pytest.raises(NotFoundError):
        store.read(1, ("a.ps1",), "../HEAD")
    assert store.divergence(1, first, second) == (0, 1)
    assert store.divergence(1, second, first) == (1, 0)
    log, _ = store.log(1, at="feature/neu")
    assert [commit.id for commit in log] == [first]


def test_blame_und_suche(store: Store) -> None:
    """Seit 3.56.0."""
    first = put(store, {"a.ps1": b"eins\nzwei\n", "lib/b.txt": b"Zwei Zeilen\n"}, "Erster")
    second = put(store, {"a.ps1": b"eins\nZWEI\ndrei\n"}, "Zweiter", 1)
    found = store.blame(1, ("a.ps1",))
    assert found is not None
    assert [(info.id, line) for info, line in found] == [
        (first, "eins"),
        (second, "ZWEI"),
        (second, "drei"),
    ]
    hits, cut = store.find(1, "B.TXT")
    assert [hit.parts for hit in hits] == [("lib", "b.txt")]
    assert not cut
    lines, _ = store.find(1, "zwei", text=True)
    assert [(hit.parts, hit.line) for hit in lines] == [(("a.ps1",), 2), (("lib", "b.txt"), 1)]
    assert store.find(1, "") == ([], False)


def _main_to(store: Store, sha: str) -> None:
    _branch(store, "main", sha)


def test_merge_ohne_und_mit_konflikt(store: Store) -> None:
    """Seit 3.56.0: Merge Requests führen einen Branch je Datei nach main zusammen."""
    base = put(store, {"a.ps1": b"1\n", "b.ps1": b"1\n", "lib/c.ps1": b"1\n"}, "Team A")
    feature = put(store, {"b.ps1": b"2\n", "neu.ps1": b"n\n", "lib/c.ps1": None}, "Feature", 1)
    _branch(store, "feature/x", feature)
    _main_to(store, base)
    main = put(store, {"a.ps1": b"2\n"}, "Main", 2)
    assert store.merge_base(1, "main", "feature/x") == base
    assert store.merge_status(1, "feature/x") == ("bereit", ())
    with pytest.raises(ConflictError):
        store.merge(1, "feature/x", expected=base, author=ANNA, message="M", now=T0)
    merged, source = store.merge(
        1, "feature/x", expected=main, author=ANNA, message="Merge feature/x", now=T0
    )
    assert source == feature
    info = store.commit(1)
    assert info is not None
    assert info.id == merged
    assert info.parents == (main, feature)
    assert store.read(1, ("a.ps1",)).data == b"2\n"
    assert store.read(1, ("b.ps1",)).data == b"2\n"
    assert store.read(1, ("neu.ps1",)).data == b"n\n"
    with pytest.raises(NotFoundError):
        store.read(1, ("lib", "c.ps1"))
    assert store.merge_status(1, "feature/x") == ("enthalten", ())
    with pytest.raises(UnchangedError):
        store.merge(1, "feature/x", expected=merged, author=ANNA, message="M", now=T0)


def test_merge_konflikt_und_gleiche_aenderung(store: Store) -> None:
    """Seit 3.56.0: Dieselbe Änderung auf beiden Seiten ist kein Konflikt."""
    from infraportal.git.store import MergeConflictError

    base = put(store, {"a.ps1": b"1\n", "b.ps1": b"1\n", "d": b"1\n"}, "Team A")
    feature = put(store, {"a.ps1": b"x\n", "b.ps1": b"gleich\n", "d": None}, "Feature", 1)
    feature = put(store, {"d/e.ps1": b"1\n"}, "Ordner", 2)
    _branch(store, "feature/x", feature)
    _main_to(store, base)
    main = put(store, {"a.ps1": b"y\n", "b.ps1": b"gleich\n"}, "Main", 3)
    assert store.merge_status(1, "feature/x") == ("konflikt", ("a.ps1",))
    with pytest.raises(MergeConflictError) as raised:
        store.merge(1, "feature/x", expected=main, author=ANNA, message="M", now=T0)
    assert raised.value.paths == ("a.ps1",)
    assert store.head(1) == main
    assert store.merge_status(1, "fehlt") == ("fehlt", ())
    assert store.merge_status(1, "main") == ("fehlt", ())

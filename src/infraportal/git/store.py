"""Git: Bare-Repositories im Datenordner, gelesen und geschrieben mit dulwich.

Je Repository ein Ordner ``<nummer>.git`` ohne Arbeitsverzeichnis. Das Portal legt Dateien
direkt als Git-Objekte ab und setzt den Branch nur um, wenn er noch auf dem erwarteten Stand
steht. Ein Repository wird je Aufruf geöffnet und wieder geschlossen:
Unter Windows hält ein offenes Repository seine Pack-Dateien fest.
"""

from __future__ import annotations

import difflib
import shutil
import stat
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import IO

from dulwich.annotate import annotate_lines
from dulwich.diff_tree import CHANGE_ADD, CHANGE_DELETE, tree_changes
from dulwich.errors import NotGitRepository, NotTreeError
from dulwich.graph import find_merge_base
from dulwich.object_store import commit_tree_changes, iter_tree_contents
from dulwich.objects import Blob, Commit, ObjectID, Tree
from dulwich.refs import Ref
from dulwich.repo import Repo

MAIN = "main"
BRANCH = Ref(b"refs/heads/main")
HEADS = b"refs/heads/"
MAX_NAME = 255
MAX_DEPTH = 32
MAX_TEXT_BYTES = 512 * 1024
"""Größere Dateien zeigt das Portal nicht an und vergleicht sie nicht; herunterladen geht."""
MAX_DIFF_FILES = 200
MAX_ZIP_BYTES = 2 * 1024 * 1024 * 1024
MAX_ZIP_FILES = 20000
MAX_ANCESTOR_STEPS = 50000
MAX_LAST_STEPS = 2000
"""So viele Stände sucht die Ordneransicht nach der letzten Änderung je Eintrag ab."""
MAX_BLAME_STEPS = 500
"""Blame nur für Dateien mit höchstens so vielen Ständen (seit 3.56.0)."""
MAX_FIND_FILES = 20000
MAX_FIND_HITS = 200
MAX_FIND_BYTES = 64 * 1024 * 1024
"""So viel liest die Volltextsuche höchstens (seit 3.56.0)."""
MAX_MERGE_FILES = 5000
"""So viele geänderte Dateien je Seite führt das Portal höchstens zusammen (seit 3.56.0)."""
_FORBIDDEN = set('<>:"|?*\\/')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10))}
_RESERVED |= {f"lpt{n}" for n in range(1, 10)}


class StoreError(Exception):
    """Fehler der Ablage; die Meldung darf dem Benutzer gezeigt werden."""


class NotFoundError(StoreError):
    """Repository, Stand, Ordner oder Datei gibt es nicht."""


class ConflictError(StoreError):
    """Der Branch steht nicht mehr auf dem Stand, von dem die Änderung ausging."""


class UnchangedError(StoreError):
    """Die Änderung ergibt denselben Stand wie vorher."""


class TooLargeError(StoreError):
    """Zu viel für eine Seite oder ein ZIP."""


class MergeConflictError(StoreError):
    """Beide Seiten haben dieselben Dateien unterschiedlich geändert (seit 3.56.0)."""

    def __init__(self, paths: Sequence[str]) -> None:
        super().__init__("Beide Seiten haben dieselben Dateien geändert.")
        self.paths = tuple(paths)


@dataclass(frozen=True)
class Entry:
    name: str
    parts: tuple[str, ...]
    is_dir: bool
    size: int
    """Bytes einer Datei; 0 bei Ordnern und Sonderfällen."""
    kind: str = ""
    """Leer, ``link`` (symbolischer Link) oder ``modul`` (Verweis auf ein anderes Repository)."""


@dataclass(frozen=True)
class CommitInfo:
    id: str
    author: str
    email: str
    at: datetime
    summary: str
    body: str
    parents: tuple[str, ...]

    @property
    def short(self) -> str:
        return self.id[:8]


@dataclass(frozen=True)
class FileContent:
    data: bytes
    sha: str

    @property
    def is_text(self) -> bool:
        return len(self.data) <= MAX_TEXT_BYTES and b"\x00" not in self.data[:8000]

    @property
    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


@dataclass(frozen=True)
class Hit:
    """Fund der Suche (seit 3.56.0): Pfad; bei der Volltextsuche dazu Zeile und Text."""

    parts: tuple[str, ...]
    line: int = 0
    text: str = ""


@dataclass(frozen=True)
class FileChange:
    path: str
    kind: str
    """``neu``, ``geändert`` oder ``gelöscht``."""
    lines: tuple[tuple[str, str], ...] = ()
    """(Art, Text) je Zeile: ``+``, ``-``, `` `` oder ``@`` für den Abschnittskopf."""
    note: str = ""
    """Warum es keinen Zeilenvergleich gibt (Binärdatei, zu groß)."""

    @property
    def added(self) -> int:
        return sum(1 for sign, _ in self.lines if sign == "+")

    @property
    def removed(self) -> int:
        return sum(1 for sign, _ in self.lines if sign == "-")


def line_diff(before: str, after: str) -> tuple[tuple[str, str], ...]:
    """Zeilenvergleich wie in :attr:`FileChange.lines`, mit drei Zeilen Umfeld. Zeilenenden
    zählen nicht; seit 3.65.0 auch für die Vorschau im Editor."""
    lines: list[tuple[str, str]] = []
    diff = difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=3)
    # Die zwei Kopfzeilen (---/+++) überspringen; danach kann eine entfernte Zeile selbst mit
    # „--“ beginnen (SQL-Kommentar) und wäre sonst mit verschwunden (bis 3.64.1).
    for index, line in enumerate(diff):
        if index < 2:
            continue
        lines.append((line[0], line if line.startswith("@") else line[1:]))
    return tuple(lines)


def check_part(name: str) -> str:
    """Name einer Datei oder eines Ordners für das Hochladen im Browser, sonst ValueError.

    Strenger als git selbst: Was hier durchgeht, lässt sich auch unter Windows auschecken.
    """
    value = name.strip()
    if not value or value in (".", "..") or len(value) > MAX_NAME:
        raise ValueError("Der Name ist leer oder zu lang.")
    if any(ch in _FORBIDDEN or ord(ch) < 32 for ch in value):
        raise ValueError('Der Name enthält ein unerlaubtes Zeichen (< > : " | ? * \\ /).')
    if value.endswith((".", " ")):
        raise ValueError("Der Name endet mit einem Punkt oder Leerzeichen.")
    if value.casefold() == ".git" or value.split(".")[0].casefold() in _RESERVED:
        raise ValueError("Diesen Namen kann Windows nicht anlegen.")
    return value


def clean(raw: str) -> tuple[str, ...]:
    """Pfad aus einer Adresse als Ebenen; NotFoundError bei ``..``, leeren Ebenen und Ähnlichem.

    Liest auch Namen, die das Hochladen im Browser ablehnt: Per git kann alles ankommen."""
    parts = tuple(part for part in raw.replace("\\", "/").split("/") if part)
    if len(parts) > MAX_DEPTH:
        raise NotFoundError("Der Pfad ist zu tief.")
    for part in parts:
        if part in (".", "..") or "\x00" in part or part.casefold() == ".git":
            raise NotFoundError("Diesen Pfad gibt es nicht.")
    return parts


def _info(commit: Commit) -> CommitInfo:
    raw = commit.author.decode("utf-8", "replace")
    name, _, rest = raw.partition("<")
    message = commit.message.decode(
        (commit.encoding or b"utf-8").decode("ascii", "replace"), "replace"
    )
    summary, _, body = message.strip().partition("\n")
    zone = timezone(timedelta(seconds=commit.author_timezone or 0))
    return CommitInfo(
        id=commit.id.decode("ascii"),
        author=name.strip() or raw.strip(),
        email=rest.rstrip("> ").strip(),
        at=datetime.fromtimestamp(commit.author_time, zone).astimezone(UTC),
        summary=summary.strip(),
        body=body.strip(),
        parents=tuple(parent.decode("ascii") for parent in commit.parents),
    )


def _is_hex(value: str) -> bool:
    return len(value) == 40 and all(ch in "0123456789abcdef" for ch in value)


class Store:
    """Alle Repositories unter einem Ordner."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, repo_id: int) -> Path:
        return self.root / f"{repo_id}.git"

    def create(self, repo_id: int) -> None:
        """Legt das leere Repository an; ``HEAD`` zeigt auf ``main``."""
        target = self.path(repo_id)
        target.mkdir(parents=True, exist_ok=False)
        repo = Repo.init_bare(str(target))
        try:
            repo.refs.set_symbolic_ref(Ref(b"HEAD"), BRANCH)
        finally:
            repo.close()

    def discard(self, repo_id: int, stamp: str) -> Path:
        """Nimmt den Ordner des Repositorys aus dem Bestand und löscht ihn.

        Erst umbenennen, dann löschen: Bleibt unter Windows eine Datei gesperrt, steht der
        Rest unter dem neuen Namen und nie unter einer Nummer, die ein neues Repository
        bekommen könnte. Liefert den Pfad, unter dem ein Rest liegen kann."""
        source = self.path(repo_id)
        trash = self.root / f"geloescht-{repo_id}-{stamp}"
        try:
            source.rename(trash)
        except FileNotFoundError:
            raise NotFoundError("Das Repository fehlt im Datenordner.") from None
        shutil.rmtree(trash, ignore_errors=True)
        return trash

    def exists(self, repo_id: int) -> bool:
        return (self.path(repo_id) / "objects").is_dir()

    @contextmanager
    def open(self, repo_id: int) -> Iterator[Repo]:
        try:
            repo = Repo(str(self.path(repo_id)))
        except NotGitRepository:
            raise NotFoundError("Das Repository fehlt im Datenordner.") from None
        try:
            yield repo
        finally:
            repo.close()

    # --- lesen ---------------------------------------------------------------------------

    @staticmethod
    def _commit(repo: Repo, at: str | None) -> Commit | None:
        """Der Stand ``at`` oder die Spitze von main; None im leeren Repository.

        ``at`` ist eine volle Kennung oder (seit 3.56.0) der Name eines Branches; gesucht wird
        nur unter den vorhandenen Branches, nie als Pfad."""
        if at is None:
            try:
                sha = repo.refs[BRANCH]
            except KeyError:
                return None
        elif _is_hex(at):
            sha = ObjectID(at.encode("ascii"))
        else:
            found_ref = repo.refs.as_dict(Ref(HEADS)).get(Ref(at.encode("utf-8")))
            if found_ref is None:
                raise NotFoundError("Diesen Stand gibt es nicht.")
            sha = found_ref
        try:
            found = repo[sha]
        except KeyError:
            raise NotFoundError("Diesen Stand gibt es nicht.") from None
        if not isinstance(found, Commit):
            raise NotFoundError("Diesen Stand gibt es nicht.")
        return found

    @staticmethod
    def _lookup(repo: Repo, commit: Commit, parts: tuple[str, ...]) -> tuple[int, ObjectID]:
        if not parts:
            return stat.S_IFDIR, commit.tree
        tree = repo[commit.tree]
        assert isinstance(tree, Tree)  # noqa: S101 - ein Commit zeigt immer auf einen Baum
        try:
            return tree.lookup_path(repo.__getitem__, "/".join(parts).encode("utf-8"))
        except (KeyError, NotADirectoryError, NotTreeError):
            raise NotFoundError("Diesen Pfad gibt es in diesem Stand nicht.") from None

    def head(self, repo_id: int) -> str | None:
        """Kennung der Spitze von main; None, solange das Repository leer ist."""
        with self.open(repo_id) as repo:
            try:
                return repo.refs[BRANCH].decode("ascii")
            except KeyError:
                return None

    def branches(self, repo_id: int) -> list[tuple[str, str]]:
        """(Name, Kennung) aller Branches, main zuerst."""
        with self.open(repo_id) as repo:
            found = [
                (name.decode("utf-8", "replace"), sha.decode("ascii"))
                for name, sha in repo.refs.as_dict(Ref(HEADS)).items()
            ]
        return sorted(found, key=lambda item: (item[0] != MAIN, item[0].casefold()))

    def commit(self, repo_id: int, at: str | None = None) -> CommitInfo | None:
        with self.open(repo_id) as repo:
            found = self._commit(repo, at)
            return _info(found) if found is not None else None

    def tree(self, repo_id: int, parts: tuple[str, ...] = (), at: str | None = None) -> list[Entry]:
        """Inhalt eines Ordners, Ordner zuerst. Im leeren Repository leer."""
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None:
                if parts:
                    raise NotFoundError("Diesen Pfad gibt es in diesem Stand nicht.")
                return []
            mode, sha = self._lookup(repo, commit, parts)
            if not stat.S_ISDIR(mode):
                raise NotFoundError("Das ist kein Ordner.")
            tree = repo[sha]
            assert isinstance(tree, Tree)  # noqa: S101
            entries = []
            for item in tree.items():
                name = item.path.decode("utf-8", "replace")
                is_dir = stat.S_ISDIR(item.mode)
                kind = (
                    "modul"
                    if item.mode & 0o170000 == 0o160000
                    else "link"
                    if stat.S_ISLNK(item.mode)
                    else ""
                )
                size = 0
                if not is_dir and kind != "modul":
                    size = repo.object_store.get_raw(item.sha)[1].__len__()
                entries.append(Entry(name, (*parts, name), is_dir, size, kind))
        return sorted(entries, key=lambda e: (not e.is_dir, e.name.casefold()))

    def files(self, repo_id: int, at: str | None = None) -> dict[str, str]:
        """Pfad und Kennung des Inhalts aller Dateien eines Stands, ohne symbolische Links und
        Submodule. Ein Pfad, der kein gültiges UTF-8 ist, fehlt: Das Portal öffnet ihn nicht."""
        found: dict[str, str] = {}
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None:
                return {}
            for item in iter_tree_contents(repo.object_store, commit.tree):
                if item.path is None or item.sha is None or item.mode is None:
                    continue
                if not stat.S_ISREG(item.mode):
                    continue
                try:
                    found[item.path.decode("utf-8")] = item.sha.decode("ascii")
                except UnicodeDecodeError:
                    continue
        return found

    def is_dir(self, repo_id: int, parts: tuple[str, ...], at: str | None = None) -> bool:
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None:
                raise NotFoundError("Diesen Pfad gibt es in diesem Stand nicht.")
            return stat.S_ISDIR(self._lookup(repo, commit, parts)[0])

    def read(self, repo_id: int, parts: tuple[str, ...], at: str | None = None) -> FileContent:
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None or not parts:
                raise NotFoundError("Diese Datei gibt es in diesem Stand nicht.")
            mode, sha = self._lookup(repo, commit, parts)
            found = repo[sha] if not stat.S_ISDIR(mode) and mode & 0o170000 != 0o160000 else None
            if not isinstance(found, Blob):
                raise NotFoundError("Das ist keine Datei.")
            return FileContent(found.data, sha.decode("ascii"))

    def log(
        self,
        repo_id: int,
        *,
        parts: tuple[str, ...] = (),
        at: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[CommitInfo], bool]:
        """Stände ab ``at`` (Vorgabe: main), neueste zuerst; mit ``parts`` nur die, die diesen
        Pfad ändern. Dazu, ob es weitere gibt."""
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None:
                return [], False
            walker = repo.get_walker(
                include=[commit.id],
                paths=["/".join(parts).encode("utf-8")] if parts else None,
                max_entries=offset + limit + 1,
            )
            found = [_info(entry.commit) for entry in walker]
        return found[offset : offset + limit], len(found) > offset + limit

    def log_range(
        self, repo_id: int, include: str, exclude: str | None, limit: int = 100
    ) -> tuple[list[CommitInfo], bool]:
        """Stände ab ``include``, die nicht im Verlauf von ``exclude`` liegen, neueste zuerst
        (seit 3.56.0, für Merge Requests). Dazu, ob es weitere gibt."""
        with self.open(repo_id) as repo:
            start = self._commit(repo, include)
            stop = self._commit(repo, exclude) if exclude else None
            if start is None:
                return [], False
            walker = repo.get_walker(
                include=[start.id],
                exclude=[stop.id] if stop is not None else None,
                max_entries=limit + 1,
            )
            found = [_info(entry.commit) for entry in walker]
        return found[:limit], len(found) > limit

    def last_changes(
        self, repo_id: int, parts: tuple[str, ...] = (), at: str | None = None
    ) -> dict[str, CommitInfo]:
        """Je Eintrag des Ordners der Stand, der ihn zuletzt geändert hat.

        Geht den Verlauf entlang der ersten Eltern zurück, höchstens ``MAX_LAST_STEPS`` Stände;
        was bis dahin offen bleibt, fehlt im Ergebnis. Bleibt der Ordner zwischen zwei Ständen
        gleich, wird er nicht neu gelesen."""
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None:
                return {}

            def folder(found: Commit) -> tuple[bytes | None, dict[bytes, bytes]]:
                try:
                    mode, sha = self._lookup(repo, found, parts)
                except NotFoundError:
                    return None, {}
                tree = repo[sha] if stat.S_ISDIR(mode) else None
                if not isinstance(tree, Tree):
                    return None, {}
                return sha, {item.path: item.sha for item in tree.items()}

            current_sha, current = folder(commit)
            pending = set(current)
            result: dict[str, CommitInfo] = {}
            for _ in range(MAX_LAST_STEPS):
                parent = self._first_parent(repo, commit)
                before_sha: bytes | None
                before: dict[bytes, bytes]
                if parent is None:
                    before_sha, before = None, {}
                elif (
                    current_sha is not None and self._folder_sha(repo, parent, parts) == current_sha
                ):
                    before_sha, before = current_sha, current
                else:
                    before_sha, before = folder(parent)
                changed = {name for name in pending if before.get(name) != current[name]}
                if changed:
                    info = _info(commit)
                    for name in changed:
                        result[name.decode("utf-8", "replace")] = info
                    pending -= changed
                if not pending or parent is None:
                    break
                commit, current_sha, current = parent, before_sha, before
        return result

    @staticmethod
    def _first_parent(repo: Repo, commit: Commit) -> Commit | None:
        if not commit.parents:
            return None
        try:
            found = repo[commit.parents[0]]
        except KeyError:
            return None
        return found if isinstance(found, Commit) else None

    @staticmethod
    def _folder_sha(repo: Repo, commit: Commit, parts: tuple[str, ...]) -> bytes | None:
        try:
            mode, sha = Store._lookup(repo, commit, parts)
        except NotFoundError:
            return None
        return sha if stat.S_ISDIR(mode) else None

    def divergence(self, repo_id: int, branch: str, base: str) -> tuple[int, int] | None:
        """Wie viele Stände ``branch`` vor ``base`` liegt und wie viele dahinter (seit 3.56.0).

        Beide sind Kennungen. None, wenn mehr als ``MAX_LAST_STEPS`` Stände zu lesen wären."""

        def ancestors(repo: Repo, start: str) -> set[bytes] | None:
            seen: set[bytes] = set()
            pending = [start.encode("ascii")]
            while pending:
                sha = pending.pop()
                if sha in seen:
                    continue
                if len(seen) >= MAX_LAST_STEPS:
                    return None
                seen.add(sha)
                try:
                    found = repo[ObjectID(sha)]
                except KeyError:
                    continue
                if isinstance(found, Commit):
                    pending.extend(found.parents)
            return seen

        with self.open(repo_id) as repo:
            mine, theirs = ancestors(repo, branch), ancestors(repo, base)
        if mine is None or theirs is None:
            return None
        return len(mine - theirs), len(theirs - mine)

    def is_ancestor(self, repo_id: int, old: str, new: str) -> bool:
        """Ob ``old`` im Verlauf von ``new`` liegt (sonst wurde Verlauf überschrieben)."""
        with self.open(repo_id) as repo:
            wanted = ObjectID(old.encode("ascii"))
            pending = [ObjectID(new.encode("ascii"))]
            seen: set[bytes] = set()
            while pending and len(seen) < MAX_ANCESTOR_STEPS:
                sha = pending.pop()
                if sha == wanted:
                    return True
                if sha in seen:
                    continue
                seen.add(sha)
                try:
                    found = repo[sha]
                except KeyError:
                    continue
                if isinstance(found, Commit):
                    pending.extend(found.parents)
        return False

    def changes(self, repo_id: int, old: str | None, new: str) -> list[FileChange]:
        """Was sich von ``old`` nach ``new`` ändert, je Datei mit Zeilenvergleich. ``old`` None:
        gegen den leeren Stand (erster Stand eines Repositorys)."""
        with self.open(repo_id) as repo:
            target = self._commit(repo, new)
            base = self._commit(repo, old) if old is not None else None
            assert target is not None  # noqa: S101 - new ist nie None
            result: list[FileChange] = []
            for change in tree_changes(
                repo.object_store, base.tree if base is not None else None, target.tree
            ):
                if len(result) >= MAX_DIFF_FILES:
                    result.append(FileChange("…", "", note="Weitere Dateien nicht gezeigt."))
                    break
                entry = change.new if change.type != CHANGE_DELETE else change.old
                if entry is None or entry.path is None:
                    continue
                path = entry.path.decode("utf-8", "replace")
                kind = (
                    "neu"
                    if change.type == CHANGE_ADD
                    else "gelöscht"
                    if change.type == CHANGE_DELETE
                    else "geändert"
                )
                result.append(self._file_change(repo, path, kind, change.old, change.new))
        return result

    @staticmethod
    def _file_change(repo: Repo, path: str, kind: str, old: object, new: object) -> FileChange:
        def data(entry: object) -> bytes | None:
            sha = getattr(entry, "sha", None)
            mode = getattr(entry, "mode", None)
            if sha is None or mode is None or mode & 0o170000 == 0o160000:
                return b""
            raw = repo.object_store.get_raw(sha)[1]
            return None if len(raw) > MAX_TEXT_BYTES or b"\x00" in raw[:8000] else raw

        before, after = data(old), data(new)
        if before is None or after is None:
            return FileChange(path, kind, note="Binärdatei oder zu groß für einen Vergleich.")
        lines = line_diff(before.decode("utf-8", "replace"), after.decode("utf-8", "replace"))
        note = ""
        if not lines and kind == "geändert":
            note = "Nur Zeilenenden oder Dateirechte geändert."
        return FileChange(path, kind, lines, note)

    def blame(
        self, repo_id: int, parts: tuple[str, ...], at: str | None = None
    ) -> list[tuple[CommitInfo, str]] | None:
        """Je Zeile der Stand, der sie zuletzt geändert hat (seit 3.56.0). None, wenn die Datei
        mehr als ``MAX_BLAME_STEPS`` Stände hat oder keine Textdatei ist."""
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None or not parts:
                raise NotFoundError("Diese Datei gibt es in diesem Stand nicht.")
            mode, sha = self._lookup(repo, commit, parts)
            blob = repo[sha] if not stat.S_ISDIR(mode) else None
            if not isinstance(blob, Blob):
                raise NotFoundError("Das ist keine Datei.")
            if len(blob.data) > MAX_TEXT_BYTES or b"\x00" in blob.data[:8000]:
                return None
            path = "/".join(parts).encode("utf-8")
            walker = repo.get_walker(
                include=[commit.id], paths=[path], max_entries=MAX_BLAME_STEPS + 1
            )
            if sum(1 for _ in walker) > MAX_BLAME_STEPS:
                return None
            found = annotate_lines(repo.object_store, commit.id, path, follow=False)
            infos: dict[bytes, CommitInfo] = {}
            result = []
            for (source, _entry), line in found:
                info = infos.get(source.id)
                if info is None:
                    info = infos[source.id] = _info(source)
                result.append((info, line.decode("utf-8", "replace").rstrip("\r\n")))
        return result

    def find(
        self, repo_id: int, query: str, at: str | None = None, *, text: bool = False
    ) -> tuple[list[Hit], bool]:
        """Dateien, deren Pfad ``query`` enthält; mit ``text`` Zeilen in Textdateien, die es
        enthalten (seit 3.56.0). Groß- und Kleinschreibung zählt nicht. Dazu, ob abgebrochen
        wurde (zu viele Treffer, Dateien oder Bytes)."""
        needle = query.casefold()
        hits: list[Hit] = []
        cut = False
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None or not needle:
                return [], False
            pending: list[tuple[tuple[str, ...], ObjectID]] = [((), commit.tree)]
            files = 0
            read = 0
            while pending and not cut:
                prefix, tree_sha = pending.pop()
                tree = repo[tree_sha]
                assert isinstance(tree, Tree)  # noqa: S101
                for item in tree.items():
                    parts = (*prefix, item.path.decode("utf-8", "replace"))
                    if stat.S_ISDIR(item.mode):
                        pending.append((parts, item.sha))
                        continue
                    if item.mode & 0o170000 == 0o160000 or stat.S_ISLNK(item.mode):
                        continue
                    files += 1
                    if files > MAX_FIND_FILES:
                        cut = True
                        break
                    if not text:
                        if needle in "/".join(parts).casefold():
                            hits.append(Hit(parts))
                    else:
                        data = repo.object_store.get_raw(item.sha)[1]
                        if len(data) > MAX_TEXT_BYTES or b"\x00" in data[:8000]:
                            continue
                        read += len(data)
                        if read > MAX_FIND_BYTES:
                            cut = True
                            break
                        for number, line in enumerate(
                            data.decode("utf-8", "replace").splitlines(), start=1
                        ):
                            if needle in line.casefold():
                                hits.append(Hit(parts, number, line.strip()[:300]))
                                if len(hits) >= MAX_FIND_HITS:
                                    break
                    if len(hits) >= MAX_FIND_HITS:
                        cut = True
                        break
        hits.sort(key=lambda hit: ([part.casefold() for part in hit.parts], hit.line))
        return hits, cut

    def write_zip(
        self, repo_id: int, parts: tuple[str, ...], at: str | None, target: IO[bytes]
    ) -> int:
        """Schreibt den Ordner ``parts`` des Stands als ZIP; liefert die Zahl der Dateien."""
        with self.open(repo_id) as repo:
            commit = self._commit(repo, at)
            if commit is None:
                raise NotFoundError("Das Repository ist leer.")
            mode, sha = self._lookup(repo, commit, parts)
            if not stat.S_ISDIR(mode):
                raise NotFoundError("Das ist kein Ordner.")
            stamp = datetime.fromtimestamp(commit.commit_time, UTC).timetuple()[:6]
            count = 0
            total = 0
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                pending: list[tuple[str, ObjectID]] = [("", sha)]
                while pending:
                    prefix, tree_sha = pending.pop()
                    tree = repo[tree_sha]
                    assert isinstance(tree, Tree)  # noqa: S101
                    for item in tree.items():
                        name = prefix + item.path.decode("utf-8", "replace")
                        if stat.S_ISDIR(item.mode):
                            pending.append((name + "/", item.sha))
                            continue
                        if item.mode & 0o170000 == 0o160000 or stat.S_ISLNK(item.mode):
                            continue
                        raw = repo.object_store.get_raw(item.sha)[1]
                        count += 1
                        total += len(raw)
                        if count > MAX_ZIP_FILES or total > MAX_ZIP_BYTES:
                            raise TooLargeError("Zu groß für ein ZIP.")
                        info = zipfile.ZipInfo(name, date_time=stamp)  # type: ignore[arg-type]
                        info.compress_type = zipfile.ZIP_DEFLATED
                        info.external_attr = 0o644 << 16
                        archive.writestr(info, raw)
        return count

    def size(self, repo_id: int) -> int:
        """Belegter Platz des Repositorys in Bytes."""
        total = 0
        for path in self.path(repo_id).rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
        return total

    # --- schreiben -----------------------------------------------------------------------

    def write(
        self,
        repo_id: int,
        files: Sequence[tuple[tuple[str, ...], bytes | None]],
        *,
        author: str,
        message: str,
        now: datetime,
        zone_seconds: int = 0,
        expected: str | bool | None = False,
    ) -> str:
        """Ein neuer Stand auf main: je Pfad der neue Inhalt, None löscht die Datei.

        ``expected`` ist die Spitze, von der die Seite ausging (None: leeres Repository);
        False prüft das nicht. Steht main inzwischen woanders: ConflictError. Liefert die
        Kennung des neuen Stands."""
        with self.open(repo_id) as repo:
            try:
                old: ObjectID | None = repo.refs[BRANCH]
            except KeyError:
                old = None
            current = old.decode("ascii") if old is not None else None
            if expected is not False and current != expected:
                raise ConflictError("Inzwischen gibt es einen neueren Stand.")
            if old is None:
                empty = Tree()
                repo.object_store.add_object(empty)
                base_tree = empty.id
            else:
                parent = repo[old]
                assert isinstance(parent, Commit)  # noqa: S101
                base_tree = parent.tree
            changes: list[tuple[bytes, int | None, ObjectID | None]] = []
            for parts, data in files:
                path = "/".join(parts).encode("utf-8")
                if data is None:
                    changes.append((path, None, None))
                    continue
                blob = Blob.from_string(data)
                repo.object_store.add_object(blob)
                changes.append((path, stat.S_IFREG | 0o644, blob.id))
            try:
                tree_id = commit_tree_changes(repo.object_store, base_tree, changes)
            except KeyError:
                raise NotFoundError("Diese Datei gibt es nicht.") from None
            if tree_id == base_tree:
                raise UnchangedError("Nichts geändert.")
            commit = _new_commit(
                tree_id, [old] if old is not None else [], author, message, now, zone_seconds
            )
            repo.object_store.add_object(commit)
            done = (
                repo.refs.add_if_new(BRANCH, commit.id)
                if old is None
                else repo.refs.set_if_equals(BRANCH, old, commit.id)
            )
            if not done:
                raise ConflictError("Inzwischen gibt es einen neueren Stand.")
            return commit.id.decode("ascii")

    # --- zusammenführen (seit 3.56.0) ----------------------------------------------------

    def merge_base(self, repo_id: int, a: str, b: str) -> str | None:
        """Der letzte gemeinsame Stand von ``a`` und ``b`` (Kennungen oder Branches)."""
        with self.open(repo_id) as repo:
            first, second = self._commit(repo, a), self._commit(repo, b)
            if first is None or second is None:
                return None
            found = find_merge_base(repo, [first.id, second.id])
        return found[0].decode("ascii") if found else None

    def merge_status(self, repo_id: int, source: str) -> tuple[str, tuple[str, ...]]:
        """Ob sich ``source`` im Portal nach main zusammenführen lässt.

        ``bereit``, ``enthalten`` (schon in main), ``konflikt`` mit den Pfaden, ``fehlt``
        (Branch oder main gibt es nicht) oder ``zu-groß``."""
        with self.open(repo_id) as repo:
            try:
                target = self._commit(repo, None)
                found = self._commit(repo, source) if source != MAIN else None
            except NotFoundError:
                return "fehlt", ()
            if target is None or found is None:
                return "fehlt", ()
            try:
                plan = self._merge_plan(repo, target, found)
            except TooLargeError:
                return "zu-groß", ()
        if plan is None:
            return "enthalten", ()
        conflicts = plan[1]
        return ("konflikt", conflicts) if conflicts else ("bereit", ())

    def merge(
        self,
        repo_id: int,
        source: str,
        *,
        expected: str,
        author: str,
        message: str,
        now: datetime,
        zone_seconds: int = 0,
    ) -> tuple[str, str]:
        """Führt den Branch ``source`` nach main zusammen: ein Stand mit zwei Eltern.

        Zusammengeführt wird je Datei: Was nur ``source`` seit dem gemeinsamen Stand geändert
        hat, kommt dazu. Haben beide Seiten dieselbe Datei unterschiedlich geändert:
        MergeConflictError, aufzulösen per Git. ``expected`` ist die Spitze von main, von der
        die Seite ausging. Liefert (neuer Stand, zusammengeführte Spitze von ``source``)."""
        if source == MAIN:
            raise NotFoundError("main lässt sich nicht mit sich selbst zusammenführen.")
        with self.open(repo_id) as repo:
            try:
                old: ObjectID = repo.refs[BRANCH]
            except KeyError:
                raise NotFoundError("Das Repository hat noch keinen Branch main.") from None
            if old.decode("ascii") != expected:
                raise ConflictError("Inzwischen gibt es einen neueren Stand.")
            target = repo[old]
            assert isinstance(target, Commit)  # noqa: S101
            found = self._commit(repo, source)
            assert found is not None  # noqa: S101 - ein Branch zeigt immer auf einen Stand
            plan = self._merge_plan(repo, target, found)
            if plan is None:
                raise UnchangedError("Der Branch ist schon in main enthalten.")
            changes, conflicts = plan
            if conflicts:
                raise MergeConflictError(conflicts)
            try:
                tree_id = commit_tree_changes(repo.object_store, target.tree, changes)
            except (KeyError, ValueError, NotTreeError):
                raise StoreError("Das lässt sich im Portal nicht zusammenführen.") from None
            commit = _new_commit(tree_id, [old, found.id], author, message, now, zone_seconds)
            repo.object_store.add_object(commit)
            if not repo.refs.set_if_equals(BRANCH, old, commit.id):
                raise ConflictError("Inzwischen gibt es einen neueren Stand.")
            return commit.id.decode("ascii"), found.id.decode("ascii")

    @staticmethod
    def _merge_plan(
        repo: Repo, target: Commit, source: Commit
    ) -> tuple[list[tuple[bytes, int | None, ObjectID | None]], tuple[str, ...]] | None:
        """Die Änderungen von ``source`` für main und die Pfade, die kollidieren. None, wenn
        ``source`` schon in ``target`` enthalten ist."""
        bases = find_merge_base(repo, [target.id, source.id])
        if source.id in bases:
            return None
        base_tree: ObjectID | None = None
        if bases:
            base = repo[bases[0]]
            assert isinstance(base, Commit)  # noqa: S101
            base_tree = base.tree

        def side(tree: ObjectID) -> dict[bytes, tuple[int | None, ObjectID | None]]:
            result: dict[bytes, tuple[int | None, ObjectID | None]] = {}
            for change in tree_changes(repo.object_store, base_tree, tree):
                if len(result) >= MAX_MERGE_FILES:
                    raise TooLargeError("Zu viele Änderungen für einen Merge im Portal.")
                if change.type == CHANGE_DELETE:
                    if change.old is not None and change.old.path is not None:
                        result[change.old.path] = (None, None)
                elif change.new is not None and change.new.path is not None:
                    result[change.new.path] = (change.new.mode, change.new.sha)
            return result

        ours, theirs = side(target.tree), side(source.tree)

        def folders(paths: Iterator[bytes]) -> set[bytes]:
            found: set[bytes] = set()
            for path in paths:
                parts = path.split(b"/")
                found.update(b"/".join(parts[:n]) for n in range(1, len(parts)))
            return found

        our_folders, their_folders = folders(iter(ours)), folders(iter(theirs))
        conflicts = sorted(
            path.decode("utf-8", "replace")
            for path, result in theirs.items()
            if (path in ours and ours[path] != result) or path in our_folders
        )
        conflicts += sorted(
            path.decode("utf-8", "replace")
            for path in ours
            if path in their_folders and path not in theirs
        )
        changes = [
            (path, mode, sha)
            for path, (mode, sha) in theirs.items()
            if ours.get(path) != (mode, sha)
        ]
        return changes, tuple(conflicts)


def _new_commit(
    tree: ObjectID,
    parents: list[ObjectID],
    author: str,
    message: str,
    now: datetime,
    zone_seconds: int,
) -> Commit:
    commit = Commit()
    commit.tree = tree
    commit.parents = parents
    commit.author = commit.committer = author.encode("utf-8")
    commit.author_time = commit.commit_time = int(now.timestamp())
    commit.author_timezone = commit.commit_timezone = zone_seconds
    commit.encoding = b"UTF-8"
    commit.message = message.strip().encode("utf-8") + b"\n"
    return commit

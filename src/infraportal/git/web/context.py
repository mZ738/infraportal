"""Git: was die Module der Oberfläche von create_app bekommen."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from fastapi import Request

from ...db import Database
from ...followups import Followups, Gone
from ...repository import Session
from ...ui.kit import Note, Render
from ..files import FileIndex
from ..repository import GitRepository, RepoRow
from ..store import Store
from .refs import Linker


class Save(Protocol):
    """Legt einen Stand auf main an, hält ihn fest und benachrichtigt; liefert seine Kennung.

    ``files``: je Pfad der neue Inhalt, None löscht. ``expected``: die Spitze, von der die
    Seite ausging (None: leeres Repository)."""

    def __call__(
        self,
        request: Request,
        session: Session,
        repo: RepoRow,
        files: Sequence[tuple[tuple[str, ...], bytes | None]],
        comment: str,
        expected: str | None,
        action: str,
    ) -> str: ...


class Merge(Protocol):
    """Führt einen Branch nach main zusammen (seit 3.56.0), hält es fest und benachrichtigt;
    liefert (neuer Stand, zusammengeführte Spitze des Branches)."""

    def __call__(
        self,
        request: Request,
        session: Session,
        repo: RepoRow,
        source: str,
        message: str,
        expected: str,
    ) -> tuple[str, str]: ...


@dataclass(frozen=True)
class GitContext:
    """Dienste und Helfer aus create_app; jedes Modul nimmt sich, was es braucht."""

    database: Database
    store: Store
    repos: GitRepository
    files: FileIndex
    """Feste Nummern der Dateien auf main (``#git/files/12``)."""
    render: Render
    note: Note
    load: Callable[[str], RepoRow]
    """Das Repository zu diesem Namen, wenn die laufende Anfrage es sieht; sonst 404."""
    locate: Callable[[str], tuple[str, ...]]
    """Pfad aus der Adresse als Ebenen, sonst 404."""
    repo_context: Callable[[Request, Session, RepoRow], dict[str, Any]]
    """Was jede Seite eines Repositorys braucht (Adresse zum Klonen, Rechte)."""
    base_url: Callable[[Request], str]
    """Adresse des Portals ohne Schrägstrich am Ende."""
    save: Save
    merge: Merge
    inform: Callable[[RepoRow, int, str, str, str], None]
    """Nachricht an die Beobachter außer der Person selbst (seit 3.56.0): Repository,
    Nummer der Person, Betreff, Zeile, Adresse ab ``/``."""
    max_bytes: int
    """Größte Datei und größter Push."""
    linker: Callable[[Request], Linker]
    """Verweise auf Aufgaben und andere Einträge für die Person der Anfrage (seit 3.56.0)."""
    followups: Followups | None = None
    """Verweise vor dem endgültigen Löschen zeigen, danach Aufgaben anlegen (seit 3.65.0)."""

    def gone(self, repo: RepoRow) -> list[Gone]:
        """Das Repository und seine Merge Requests, die mit ihm verschwinden."""
        return [
            Gone("git", repo.id, repo.name, repo.team),
            *(
                Gone("git/mr", mr.id, f"{repo.name} !{mr.number} {mr.title}", repo.team)
                for mr in self.repos.mrs(repo.id, None)
            ),
        ]

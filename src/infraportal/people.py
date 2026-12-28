"""Personen mit ihrem Anzeigenamen zeigen (seit 5.0.0).

Gespeichert ist überall der Anmeldename (``users.username``); er bleibt es auch. Was eine Seite
oder eine Nachricht zeigt, löst dieses Modul auf: ``kim`` wird „Muster, Kim“
(``users.display_name``, kommt aus dem AD). Alle Anwendungen nutzen dieselben Filter, gesetzt von
``ui.kit.make_templates``:

* ``{{ wert|person }}``: Name, mit dem Anmeldenamen als ``title``. Für Text in der Seite.
* ``{{ wert|person_name }}``: nur der Text. Für Attribute und ``<option>``.
* ``{{ wert|person_account }}``: Name und dahinter sichtbar der Anmeldename. Für die Verwaltung
  und das Änderungsprotokoll, wo es auf das Konto ankommt.

Was kein Benutzer des Portals ist (gelöschte Konten, „System“, „API-Token: …“, Konten fremder
Systeme), bleibt unverändert. Der Name ist ein Text von außen: Er geht nur maskiert in die Seite.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from markupsafe import Markup

from .audit import ACTOR_API, ACTOR_CLI, ACTOR_SYSTEM
from .db import Database
from .shared import keep

KEEP_SECONDS = 5.0
"""So lange gilt ein gelesener Stand. ``Repository`` verwirft ihn bei jeder Änderung sofort; die
Frist gilt nur für Änderungen aus einem anderen Prozess (Kommandozeile)."""

_TECHNICAL = frozenset({ACTOR_SYSTEM, ACTOR_API, ACTOR_CLI})


@dataclass(frozen=True)
class Person:
    username: str
    name: str
    """Anzeigename, ohne einen solchen der Benutzername."""
    label: str
    """Wie ``name``; heißen zwei Benutzer gleich, steht der Benutzername in Klammern dabei."""


@dataclass(frozen=True)
class _Snapshot:
    read_at: float
    exact: dict[str, Person]
    forms: dict[str, Person | None]
    """Schreibweisen in Kleinbuchstaben; None = trifft auf mehrere zu, also auf niemanden."""


def labelled(rows: Iterable[Any]) -> list[tuple[int, str]]:
    """(Nummer, Name) je Zeile mit ``id``, ``username`` und ``display_name``. Tragen zwei
    denselben Namen, steht der Benutzername dabei."""
    people = [(r["id"], r["display_name"] or r["username"], r["username"]) for r in rows]
    seen: dict[str, int] = {}
    for _, label, _ in people:
        seen[label.casefold()] = seen.get(label.casefold(), 0) + 1
    return [
        (uid, f"{label} ({username})" if seen[label.casefold()] > 1 else label)
        for uid, label, username in people
    ]


def _ad_forms(account: str, domain: str) -> set[str]:
    """``domäne\\konto`` und ``konto@domäne``, mit der ganzen Domäne und mit ihrem ersten Teil."""
    if not account or not domain:
        return set()
    account, domain = account.casefold(), domain.casefold()
    names = {domain, domain.partition(".")[0]}
    return {f"{name}\\{account}" for name in names} | {f"{account}@{name}" for name in names}


def _snapshot(rows: list[Any]) -> _Snapshot:
    labels = dict(labelled(rows))
    people = [
        (Person(r["username"], r["display_name"] or r["username"], labels[r["id"]]), r)
        for r in rows
    ]
    exact = {person.username: person for person, _ in people}
    names: dict[str, Person | None] = {p.username.casefold(): p for p, _ in people}
    others: dict[str, Person | None] = {}
    for person, row in people:
        forms = _ad_forms(row["ad_account"], row["ad_domain"])
        # Der Dateiname einer Dokumentversion fasst kein @ (docs/store.py schreibt dafür „-“).
        forms.add(person.username.casefold().replace("@", "-"))
        for form in forms:
            taken = others.get(form, person)
            others[form] = person if taken is person else None
    # Ein Benutzername geht jeder anderen Schreibweise vor.
    return _Snapshot(time.monotonic(), exact, {**others, **names})


class PeopleNames:
    """Anzeigenamen aller Benutzer, aus einem kurz gehaltenen Stand der Tabelle ``users``."""

    def __init__(self, database: Database) -> None:
        self._db = database
        self._held: _Snapshot | None = None
        self._changes = 0
        self._lock = threading.Lock()

    def forget(self) -> None:
        """Nach einer Änderung an den Benutzern: Der nächste Aufruf liest neu."""
        with self._lock:
            self._changes += 1
            self._held = None

    def _current(self) -> _Snapshot:
        with self._lock:
            held, changes = self._held, self._changes
        if held is not None and time.monotonic() - held.read_at < KEEP_SECONDS:
            return held
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, username, display_name, ad_account, ad_domain FROM users"
            ).fetchall()
        fresh = _snapshot(rows)
        with self._lock:
            # Änderte sich beim Lesen etwas, gilt der Stand nur für diesen einen Aufruf.
            if changes == self._changes:
                self._held = fresh
        return fresh

    def find(self, value: object) -> Person | None:
        """Der Benutzer zu einem gespeicherten Konto; None, wenn es keiner des Portals ist."""
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            return None
        held = self._current()
        if text in held.exact:
            return held.exact[text]
        return None if text in _TECHNICAL else held.forms.get(text.casefold())

    def text(self, value: Any) -> str:
        """Der Name als reiner Text: für Nachrichten, Attribute und Auswahlfelder."""
        person = self.find(value)
        return person.label if person else str(value or "")

    def html(self, value: Any) -> Any:
        """Der Name für eine Seite, mit dem Anmeldenamen als ``title``."""
        person = self.find(value)
        if person is None or person.label == person.username:
            return self.text(value)
        return Markup('<span title="{}">{}</span>').format(person.username, person.label)

    def account(self, value: Any) -> Any:
        """Name und dahinter das Konto, so wie es gespeichert ist."""
        person = self.find(value)
        if person is None or person.name == person.username:
            return str(value or "")
        return Markup('{} <span class="muted mono small">{}</span>').format(person.name, value)

    def accounts_named(self, text: str) -> tuple[str, ...]:
        """Benutzernamen, deren Anzeigename ``text`` enthält; leer, wenn ``text`` selbst ein
        Benutzername ist (dann ist genau dieser gemeint)."""
        wanted = " ".join(text.split()).casefold()
        if not wanted or self.find(text) is not None:
            return ()
        return tuple(
            person.username
            for person in self._current().exact.values()
            if person.name != person.username and wanted in person.name.casefold()
        )


def names(database: Database) -> PeopleNames:
    """Die Namen dieser Datenbank, einmal je Prozess."""
    return keep(database.path, "people.names", lambda: PeopleNames(database))


def install(env: Any, database: Database | None) -> None:
    """Setzt die Filter in einer Jinja-Umgebung; ohne Datenbank bleibt jeder Wert, wie er ist."""
    people = names(database) if database is not None else None

    def plain(value: Any) -> str:
        return str(value or "")

    env.filters["person"] = people.html if people else plain
    env.filters["person_name"] = people.text if people else plain
    env.filters["person_account"] = people.account if people else plain

"""Gleichzeitiges Bearbeiten: Ein Formular überschreibt nichts, was seit dem Öffnen dazukam.

Das Formular trägt je Feld eine Prüfsumme des Werts, den es beim Öffnen gezeigt hat
(``form_seen``). Beim Speichern vergleicht :func:`guard` je Feld drei Stände: gezeigt, eingegeben,
jetzt gespeichert.

* Niemand sonst hat etwas geändert: Es wird gespeichert.
* Sonst wird nichts gespeichert (:class:`EditConflictError`). Das Formular erscheint wieder:
  Felder, die nur die andere Person geändert hat, tragen deren Wert, die eigenen Eingaben bleiben
  stehen, und zu Feldern, die beide geändert haben, steht der gespeicherte Wert dabei. Speichert
  man noch einmal, gilt, was im Formular steht.

Mit ``merge=True`` (Formulare aus vielen unabhängigen Werten, etwa Einstellungen) ist nur ein
Feld ein Konflikt, das beide geändert haben; geschrieben werden die Felder aus ``Guarded.mine``.

Verwendung in einer Route::

    values = edits.marked(license_values(item))          # Seite öffnen
    {{ edit_mark(values) }}                              # im <form> der Vorlage (_form.html)

    values = await posted(request, session, *FIELDS, edits.SEEN)
    try:
        with edits.guard(database, f"licenses/{number}", current, values, TITLES, session):
            repository.save(...)
    except edits.EditConflictError as exc:
        return form(request, session, item, exc.values, exc)   # Status exc.status_code
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from .db import Database, from_db_timestamp, to_db_timestamp, utc_now
from .fielderrors import FormError
from .repository import Session
from .shared import keep

SEEN = "form_seen"
"""Name des versteckten Felds und der Schlüssel in ``values``."""
KEEP_DAYS = 30
"""So lange weiß das Portal, wer ein Formular zuletzt gespeichert hat."""


@dataclass(frozen=True)
class Field:
    """Ein Formularfeld in der Meldung: Titel und, bei einer Auswahl, die Titel der Werte."""

    title: str
    choices: Mapping[str, str] | None = None

    def show(self, value: str) -> str:
        return (self.choices or {}).get(value, value)


Fields = Mapping[str, "Field | str"]


@dataclass(frozen=True)
class Difference:
    """Ein Feld, das jemand anderes geändert hat, mit dem jetzt gespeicherten Wert."""

    name: str
    title: str
    stored: str


@dataclass(frozen=True)
class Guarded:
    mine: frozenset[str]
    """Felder, die in diesem Formular geändert wurden; alle, wenn die Prüfsummen fehlen."""


class EditConflictError(FormError):
    """Der Eintrag wurde geändert, seit das Formular geöffnet wurde; nichts ist gespeichert."""

    status_code = 409

    def __init__(
        self,
        values: dict[str, str],
        both: tuple[Difference, ...],
        taken: tuple[Difference, ...],
        by: str,
        at: datetime | None,
    ) -> None:
        super().__init__({d.name: f"{d.title}: inzwischen auch anderswo geändert" for d in both})
        self.values = values
        """Werte für das Formular, samt neuer Prüfsummen."""
        self.both = both
        self.taken = taken
        self.by = by
        """Benutzername, leer wenn nicht bekannt."""
        self.at = at

    def __str__(self) -> str:
        return "Nicht gespeichert: Der Eintrag wurde inzwischen geändert."


def _plain(value: str) -> str:
    # Der Browser schickt Zeilenumbrüche als CRLF.
    return value.replace("\r\n", "\n").strip()


def _sum(value: str) -> str:
    return hashlib.sha256(_plain(value).encode("utf-8")).hexdigest()[:16]


def mark(values: Mapping[str, str]) -> str:
    """Die Prüfsummen aller Felder als eine Zeile für das versteckte Feld."""
    return " ".join(f"{name}:{_sum(value)}" for name, value in values.items() if name != SEEN)


def marked(values: Mapping[str, str]) -> dict[str, str]:
    """``values`` samt Prüfsummen; für die Seite, die den gespeicherten Stand zeigt."""
    return {**values, SEEN: mark(values)}


def _read(line: str) -> dict[str, str]:
    pairs = (part.rpartition(":") for part in line.split())
    return {name: digest for name, _, digest in pairs if name}


def _title(fields: Fields, name: str) -> Field:
    found = fields[name]
    return found if isinstance(found, Field) else Field(found)


@contextmanager
def guard(
    database: Database,
    item: str,
    current: Callable[[], Mapping[str, str]],
    sent: Mapping[str, str],
    fields: Fields,
    session: Session,
    *,
    merge: bool = False,
) -> Iterator[Guarded]:
    """Speichert den Block nur, wenn niemand sonst den Eintrag geändert hat.

    ``item`` nennt den Eintrag eindeutig (``licenses/12``). ``current`` liest den gespeicherten
    Stand in der Form der Formularwerte und läuft vor und nach dem Block. ``fields`` nennt die
    geprüften Felder. Ohne Prüfsummen im Formular wird nicht geprüft. Zwei Formulare speichern
    nie gleichzeitig: Im Block steht deshalb nur das Schreiben, kein Aufruf übers Netz.
    """
    with keep(database.path, "edits.lock", threading.RLock):
        stored = dict(current())
        seen = _read(sent.get(SEEN, ""))
        given = [name for name in fields if name in stored and name in sent]
        names = [name for name in given if name in seen]
        mine = {name for name in given if _sum(sent[name]) != seen.get(name)}
        other = {
            name
            for name in names
            if _sum(stored[name]) != seen[name] and _plain(stored[name]) != _plain(sent[name])
        }
        if other & mine if merge else other:
            by, at = _last_save(database, item, stored)
            found = {
                name: Difference(
                    name,
                    _title(fields, name).title,
                    _title(fields, name).show(stored[name]),
                )
                for name in names
                if name in other
            }
            raise EditConflictError(
                {**sent, **{name: stored[name] for name in other - mine}, SEEN: mark(stored)},
                tuple(d for name, d in found.items() if name in mine),
                tuple(d for name, d in found.items() if name not in mine),
                by,
                at,
            )
        yield Guarded(frozenset(mine))
        now = dict(current())
        if _state(now) != _state(stored):
            _remember(database, item, now, session.user.username)


def _state(values: Mapping[str, str]) -> str:
    return _sum(mark(values))


def _last_save(
    database: Database, item: str, stored: Mapping[str, str]
) -> tuple[str, datetime | None]:
    """Wer den jetzigen Stand gespeichert hat; unbekannt, wenn er auf anderem Weg entstand."""
    with database.connect() as conn:
        row = conn.execute(
            "SELECT state, username, saved_at FROM form_saves WHERE item = ?", (item,)
        ).fetchone()
    if row is None or row["state"] != _state(stored):
        return "", None
    return row["username"], from_db_timestamp(row["saved_at"])


def _remember(database: Database, item: str, stored: Mapping[str, str], username: str) -> None:
    now = utc_now()
    with database.transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO form_saves (item, state, username, saved_at)"
            " VALUES (?, ?, ?, ?)",
            (item, _state(stored), username, to_db_timestamp(now)),
        )
        conn.execute(
            "DELETE FROM form_saves WHERE saved_at < ?",
            (to_db_timestamp(now - timedelta(days=KEEP_DAYS)),),
        )

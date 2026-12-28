"""Eigene Startseite (seit 4.10.0): welche Bausteine ein Benutzer in welcher Reihenfolge sieht.

Dieses Modul kennt nur Schlüssel, Reihenfolge, Breite und Zeitraum (Tabelle
``user_home_widgets``); was ein Baustein zeigt und wer ihn haben darf, steht in
``home_widgets.py``.

Hat ein Benutzer keine Zeile, gilt die Vorgabe: alle Bausteine in der Reihenfolge der Registry,
halbe Breite. Die erste eigene Änderung schreibt alle Bausteine fest; „Entfernen“ blendet aus
(``hidden``), statt die Zeile zu löschen. So heißt „keine Zeile“ immer Vorgabe und nie „alles
entfernt“. Ein Baustein, den es beim Festschreiben noch nicht gab, steht danach unter
„Hinzufügen“. Zeilen zu einem Schlüssel, den das Programm nicht (mehr) kennt, bleiben liegen
und werden übergangen.

Ob jemand einen Baustein haben darf, steht nicht in der Tabelle: Das prüft die Oberfläche bei
jedem Rendern. „Hoch“ und „Runter“ tauschen deshalb mit dem nächsten Baustein, den der Benutzer
gerade sieht (``visible``), nicht mit einem, der ihm verborgen ist.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace

from ..db import Database, to_db_timestamp, utc_now

WIDTH_HALF = "half"
WIDTH_FULL = "full"
WIDTHS = {WIDTH_HALF: "Halb", WIDTH_FULL: "Ganz"}
"""Breite und Aufschrift, in der Reihenfolge der Auswahl."""
DAY_CHOICES = (7, 14, 30)
"""Zeiträume in Tagen für Bausteine mit Zeitraum („Läuft bald ab“)."""
DEFAULT_DAYS = 14


@dataclass(frozen=True)
class Placement:
    """Ein Baustein auf der Startseite eines Benutzers."""

    key: str
    width: str = WIDTH_HALF
    days: int = DEFAULT_DAYS
    hidden: bool = False

    @property
    def full(self) -> bool:
        return self.width == WIDTH_FULL


class UnknownWidgetError(ValueError):
    """Der Baustein steht für diesen Benutzer nicht zur Wahl (unbekannt, kein Recht, nicht da)."""


class HomeLayoutStore:
    """Liest und ändert die Anordnung eines Benutzers. ``keys`` sind die Schlüssel der Registry
    in der Reihenfolge der Vorgabe."""

    def __init__(self, database: Database, keys: Sequence[str]) -> None:
        self._db = database
        self._keys = tuple(keys)

    def _default(self) -> list[Placement]:
        return [Placement(key) for key in self._keys]

    def _read(self, conn, user_id: int) -> tuple[list[Placement], bool]:
        rows = conn.execute(
            "SELECT widget, width, days, hidden FROM user_home_widgets WHERE user_id = ?"
            " ORDER BY position, widget",
            (user_id,),
        ).fetchall()
        if not rows:
            return self._default(), False
        found = [
            Placement(
                r["widget"],
                r["width"] if r["width"] in WIDTHS else WIDTH_HALF,
                r["days"] if r["days"] in DAY_CHOICES else DEFAULT_DAYS,
                bool(r["hidden"]),
            )
            for r in rows
            if r["widget"] in self._keys
        ]
        # Seit dem Festschreiben dazugekommen: steht ausgeblendet am Ende, also unter „Hinzufügen“.
        known = {p.key for p in found}
        found += [Placement(key, hidden=True) for key in self._keys if key not in known]
        return found, True

    def read(self, user_id: int) -> tuple[list[Placement], bool]:
        """Alle bekannten Bausteine in der Reihenfolge des Benutzers, auch die entfernten, und
        ob er eine eigene Anordnung hat (sonst gilt die Vorgabe). Eine Verbindung für beides."""
        with self._db.connect() as conn:
            return self._read(conn, user_id)

    def placements(self, user_id: int) -> list[Placement]:
        return self.read(user_id)[0]

    def customized(self, user_id: int) -> bool:
        return self.read(user_id)[1]

    def _write(self, conn, user_id: int, placements: Sequence[Placement]) -> None:
        stamp = to_db_timestamp(utc_now())
        marks = ", ".join("?" for _ in self._keys)
        # Zeilen unbekannter Schlüssel bleiben (ein älteres Programm könnte sie wieder kennen).
        conn.execute(
            f"DELETE FROM user_home_widgets WHERE user_id = ? AND widget IN ({marks})",  # noqa: S608
            (user_id, *self._keys),
        )
        conn.executemany(
            "INSERT INTO user_home_widgets (user_id, widget, position, width, days, hidden,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (user_id, p.key, index, p.width, p.days, int(p.hidden), stamp)
                for index, p in enumerate(placements, 1)
            ],
        )

    def move(self, user_id: int, key: str, visible: Collection[str], *, up: bool) -> bool:
        """Tauscht mit dem nächsten sichtbaren Baustein davor oder danach; False am Rand."""
        if key not in self._keys or key not in visible:
            raise UnknownWidgetError(key)
        with self._db.transaction() as conn:
            items, _ = self._read(conn, user_id)
            shown = [i for i, p in enumerate(items) if not p.hidden and p.key in visible]
            here = next((i for i in shown if items[i].key == key), None)
            if here is None:
                raise UnknownWidgetError(key)
            at = shown.index(here) + (-1 if up else 1)
            if not 0 <= at < len(shown):
                return False
            other = shown[at]
            items[here], items[other] = items[other], items[here]
            self._write(conn, user_id, items)
        return True

    def _replace(self, user_id: int, key: str, visible: Collection[str], **changes) -> None:
        if key not in self._keys or key not in visible:
            raise UnknownWidgetError(key)
        with self._db.transaction() as conn:
            items, _ = self._read(conn, user_id)
            changed = [replace(p, **changes) if p.key == key else p for p in items]
            self._write(conn, user_id, changed)

    def set_options(
        self, user_id: int, key: str, visible: Collection[str], *, width: str, days: int | None
    ) -> None:
        """Breite und, bei einem Baustein mit Zeitraum, die Tage. ``days`` None lässt sie stehen."""
        if width not in WIDTHS or (days is not None and days not in DAY_CHOICES):
            raise ValueError("unbekannte Breite oder unbekannter Zeitraum")
        changes: dict[str, object] = {"width": width}
        if days is not None:
            changes["days"] = days
        self._replace(user_id, key, visible, **changes)

    def remove(self, user_id: int, key: str, visible: Collection[str]) -> None:
        self._replace(user_id, key, visible, hidden=True)

    def add(self, user_id: int, key: str, visible: Collection[str]) -> None:
        """Stellt einen entfernten Baustein ans Ende der Startseite."""
        if key not in self._keys or key not in visible:
            raise UnknownWidgetError(key)
        with self._db.transaction() as conn:
            items, _ = self._read(conn, user_id)
            chosen = next(p for p in items if p.key == key)
            rest = [p for p in items if p.key != key]
            self._write(conn, user_id, [*rest, replace(chosen, hidden=False)])

    def reset(self, user_id: int) -> None:
        """Zurück zur Vorgabe: keine Zeile mehr."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM user_home_widgets WHERE user_id = ?", (user_id,))

"""Verantwortliche am Server (seit 3.66.0): Person, Vertretung und ein freier Text.

Person und Vertretung sind Benutzer des Portals; gezeigt wird ihr Name aus dem AD, ohne einen
solchen der Benutzername (seit 4.13.0, vorher immer der Benutzername). Sie stehen auf der Seite
des Servers, lassen sich in der Liste filtern („Meine Server“), zählen in der Reifegrad-Prüfung
„Angaben zum Server vollständig“ (eine Person muss eingetragen sein) und bekommen die Alarme des
Servers an ihr
Standardziel: kritisch und Warnung, wenn die Person es auf ihrer Seite „Benachrichtigungen“
nicht auf „nur kritisch“ oder „keine“ stellt (``notifications/owner_levels.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import teamscope
from ..db import Database, to_db_timestamp, utc_now
from ..people import labelled
from ..teamrestrictions import restricted_sql

LEVEL_OFF = "off"
"""Stufe „keine“ aus ``owner_alert_levels`` (gepflegt in ``notifications/owner_levels.py``)."""
MAX_NOTE = 200


@dataclass(frozen=True)
class Owners:
    system_id: int
    owner_id: int | None = None
    owner: str = ""
    """Name der verantwortlichen Person (Anzeigename, sonst Benutzername); leer = keine."""
    deputy_id: int | None = None
    deputy: str = ""
    note: str = ""
    updated_by: str = ""

    @property
    def empty(self) -> bool:
        return not (self.owner or self.deputy or self.note)

    def involves(self, user_id: int) -> bool:
        return user_id in (self.owner_id, self.deputy_id)


@dataclass(frozen=True)
class OwnerRoute:
    """Für den Alertmanager: Server, Benutzer und wie viel er bekommt."""

    server_id: int
    user_id: int
    level: str


# Wer einen Server sehen darf (und damit verantwortlich sein und seine Alarme bekommen kann):
# Admin, oder Anwendung Systeme und, wenn auf Sachgebiete eingeschränkt, das Sachgebiet des
# Servers. Gesperrte nie. Werte wie ROLE_ADMIN und SYSTEMS_APP stehen wörtlich (Test prüft es).
_NAME = "COALESCE(NULLIF(u.display_name, ''), u.username)"
_PERSON = "SELECT u.id, u.username, u.display_name FROM users u WHERE "
_CANDIDATES = (
    f"{_PERSON}u.disabled_at IS NULL AND (u.role = 'admin' OR"  # noqa: S608 - fester Ausdruck
    " (EXISTS (SELECT 1 FROM user_app_roles r"
    f" WHERE r.user_id = u.id AND r.app = 'systems') AND ({restricted_sql('u')} = 0 OR EXISTS ("
    " SELECT 1 FROM user_teams t JOIN servers v ON v.team = t.team WHERE t.user_id = u.id"
    " AND v.system_id = ?))))"
    " ORDER BY u.username COLLATE NOCASE"
)
# Dasselbe für ein Sachgebiet statt eines Servers: Das Serverformular prüft die Auswahl gegen
# das Sachgebiet, das gerade im Formular steht (seit 4.13.0).
_CANDIDATES_TEAM = (
    f"{_PERSON}u.disabled_at IS NULL AND (u.role = 'admin' OR"  # noqa: S608 - fester Ausdruck
    " (EXISTS (SELECT 1 FROM user_app_roles r"
    f" WHERE r.user_id = u.id AND r.app = 'systems') AND ({restricted_sql('u')} = 0 OR EXISTS ("
    " SELECT 1 FROM user_teams t WHERE t.user_id = u.id AND t.team = ?))))"
    " ORDER BY u.username COLLATE NOCASE"
)
# Alle, die überhaupt verantwortlich sein können (irgendeinen Server sehen dürfen).
_PEOPLE = (
    f"{_PERSON}u.disabled_at IS NULL AND (u.role = 'admin' OR"  # noqa: S608 - fester Ausdruck
    " EXISTS (SELECT 1 FROM user_app_roles r"
    " WHERE r.user_id = u.id AND r.app = 'systems'))"
    " ORDER BY u.username COLLATE NOCASE"
)
# Systeme, die eine Person sehen darf; dieselbe Bedingung wie _CANDIDATES, von der Person aus.
_VISIBLE = (
    "SELECT s.id FROM systems s WHERE EXISTS (SELECT 1 FROM users u WHERE u.id = ? AND "  # noqa: S608 - fester Ausdruck
    "u.disabled_at IS NULL AND (u.role = 'admin' OR (EXISTS (SELECT 1 FROM user_app_roles r"
    f" WHERE r.user_id = u.id AND r.app = 'systems') AND ({restricted_sql('u')} = 0 OR EXISTS ("
    " SELECT 1 FROM user_teams t JOIN servers v ON v.team = t.team WHERE t.user_id = u.id"
    " AND v.system_id = s.id)))))"
)
_ROUTES = (
    "SELECT s.id AS server_id, u.id AS user_id, COALESCE(l.level, 'warning') AS level"  # noqa: S608 - fester Ausdruck
    " FROM system_owners o JOIN systems s ON s.id = o.system_id"
    " JOIN users u ON u.id IN (o.owner_user_id, o.deputy_user_id)"
    " LEFT JOIN owner_alert_levels l ON l.user_id = u.id WHERE "
    "u.disabled_at IS NULL AND (u.role = 'admin' OR (EXISTS (SELECT 1 FROM user_app_roles r"
    f" WHERE r.user_id = u.id AND r.app = 'systems') AND ({restricted_sql('u')} = 0 OR EXISTS ("
    " SELECT 1 FROM user_teams t JOIN servers v ON v.team = t.team WHERE t.user_id = u.id"
    " AND v.system_id = s.id))))"
    " ORDER BY s.id, u.id"
)
_SELECT = (
    f"SELECT o.system_id, o.owner_user_id, {_NAME} AS owner, o.deputy_user_id,"  # noqa: S608 - fester Ausdruck
    f" {_NAME.replace('u.', 'd.')} AS deputy, o.note, o.updated_by FROM system_owners o"
    " LEFT JOIN users u ON u.id = o.owner_user_id"
    " LEFT JOIN users d ON d.id = o.deputy_user_id"
)


def _owners(row) -> Owners:
    return Owners(
        system_id=row["system_id"],
        owner_id=row["owner_user_id"],
        owner=row["owner"] or "",
        deputy_id=row["deputy_user_id"],
        deputy=row["deputy"] or "",
        note=row["note"],
        updated_by=row["updated_by"],
    )


OWNER_REQUIRED = "Bitte eine verantwortliche Person wählen."


def chosen(owner: str, deputy: str, note: str) -> tuple[int, int | None, str]:
    """Person, Vertretung und Text aus Formularfeldern; ValueError mit dem Feld als erstem
    Argument und dem Text als zweitem. Die Person ist seit 4.13.0 Pflicht: Ein Formular kann
    sie ersetzen, aber nicht entfernen. Vertretung und Text dürfen leer sein."""
    ids: list[int | None] = []
    for field, raw in (("owner", owner), ("deputy", deputy)):
        text = raw.strip()
        if text and not (text.isascii() and text.isdigit() and len(text) <= 9):
            raise ValueError(field, "Unbekannte Person.")
        ids.append(int(text) if text else None)
    if ids[0] is None:
        raise ValueError("owner", OWNER_REQUIRED)
    if ids[0] == ids[1]:
        raise ValueError("deputy", "Person und Vertretung müssen verschieden sein.")
    text = " ".join(note.split())
    if len(text) > MAX_NOTE:
        raise ValueError("note", f"Der Text ist länger als {MAX_NOTE} Zeichen.")
    return ids[0], ids[1], text


def describe(owners: Owners) -> str:
    """Für Protokoll und Änderungsprotokoll."""
    text = f"{owners.owner or '—'}, Vertretung {owners.deputy or '—'}"
    return f"{text}, {owners.note}" if owners.note else text


class OwnerStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, system_id: int) -> Owners:
        with self._db.connect() as conn:
            row = conn.execute(_SELECT + " WHERE o.system_id = ?", (system_id,)).fetchone()
        return _owners(row) if row else Owners(system_id)

    def all(self) -> dict[int, Owners]:
        with self._db.connect() as conn:
            return {r["system_id"]: _owners(r) for r in conn.execute(_SELECT)}

    def candidates(self, system_id: int) -> list[tuple[int, str]]:
        """Wer verantwortlich sein kann: wer den Server sehen darf, nach Name sortiert."""
        with self._db.connect() as conn:
            return labelled(conn.execute(_CANDIDATES, (system_id,)).fetchall())

    def candidates_for_team(self, team: str) -> list[tuple[int, str]]:
        """Wer einen Server dieses Sachgebiets sehen dürfte (seit 4.13.0)."""
        with self._db.connect() as conn:
            return labelled(conn.execute(_CANDIDATES_TEAM, (team,)).fetchall())

    def people(self) -> list[tuple[int, str]]:
        """Alle, die für irgendeinen Server verantwortlich sein können (seit 4.13.0)."""
        with self._db.connect() as conn:
            return labelled(conn.execute(_PEOPLE).fetchall())

    def owned(self) -> set[int]:
        """Systeme mit verantwortlicher Person (seit 4.13.0, Filter „ohne Verantwortliche“)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT system_id FROM system_owners WHERE owner_user_id IS NOT NULL"
            )
            return {r["system_id"] for r in rows}

    def find_person(self, text: str) -> tuple[int, str] | None:
        """Die eine Person mit diesem Namen (wie in :meth:`people`) oder Benutzernamen; None,
        wenn es keine oder mehrere gibt (seit 4.13.0, für die Sammelbearbeitung)."""
        wanted = " ".join(text.split()).casefold()
        with self._db.connect() as conn:
            rows = conn.execute(_PEOPLE).fetchall()
        choices = labelled(rows)
        by_label = [person for person in choices if person[1].casefold() == wanted]
        if len(by_label) == 1:
            return by_label[0]
        by_account = [
            person
            for person, row in zip(choices, rows, strict=True)
            if row["username"].casefold() == wanted
        ]
        return by_account[0] if len(by_account) == 1 else None

    def visible_systems(self, user_id: int) -> set[int]:
        """Systeme, die diese Person sehen darf (seit 4.13.0, für die Sammelbearbeitung)."""
        with self._db.connect() as conn:
            return {r["id"] for r in conn.execute(_VISIBLE, (user_id,))}

    def systems_of(self, user_id: int) -> set[int]:
        """Systeme, für die der Benutzer Person oder Vertretung ist („Meine Server“)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT system_id FROM system_owners WHERE owner_user_id = ? OR deputy_user_id = ?",
                (user_id, user_id),
            )
            return {r["system_id"] for r in rows}

    def save(
        self,
        system_id: int,
        *,
        owner_id: int | None,
        deputy_id: int | None,
        note: str,
        by: str,
    ) -> None:
        if owner_id is not None and owner_id == deputy_id:
            raise ValueError("Person und Vertretung müssen verschieden sein.")
        if len(note) > MAX_NOTE:
            raise ValueError(f"Der Text ist länger als {MAX_NOTE} Zeichen.")
        allowed = {uid for uid, _ in self.candidates(system_id)}
        if any(uid is not None and uid not in allowed for uid in (owner_id, deputy_id)):
            raise ValueError("Diese Person darf den Server nicht sehen.")
        with self._db.transaction() as conn:
            if owner_id is None and deputy_id is None and not note:
                conn.execute("DELETE FROM system_owners WHERE system_id = ?", (system_id,))
                return
            conn.execute(
                "INSERT INTO system_owners (system_id, owner_user_id, deputy_user_id, note,"
                " updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (system_id)"
                " DO UPDATE SET owner_user_id = excluded.owner_user_id,"
                " deputy_user_id = excluded.deputy_user_id, note = excluded.note,"
                " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                (system_id, owner_id, deputy_id, note, by, to_db_timestamp(utc_now())),
            )

    @teamscope.unrestricted()
    def routes(self) -> list[OwnerRoute]:
        """Je Server und Person (oder Vertretung) eine Zeile, ohne gesperrte Konten und ohne
        Personen, die „keine“ gewählt haben. Für den Alertmanager, ohne Einschränkung."""
        with self._db.connect() as conn:
            rows = conn.execute(_ROUTES).fetchall()
        return [
            OwnerRoute(r["server_id"], r["user_id"], r["level"])
            for r in rows
            if r["level"] != LEVEL_OFF
        ]

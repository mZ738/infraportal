"""Standard-Berechtigungen je Sachgebiet (seit 4.6.0).

Je Sachgebiet legt ein Admin fest, welche Rolle seine Mitglieder in welcher Anwendung bekommen.
Das ist eine Vorlage, keine Vererbung: Bekommt ein Benutzer das Sachgebiet (Verwaltung →
Benutzer), trägt das Portal die Rollen bei ihm ein, und danach sind es gewöhnliche Rollen. Es
hebt nur an: Wo der Benutzer schon dieselbe oder eine höhere Rolle hat, bleibt sie. Verliert er
das Sachgebiet, bleiben die Rollen stehen. Admins haben ohnehin alle Anwendungen.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .db import Database
from .repository import APP_ROLE_NONE, ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, UserRow, all_app_ids

RANK = {APP_ROLE_NONE: 0, ROLE_VIEWER: 1, ROLE_USER: 2}
"""Reihenfolge der Rollen in einer Anwendung; angehoben wird nur zu einer höheren."""
MAX_TEAMS = 200
"""So viele Sachgebiete zeigt und speichert die Seite höchstens (wie die Liste „Sachgebiet“)."""

Roles = dict[str, str]
"""Anwendung → Rolle; nur ``viewer`` und ``user``, „kein Zugriff“ steht nicht darin."""


@dataclass(frozen=True)
class Raise:
    """Eine Rolle, die ein Benutzer aus den Standards bekäme oder bekommen hat."""

    app: str
    before: str
    role: str


def team_names(rows: Iterable[UserRow], *more: Iterable[str]) -> list[str]:
    """Alle bekannten Sachgebiete: die der Benutzer und weitere Listen (Vorschläge, Standards).
    Je Schreibweise ohne Groß-/Kleinschreibung einmal, sortiert."""
    found: dict[str, str] = {}
    for names in (*more, *(row.member_teams for row in rows)):
        for name in names:
            text = " ".join(name.split())
            if text:
                found.setdefault(text.casefold(), text)
    return sorted(found.values(), key=str.casefold)


def spelling(names: Iterable[str], team: str) -> str:
    """Das Sachgebiet so, wie es in ``names`` steht; unbekannt bleibt es, wie es kam."""
    key = team.casefold()
    return next((name for name in names if name.casefold() == key), team)


def wanted_roles(defaults: Mapping[str, Roles], teams: Iterable[str]) -> Roles:
    """Was mehrere Sachgebiete zusammen vorgeben: je Anwendung die höchste Rolle."""
    by_key = {team.casefold(): roles for team, roles in defaults.items()}
    wanted: Roles = {}
    for team in teams:
        for app, role in by_key.get(" ".join(team.split()).casefold(), {}).items():
            if RANK[role] > RANK[wanted.get(app, APP_ROLE_NONE)]:
                wanted[app] = role
    return wanted


def raises_for(row: UserRow, wanted: Roles) -> list[Raise]:
    """Welche Rollen der Benutzer dazubekäme; leer bei Admins und wo nichts anzuheben ist."""
    if row.role == ROLE_ADMIN:
        return []
    return [
        Raise(app, row.role_for(app), role)
        for app, role in sorted(wanted.items())
        if RANK[role] > RANK.get(row.role_for(app), 0)
    ]


def members(rows: Iterable[UserRow], team: str) -> list[UserRow]:
    key = team.casefold()
    return [row for row in rows if key in {name.casefold() for name in row.member_teams}]


class TeamDefaults:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> dict[str, Roles]:
        """Sachgebiet → Anwendung → Rolle, nur für Anwendungen, die es gibt."""
        known = set(all_app_ids())
        found: dict[str, Roles] = {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT team, app, role FROM team_default_roles ORDER BY team COLLATE NOCASE, app"
            ).fetchall()
        for row in rows:
            if row["app"] in known and row["role"] in RANK:
                found.setdefault(row["team"], {})[row["app"]] = row["role"]
        return found

    def save(self, wanted: Mapping[str, Mapping[str, str]], apps: Iterable[str]) -> list[str]:
        """Setzt für die genannten Sachgebiete die Rollen der genannten Anwendungen; andere
        Anwendungen und Sachgebiete bleiben. Liefert je geändertem Sachgebiet eine Zeile fürs
        Änderungsprotokoll („Name: app=rolle, …“)."""
        shown = [app for app in apps if app in all_app_ids()]
        changed: list[str] = []
        with self._db.transaction() as conn:
            for team, roles in wanted.items():
                name = " ".join(team.split())
                if not name:
                    continue
                current = {
                    row["app"]: row["role"]
                    for row in conn.execute(
                        "SELECT app, role FROM team_default_roles WHERE team = ?", (name,)
                    )
                }
                done = []
                for app in shown:
                    role = roles.get(app, APP_ROLE_NONE)
                    if role not in RANK:
                        raise ValueError(f"Unbekannte Rolle {role!r}")
                    if current.get(app, APP_ROLE_NONE) == role:
                        continue
                    conn.execute(
                        "DELETE FROM team_default_roles WHERE team = ? AND app = ?", (name, app)
                    )
                    if role != APP_ROLE_NONE:
                        conn.execute(
                            "INSERT INTO team_default_roles (team, app, role) VALUES (?, ?, ?)",
                            (name, app, role),
                        )
                    done.append(f"{app}={role}")
                if done:
                    changed.append(f"{name}: {', '.join(done)}")
        return changed

    def apply(self, username: str, teams: Iterable[str]) -> list[Raise]:
        """Trägt beim Benutzer ein, was diese Sachgebiete vorgeben, und liefert, was sich
        geändert hat. Hebt nur an; Admins und unbekannte Benutzer bleiben unberührt."""
        wanted = wanted_roles(self.all(), teams)
        if not wanted:
            return []
        done: list[Raise] = []
        with self._db.transaction() as conn:
            user = conn.execute(
                "SELECT id, role FROM users WHERE username = ?", (username,)
            ).fetchone()
            if user is None or user["role"] == ROLE_ADMIN:
                return []
            current = {
                row["app"]: row["role"]
                for row in conn.execute(
                    "SELECT app, role FROM user_app_roles WHERE user_id = ?", (user["id"],)
                )
            }
            for app, role in sorted(wanted.items()):
                before = current.get(app, APP_ROLE_NONE)
                if RANK[role] <= RANK.get(before, 0):
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO user_app_roles (user_id, app, role) VALUES (?, ?, ?)",
                    (user["id"], app, role),
                )
                done.append(Raise(app, before, role))
        return done


def describe(raises: Iterable[Raise]) -> str:
    """„app=rolle, …“ fürs Änderungsprotokoll."""
    return ", ".join(f"{item.app}={item.role}" for item in raises)

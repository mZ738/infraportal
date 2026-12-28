"""Gemeinsames für die Tests der Anwendung Aufgaben: Benutzer, Aufgaben, Formulare."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository

from ..conftest import TEST_PASSWORD, csrf_from, login

OPEN_TEAM = "Stab"
"""Ein offenes Sachgebiet: Wer ihm angehört, ist nicht eingeschränkt (``teamrestrictions.py``)."""
OTHER = "Ein-anderes-Passwort-2026!"
ANNA = "2"
"""Nummer von anna in ``build_world`` (nach admin der zweite Benutzer): die Vorgabe für
„Verantwortlich“ in ``task_form``, seit jede Aufgabe eine verantwortliche Person braucht.
anna gehört zu Betrieb und Netz, ohne darauf eingeschränkt zu sein (seit 3.48.0 zählt die
Zugehörigkeit; bis 3.47.1 war jeder ohne Einschränkung überall wählbar)."""


@dataclass(frozen=True)
class World:
    settings: Settings
    database: Database
    users: Repository
    tasks: TaskRepository
    ids: dict[str, int]


def build_world(settings: Settings) -> World:
    """admin, anna: in Betrieb und Netz, nicht eingeschränkt; bert: Nur-Lesen, auf Betrieb
    eingeschränkt; carla: Benutzer, auf Netz eingeschränkt; dora: Benutzer in Betrieb und Netz,
    nie angemeldet; emil: Benutzer, auf Betrieb eingeschränkt, gesperrt."""
    database = Database(settings.database_path)
    database.migrate()
    users = Repository(database)
    ids: dict[str, int] = {}
    for name, role in (
        ("anna", ROLE_USER),
        ("bert", ROLE_VIEWER),
        ("carla", ROLE_USER),
        ("dora", ROLE_USER),
        ("emil", ROLE_USER),
    ):
        user = users.create_user(name, OTHER, role, apps=["tasks"])
        ids[name] = user.id
        if name != "dora":
            users.record_login(user)
    # Seit Migration 134 steht der Schalter am Sachgebiet: „Betrieb“ und „Netz“ sind
    # eingeschränkt (bert, carla, emil sehen nur ihres). anna und dora gehören zusätzlich zum
    # offenen Sachgebiet „Stab“ und sehen deshalb alles: Ein offenes Sachgebiet gewinnt.
    users.set_teams("admin", ("Betrieb", "Netz"))
    for name in ("anna", "dora"):
        users.set_teams(name, ("Betrieb", "Netz", OPEN_TEAM))
    users.set_teams("bert", ("Betrieb",), restricted=True)
    users.set_teams("carla", ("Netz",), restricted=True)
    users.set_teams("emil", ("Betrieb",), restricted=True)
    users.set_disabled("emil", True)
    with database.connect() as conn:
        ids["admin"] = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
    assert str(ids["anna"]) == ANNA
    return World(settings, database, users, TaskRepository(database), ids)


def add_task(world: World, title: str, team: str = "Betrieb", **fields: object) -> int:
    data = TaskInput(title=title, team=team, **fields)  # type: ignore[arg-type]
    return world.tasks.create(data, actor="admin", now=utc_now())


def give_receiver(world: World, user: str) -> None:
    stamp = to_db_timestamp(utc_now())
    with world.database.transaction() as conn:
        conn.execute(
            "INSERT INTO user_receivers (user_id, name, kind, address, enabled, is_default,"
            " created_at, updated_at) VALUES (?, 'Mail', 'email', 'a@firma.example', 1, 1, ?, ?)",
            (world.ids[user], stamp, stamp),
        )


def as_user(client: TestClient, name: str) -> str:
    """Als ``name`` anmelden; liefert das CSRF-Token der Sitzung."""
    client.cookies.clear()
    answer = login(client, name, TEST_PASSWORD if name == "admin" else OTHER)
    assert answer.status_code == 303, name
    return csrf_from(client.get("/account").text)


def task_form(token: str, **fields: str) -> dict[str, str]:
    data = {
        "csrf_token": token,
        "title": "Zertifikat erneuern",
        "description": "",
        "team": "Betrieb",
        "assignee": ANNA,
        "status": "offen",
        "waiting_for": "",
        "due_on": "",
        "priority": "normal",
        "tenants": "",
        "recurrence": "",
    }
    data.update(fields)
    return data


def day(value: date) -> str:
    return value.strftime("%d.%m.%Y")


def let_admin_in(world: World) -> None:
    """Der Admin aus dem Start des Portals war noch nie angemeldet und ist deshalb nicht
    wählbar; hiermit gilt er als angemeldet gewesen (dritte wählbare Person im Betrieb)."""
    with world.database.transaction() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now()), world.ids["admin"]),
        )


def add_helper(world: World, task_id: int, *names: str, by: str = "admin") -> None:
    """``names`` als Mitwirkende eintragen, als hätte ``by`` es getan."""
    for name in names:
        task = world.tasks.get(task_id)
        assert task is not None
        added = world.tasks.add_contributor(
            task,
            world.ids[name],
            actor=by,
            now=utc_now(),
            labels={},
            actor_id=world.ids[by],
        )
        assert added, name

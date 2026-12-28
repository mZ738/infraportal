"""Seit 3.47.0: Migration 69 legt die Tabellen der Anwendung Aufgaben an, ohne Daten zu ändern."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal import teamscope
from infraportal.db import _MIGRATIONS, Database, _split_statements, utc_now
from infraportal.tasks.models import TaskInput
from infraportal.tasks.repository import TaskRepository


def test_migration_69_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:68]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 68")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO licenses (product, team, tenants, created_at, updated_at)"
            " VALUES ('Editor', 'Betrieb', 'Mandant A', ?, ?)",
            (stamp, stamp),
        )

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 69
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        assert conn.execute("SELECT team, tenants FROM licenses").fetchall() == [
            ("Betrieb", "Mandant A")
        ]
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]

    tasks = TaskRepository(database)
    task_id = tasks.create(
        TaskInput(title="Prüfen", team="Betrieb", assignee_id=anna), actor="anna", now=utc_now()
    )
    tasks.add_item(task_id, "Eins", now=utc_now())
    tasks.add_comment(task_id, author_id=anna, author_name="anna", text="ok", now=utc_now())
    # Benutzer weg: Aufgabe bleibt ohne Person, Kommentar behält den Namen.
    with database.transaction() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (anna,))
    task = tasks.get(task_id)
    assert task is not None
    assert task.assignee_id is None
    assert tasks.comments(task_id)[0].author_name == "anna"
    # Aufgabe weg: Checkliste, Kommentare und Verlauf mit.
    tasks.delete(task_id)
    with closing(sqlite3.connect(path)) as conn:
        for table in ("task_checklist", "task_comments", "task_events"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table  # noqa: S608


def test_team_scope_filters_tasks_and_their_children(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    tasks = TaskRepository(database)
    own = tasks.create(TaskInput(title="A", team="Netz"), actor="x", now=utc_now())
    other = tasks.create(TaskInput(title="B", team="Betrieb"), actor="x", now=utc_now())
    tasks.add_item(other, "fremd", now=utc_now())
    with teamscope.restricted(["Netz"]):
        assert tasks.get(other) is None
        assert tasks.get(own) is not None
        assert tasks.checklist(other) == []
        assert tasks.teams() == ["Netz"]


def test_migration_70_keeps_tasks_and_adds_the_notification_tables(tmp_path: Path) -> None:
    """Stufe 2: Wer wann zugewiesen hat, Schalter je Benutzer, Protokoll der Tagesübersicht."""
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:69]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 69")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, assignee_id, created_at, updated_at)"
            " VALUES ('Alt', 'Betrieb', 1, ?, ?)",
            (stamp, stamp),
        )

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 70
    task = TaskRepository(database).get(1)
    assert task is not None
    assert task.assignee_id == 1
    # Bestehende Zuweisungen zählen nie als „neu zugewiesen“.
    assert task.assigned_at is None
    assert task.assigned_by_id is None
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO task_notify_prefs (user_id, daily, assign, updated_at)"
            " VALUES (1, 0, 1, ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO task_digests (day, user_id, ok, sent_at) VALUES ('2026-12-01', 1, 1, ?)",
            (stamp,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_digests (day, user_id, ok, sent_at)"
                " VALUES ('2026-12-01', 1, 0, ?)",
                (stamp,),
            )
        # Benutzer weg: Schalter und Protokoll mit, die Aufgabe bleibt ohne Person.
        conn.execute("DELETE FROM users WHERE id = 1")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM task_notify_prefs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_digests").fetchone()[0] == 0
        assert conn.execute("SELECT assignee_id FROM tasks").fetchone()[0] is None


def test_migration_71_adds_links_and_the_origin_of_tickets(tmp_path: Path) -> None:
    """Stufe 3: Verweise je Aufgabe und die Aufgabe am Ticket; Bestand bleibt, wie er war."""
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:70]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 70")
        conn.execute(
            "INSERT INTO tasks (title, description, team, created_at, updated_at)"
            " VALUES ('Alt #systems/3', 'siehe #tasks/9', 'Betrieb', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO ticket_orders (created_at, username, work_item_id, project, parent_id,"
            " path, title, tenants, assigned_to) VALUES (?, 'anna', 4711, 'Alpha', 1, 'Epic',"
            " 'Bestand', 'Mandant A', '')",
            (stamp,),
        )

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 71
    tasks = TaskRepository(database)
    task = tasks.get(1)
    assert task is not None
    assert task.title == "Alt #systems/3"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        # Bestehende Tickets bleiben ohne Aufgabe; Verweise entstehen beim nächsten Speichern.
        assert conn.execute(
            "SELECT work_item_id, title, task_id FROM ticket_orders"
        ).fetchall() == [(4711, "Bestand", None)]
        assert conn.execute("SELECT COUNT(*) FROM task_links").fetchone()[0] == 0
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE ticket_orders SET task_id = 99")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO task_links (task_id, kind, target_id) VALUES (99, 'x', 1)")
    tasks.add_comment(1, author_id=None, author_name="x", text="und #systems/3", now=utc_now())  # type: ignore[arg-type]
    assert tasks.referring([("systems", 3)])[0].id == 1
    assert [t.id for t in tasks.referring([("tasks", 9), ("systems", 4)])] == [1]
    assert tasks.referring([("systems", 4)]) == []
    assert tasks.referring([]) == []
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("UPDATE ticket_orders SET task_id = 1")
        conn.execute("DELETE FROM tasks WHERE id = 1")
        # Aufgabe weg: Verweise mit, das Ticket bleibt ohne Aufgabe.
        assert conn.execute("SELECT COUNT(*) FROM task_links").fetchone()[0] == 0
        assert conn.execute("SELECT task_id FROM ticket_orders").fetchone()[0] is None


def test_team_scope_filters_links_but_not_ticket_orders(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    tasks = TaskRepository(database)
    own = tasks.create(TaskInput(title="A #systems/1", team="Netz"), actor="x", now=utc_now())
    other = tasks.create(TaskInput(title="B #systems/1", team="Betrieb"), actor="x", now=utc_now())
    assert [t.id for t in tasks.referring([("systems", 1)])] == [own, other]
    with teamscope.restricted(["Netz"]):
        assert [t.id for t in tasks.referring([("systems", 1)])] == [own]
        with database.connect() as conn:
            assert [row[0] for row in conn.execute("SELECT task_id FROM task_links")] == [own]
        # Eine fremde Aufgabe bekommt auch über das Portal kein Ticket vermerkt.
        with pytest.raises(teamscope.TeamDenied):
            tasks.note_ticket(other, 1, actor="x", by="x", now=utc_now())
        assert tasks.note_ticket(own, 1, actor="x", by="x", now=utc_now()) is True
    assert tasks.note_ticket(999, 1, actor="x", by="x", now=utc_now()) is False


def test_migration_72_adds_recurrence_and_keeps_tasks_as_they_were(tmp_path: Path) -> None:
    """Stufe 4: Wiederholung, Tag im Monat, Vorgängerin und „Folgeaufgabe entstand am“."""
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:71]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 71")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO tasks (title, description, team, assignee_id, status, due_on, priority,"
            " tenants, created_at, updated_at, done_at, assigned_at, assigned_by_id)"
            " VALUES ('Alt #systems/3', 'Text', 'Betrieb', 1, 'erledigt', '2026-11-30', 'hoch',"
            " 'Mandant A', ?, ?, ?, ?, 1)",
            (stamp, stamp, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, due_on, created_at, updated_at)"
            " VALUES ('Offen', 'Netz', '2026-12-31', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO task_checklist (task_id, position, text, done) VALUES (2, 1, 'P', 1)"
        )
        conn.execute(
            "INSERT INTO task_comments (task_id, author_name, text, created_at)"
            " VALUES (2, 'anna', 'Kommentar', ?)",
            (stamp,),
        )
        conn.execute("INSERT INTO task_links (task_id, kind, target_id) VALUES (1, 'systems', 3)")

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 72
    tasks = TaskRepository(database)
    old, open_task = tasks.get(1), tasks.get(2)
    assert old is not None
    assert open_task is not None
    # Bestand: nichts wiederholt sich, alles andere bleibt, wie es war.
    for task in (old, open_task):
        assert (task.recurrence, task.recurrence_day, task.follows_id, task.recurred_at) == (
            "",
            None,
            None,
            None,
        )
        assert not task.recurs
    assert (old.title, old.status, old.priority, old.tenants, old.assignee_id) == (
        "Alt #systems/3",
        "erledigt",
        "hoch",
        "Mandant A",
        1,
    )
    assert old.assigned_at is not None
    assert (open_task.items_total, open_task.items_done, open_task.comments) == (1, 1, 1)
    assert [t.id for t in tasks.referring([("systems", 3)])] == [1]
    # Erledigen ohne Wiederholung legt nichts an.
    assert tasks.set_status(open_task, "erledigt", "", actor="anna", now=utc_now()) is None
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE tasks SET recurrence = 'stuendlich' WHERE id = 2")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE tasks SET follows_id = 99 WHERE id = 2")
        conn.execute("UPDATE tasks SET recurrence = 'monatlich', follows_id = 1 WHERE id = 2")
        conn.commit()
        # Vorgängerin weg: Die Folgeaufgabe bleibt, ohne Verweis.
        conn.execute("DELETE FROM tasks WHERE id = 1")
        conn.commit()
        assert conn.execute("SELECT id, follows_id, recurrence FROM tasks").fetchall() == [
            (2, None, "monatlich")
        ]


def test_team_scope_still_filters_tasks_by_their_own_team_only(tmp_path: Path) -> None:
    """Der Verweis auf die Vorgängerin ändert die Einschränkung nach Sachgebiet nicht."""
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    tasks = TaskRepository(database)
    data = TaskInput(title="A", team="Netz", due_on=utc_now().date(), recurrence="taeglich")
    first = tasks.create(data, actor="x", now=utc_now())
    task = tasks.get(first)
    assert task is not None
    with teamscope.restricted(["Netz"]):
        second = tasks.set_status(task, "erledigt", "", actor="x", now=utc_now())
        assert second is not None
        found = tasks.successor(first)
        assert found is not None
        assert found.id == second
    with database.transaction() as conn:
        conn.execute("UPDATE tasks SET team = 'Betrieb' WHERE id = ?", (first,))
    with teamscope.restricted(["Netz"]):
        # Die Vorgängerin gehört jetzt einem fremden Sachgebiet: Die Folgeaufgabe bleibt sichtbar.
        assert tasks.get(first) is None
        assert tasks.get(second) is not None
        other = tasks.get(second)
        assert other is not None
        with pytest.raises(teamscope.TeamDenied):
            tasks.set_status(task, "in_arbeit", "", actor="x", now=utc_now())


def test_migration_73_gives_tasks_without_person_to_their_creator(tmp_path: Path) -> None:
    """Verantwortlicher ist Pflicht. Aufgaben ohne Person bekommen, wer
    sie angelegt hat, wenn es den Benutzer noch gibt und er im Sachgebiet wählbar ist. Dazu
    Fortschritt (Bestand: 0) und die Tabelle der Mitwirkenden."""
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    people = [
        # Name, Rolle, Anzeigename, angemeldet, gesperrt, eingeschränkt, Rolle in Aufgaben
        ("anna", "user", "Anna Beispiel", True, False, False, "user"),
        ("bert", "viewer", "", True, False, True, "viewer"),
        ("dora", "user", "", False, False, False, "user"),
        ("emil", "user", "", True, True, False, "user"),
        ("fred", "user", "", True, False, False, None),
        ("chef", "admin", "", True, False, True, None),
    ]
    cases = [
        # Titel, Sachgebiet, angelegt von, Person vorher, Person nachher
        ("Wählbar", "Betrieb", "anna", None, "anna"),
        ("Andere Schreibweise des Namens", "Betrieb", "ANNA", None, "anna"),
        ("Nur-Lesen im eigenen Sachgebiet", "Betrieb", "bert", None, "bert"),
        ("Nur-Lesen im fremden Sachgebiet", "Netz", "bert", None, None),
        ("Nie angemeldet", "Betrieb", "dora", None, None),
        ("Gesperrt", "Betrieb", "emil", None, None),
        ("Ohne Zugriff auf Aufgaben", "Betrieb", "fred", None, None),
        ("Benutzer gibt es nicht mehr", "Betrieb", "weg", None, None),
        ("Per API ohne Namen", "Betrieb", "", None, None),
        ("Admin ohne eigene Rolle", "Netz", "chef", None, "chef"),
        ("Hat schon eine Person", "Betrieb", "anna", "emil", "emil"),
    ]
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:72]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 72")
        ids: dict[str, int] = {}
        for name, role, shown, seen, disabled, restricted, app_role in people:
            ids[name] = conn.execute(
                "INSERT INTO users (username, password_hash, role, display_name, created_at,"
                " last_login_at, disabled_at, teams_restricted) VALUES (?, 'x', ?, ?, ?, ?, ?, ?)",
                (name, role, shown, stamp, stamp if seen else None,
                 stamp if disabled else None, int(restricted)),
            ).lastrowid or 0  # fmt: skip
            if app_role:
                conn.execute(
                    "INSERT INTO user_app_roles (user_id, app, role) VALUES (?, 'tasks', ?)",
                    (ids[name], app_role),
                )
        # Das Sachgebiet am Benutzer in anderer Schreibweise als an der Aufgabe.
        conn.execute("INSERT INTO user_teams (user_id, team) VALUES (?, 'betrieb')", (ids["bert"],))
        for title, team, creator, before, _ in cases:
            conn.execute(
                "INSERT INTO tasks (title, team, assignee_id, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (title, team, ids[before] if before else None, creator, stamp, stamp),
            )
        conn.execute(
            "INSERT INTO task_checklist (task_id, position, text, done) VALUES (1, 1, 'P', 1)"
        )

    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 73
    tasks = TaskRepository(database)
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT title, assignee_id, progress, assigned_at FROM tasks"
        ).fetchall()
        events = conn.execute(
            "SELECT task_id, actor, field, old_value, new_value FROM task_events ORDER BY task_id"
        ).fetchall()
    assert len(rows) == len(cases)
    by_id = {number: name for name, number in ids.items()}
    for (title, person, progress, assigned_at), (_, _, _, _, after) in zip(
        rows, cases, strict=True
    ):
        assert by_id.get(person) == after, title
        # Bestand startet bei 0 %; nichts gilt als frisch zugewiesen (keine Meldung als „neu“).
        assert (progress, assigned_at) == (0, None), title
    # Genau die nachgetragenen Aufgaben haben einen Eintrag im Verlauf, mit dem Anzeigenamen.
    assert events == [
        (1, "Portal", "assignee", "niemand", "Anna Beispiel"),
        (2, "Portal", "assignee", "niemand", "Anna Beispiel"),
        (3, "Portal", "assignee", "niemand", "bert"),
        (10, "Portal", "assignee", "niemand", "chef"),
    ]
    first = tasks.get(1)
    assert first is not None
    # Mit Checkliste rechnet die Anwendung, der gespeicherte Wert bleibt 0.
    assert (first.percent, first.progress, first.contributor_ids) == (100, 0, ())
    assert {t.title for t in tasks.for_assignee(ids["anna"])} == {
        "Wählbar",
        "Andere Schreibweise des Namens",
    }

    # Mitwirkende hängen an Aufgabe und Benutzer; der Fortschritt kennt nur Zehnerschritte.
    assert tasks.add_contributor(first, ids["bert"], actor="anna", now=utc_now(), labels={},
                                 actor_id=ids["anna"])  # fmt: skip
    second = tasks.get(2)
    assert second is not None
    assert tasks.add_contributor(second, ids["bert"], actor="anna", now=utc_now(), labels={},
                                 actor_id=ids["anna"])  # fmt: skip
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE tasks SET progress = 55 WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_contributors (task_id, user_id, added_at) VALUES (1, ?, ?)",
                (ids["bert"], stamp),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_contributors (task_id, user_id, added_at) VALUES (99, ?, ?)",
                (ids["anna"], stamp),
            )
        conn.execute("UPDATE tasks SET progress = 60 WHERE id = 2")
        conn.execute("DELETE FROM tasks WHERE id = 1")
        conn.commit()
        assert conn.execute(
            "SELECT task_id, user_id, added_by_id FROM task_contributors"
        ).fetchall() == [(2, ids["bert"], ids["anna"])]
        # Wer eingetragen hat, ist weg: Die Zeile bleibt ohne ihn. Mitwirkender weg: Zeile weg.
        conn.execute("DELETE FROM users WHERE id = ?", (ids["anna"],))
        conn.commit()
        assert conn.execute(
            "SELECT task_id, user_id, added_by_id FROM task_contributors"
        ).fetchall() == [(2, ids["bert"], None)]
        conn.execute("DELETE FROM users WHERE id = ?", (ids["bert"],))
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM task_contributors").fetchone()[0] == 0


def test_team_scope_filters_contributors_with_their_task(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', '2026-12-01T00:00:00Z')"
        )
        anna = conn.execute("SELECT id FROM users WHERE username = 'anna'").fetchone()[0]
    tasks = TaskRepository(database)
    own = tasks.create(TaskInput(title="A", team="Netz", contributor_ids=(anna,)), actor="x",
                       now=utc_now())  # fmt: skip
    other = tasks.create(TaskInput(title="B", team="Betrieb", contributor_ids=(anna,)), actor="x",
                         now=utc_now())  # fmt: skip
    assert {c.task.id for c in tasks.contributions(anna)} == {own, other}
    with teamscope.restricted(["Netz"]):
        assert [c.task.id for c in tasks.contributions(anna)] == [own]
        with database.connect() as conn:
            assert conn.execute("SELECT task_id FROM task_contributors").fetchall()[0][0] == own
            assert conn.execute("SELECT COUNT(*) FROM task_contributors").fetchone()[0] == 1

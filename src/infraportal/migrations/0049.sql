-- 49 (3.23.0): Ticket-Übersicht. Der zuletzt aus Azure DevOps gelesene Stand und je Tag ein
-- Zählerstand je Projekt. Bewusst ohne Personen: nur, ob ein Ticket zugewiesen ist.

    CREATE TABLE board_tickets (
        id         INTEGER PRIMARY KEY,
        title      TEXT    NOT NULL,
        project    TEXT    NOT NULL,
        type       TEXT    NOT NULL,
        state      TEXT    NOT NULL,
        priority   TEXT    NOT NULL,
        created_at TEXT,
        changed_at TEXT    NOT NULL,
        due_date   TEXT,
        assigned   INTEGER NOT NULL
    );
    CREATE TABLE board_counts (
        day        TEXT    NOT NULL,
        project    TEXT    NOT NULL,
        stale      INTEGER NOT NULL,
        due_passed INTEGER NOT NULL,
        unassigned INTEGER NOT NULL,
        PRIMARY KEY (day, project)
    );
    